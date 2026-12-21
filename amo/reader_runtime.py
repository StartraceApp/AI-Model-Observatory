"""Optional local READER worker. No HTTP listener and no text or vector storage.

A compatible 34-class head must be explicitly configured under references/.
Failure or cold start always returns the pre-existing catalog result.
"""

from __future__ import annotations

import atexit
import json
import math
import os
import queue
import re
import subprocess
import sys
import threading
from pathlib import Path

CONFIG = "reader-v1.json"
READER_WEIGHT = 0.5
PREFERENCE = "inference-v1.json"
BUDGET_SECONDS = 1.8
IDLE_SECONDS = 300
START_SECONDS = 120
MAX_FRAME = 65536


def _read_settings(root, catalog, *, inspect_only=False):
    if not inspect_only and (root / "references" / PREFERENCE).exists():
        from .inference import preference

        if preference(root)["mode"] != "local":
            return None
    path = root / "references" / CONFIG
    if not path.is_file() or path.stat().st_size > 2048:
        return None
    cfg = json.loads(path.read_bytes())
    if not isinstance(cfg, dict) or cfg.get("enabled") is not True:
        return None
    if cfg.get("device") not in ("cpu", "cuda") or cfg.get("catalog") != catalog.get(
        "id"
    ):
        return None
    labels = catalog.get("labels")
    if (
        not isinstance(labels, list)
        or len(labels) != 34
        or len(set(labels)) != 34
        or not all(isinstance(k, str) and 0 < len(k) <= 128 for k in labels)
        or not isinstance(cfg.get("head_sha256"), str)
        or not re.fullmatch("[a-f0-9]{64}", cfg["head_sha256"])
    ):
        return None
    weights = cfg.get("model_dir", str(root / "models" / "reader-qwen3"))
    if (
        not isinstance(weights, str)
        or not Path(weights).is_absolute()
        or weights.startswith(("//", "\\\\"))
    ):
        return None
    return {
        "device": cfg["device"],
        "model_dir": weights,
        "catalog": cfg["catalog"],
        "head_sha256": cfg["head_sha256"],
        "labels": labels,
    }


def _valid(scores):
    return (
        isinstance(scores, list)
        and len(scores) == 34
        and all(
            type(s) in (int, float) and abs(s) < 1e5 and math.isfinite(s)
            for s in scores
        )
    )


def _frame(obj):
    data = (
        json.dumps(
            obj, ensure_ascii=True, allow_nan=False, separators=(",", ":")
        ).encode("ascii")
        + b"\n"
    )
    if len(data) > MAX_FRAME:
        raise ValueError("reader frame too large")
    return data


def _child():
    # This file is invoked with -I, not with a workspace on PYTHONPATH.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from amo.reader import load_head
    from amo.reader_proxy import LocalReader

    root = Path(sys.argv[2])
    parent = sys.stdin.buffer
    out = sys.stdout.buffer
    cfg = json.loads(parent.readline(MAX_FRAME))
    probe, layer = load_head(
        root / "models" / "reader-head.npz",
        cfg["head_sha256"],
        cfg["labels"],
        cfg["catalog"],
    )
    decoder = LocalReader(Path(cfg["model_dir"]), (layer,), cfg["device"])
    decoder.torch.set_num_threads(min(4, os.cpu_count() or 1))
    decoder.encode("本地启动自检，使用不含个人信息的合成文字。")
    out.write(_frame("ready"))
    out.flush()
    while line := parent.readline(MAX_FRAME):
        if not line.endswith(b"\n"):
            return
        try:
            text = json.loads(line)
            line = b""
            scores = probe.logits(decoder.encode(text)[0]).tolist()
        except (ValueError, TypeError):
            scores = None
        finally:
            text = None
            line = b""
        out.write(_frame(scores if _valid(scores) else None))
        out.flush()


class _Worker:
    def __init__(self, root, config):
        self.root = root
        self.config = config
        self.queue = queue.Queue(maxsize=1)
        self.ready = threading.Event()
        self.stopped = threading.Event()
        self.child = None
        self.started = False
        self.busy = threading.Lock()
        self.thread = threading.Thread(
            target=self._loop, name="amo-reader", daemon=True
        )
        self.thread.start()

    def close(self):
        self.stopped.set()
        self.ready.clear()
        try:
            self.queue.put_nowait(None)
        except queue.Full:
            pass
        proc = self.child
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
            except OSError:
                pass

    def _loop(self):
        allowed = {
            "SYSTEMROOT",
            "WINDIR",
            "PATH",
            "TEMP",
            "TMP",
            "LOCALAPPDATA",
            "USERPROFILE",
            "HOME",
            "LANG",
            "LC_ALL",
            "CUDA_VISIBLE_DEVICES",
        }
        env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
        env.update(
            HF_HUB_OFFLINE="1",
            HF_HUB_DISABLE_TELEMETRY="1",
            HF_HUB_DISABLE_IMPLICIT_TOKEN="1",
            TOKENIZERS_PARALLELISM="false",
            OMP_NUM_THREADS="4",
            MKL_NUM_THREADS="4",
            OPENBLAS_NUM_THREADS="1",
        )
        deadline = threading.Timer(START_SECONDS, self.close)
        deadline.daemon = True
        deadline.start()
        try:
            command = [
                sys.executable,
                "-I",
                "-B",
                "-X",
                "utf8",
                str(Path(__file__).resolve()),
                "--reader-worker",
                str(self.root),
            ]
            with subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                cwd=Path(__file__).resolve().parent,
            ) as p:
                self.child = p
                if self.stopped.is_set():
                    self.close()
                    return

                def exchange(frame):
                    p.stdin.write(frame)
                    p.stdin.flush()
                    return json.loads(p.stdout.readline(MAX_FRAME))

                try:
                    if exchange(_frame(self.config)) != "ready":
                        return
                    deadline.cancel()
                    self.started = True
                    self.ready.set()
                    while not self.stopped.is_set():
                        req = self.queue.get(timeout=IDLE_SECONDS)
                        if req is None:
                            return
                        obj, channel = req
                        req = None
                        try:
                            channel.put_nowait(exchange(obj))
                        finally:
                            obj = None
                finally:
                    self.close()
        except (
            OSError,
            ValueError,
            RuntimeError,
            queue.Empty,
            EOFError,
            RecursionError,
        ):
            pass
        finally:
            deadline.cancel()
            self.close()

    def score(self, text):
        if (
            not self.ready.is_set()
            or self.stopped.is_set()
            or not self.busy.acquire(blocking=False)
        ):
            return None
        try:
            reply = queue.Queue(maxsize=1)
            self.queue.put_nowait((_frame(text), reply))
            return reply.get(timeout=BUDGET_SECONDS)
        except (queue.Empty, queue.Full):
            self.close()
            return None
        finally:
            self.busy.release()


_LOCK = threading.Lock()
_SERVICE = None
_FAILED = None


def shutdown():
    global _SERVICE, _FAILED
    with _LOCK:
        if _SERVICE is not None:
            _SERVICE.close()
        _SERVICE = None
        _FAILED = None


def _lookup(root, config):
    global _SERVICE, _FAILED
    signature = (root, (root / "references" / CONFIG).stat().st_mtime_ns, config)
    with _LOCK:
        if _SERVICE is not None and (
            _SERVICE.root != root or _SERVICE.config != config
        ):
            _SERVICE.close()
            _SERVICE = None
        if _SERVICE is not None and _SERVICE.stopped.is_set():
            if not _SERVICE.started:
                _FAILED = _SERVICE.signature
            _SERVICE = None
        if _FAILED == signature:
            return None
        if _SERVICE is None:
            _SERVICE = _Worker(root, config)
            _SERVICE.signature = signature
        return _SERVICE


def attach(root, features, text, catalog):
    """The only per-message inputs are the answer and its eligible length."""
    evidence = features.get("catalog_evidence")
    if (
        not isinstance(evidence, dict)
        or not isinstance(catalog, dict)
        or not isinstance(text, str)
    ):
        return
    n = features.get("usable_tokens")
    if type(n) is not int or not 32 <= n < 256 or not 0 < len(text) <= 4096:
        return
    try:
        settings = _read_settings(root, catalog)
        if settings is None:
            if _SERVICE is not None and _SERVICE.root == root:
                shutdown()
            return
        if evidence.get("id") != settings["catalog"]:
            return
        worker = _lookup(root, settings)
        if worker is None:
            return
        result = worker.score(text)
        if _valid(result):
            evidence["reader"] = {
                "version": 1,
                "head": settings["head_sha256"],
                "values": result,
            }
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RecursionError,
        RuntimeError,
        ArithmeticError,
    ):
        return


def blend(values, reader):
    """Persist only the head ID and 34 logits. Retain the main and auxiliary evidence."""
    if (
        not isinstance(reader, dict)
        or reader.get("version") != 1
        or not isinstance(reader.get("head"), str)
        or not re.fullmatch("[a-f0-9]{64}", reader["head"])
        or len(values) != 34
        or not _valid(reader.get("values"))
    ):
        return values
    return [
        (1 - READER_WEIGHT) * a + READER_WEIGHT * b
        for a, b in zip(values, reader["values"], strict=True)
    ]


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "--reader-worker":
        raise SystemExit(2)
    try:
        _child()
    except (
        ImportError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        ArithmeticError,
    ):
        raise SystemExit(1) from None
else:
    atexit.register(shutdown)
