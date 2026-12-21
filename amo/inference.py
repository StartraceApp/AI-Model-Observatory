"""Optional fingerprint inference. Only an explicit, single-use review goes online.

The two cloud transports receive the same shuffled table of rounded numbers.
Neither the stored record, a model name from a record, nor the answer enters a
prompt. The local caption, background monitor and notifications have no path to
either transport.
"""

from __future__ import annotations

import importlib.util
import json
import os
import secrets
import threading
from collections import OrderedDict
from time import monotonic

import httpx

from . import model_inventory as inventory
from . import probe_transport as transport
from . import reader_runtime as runtime

MODES = ("basic", "local", "api", "codex")
API_MODEL = "gpt-5-mini"
CODEX_MODELS = ("gpt-6.3-astra", "gpt-6.2-astra", "gpt-6.2-sol")
DEFAULT = {"mode": "basic", "codex_model": CODEX_MODELS[0]}
ENDPOINT = "https://api.openai.com/v1/responses"
COUNT = 34
SECONDS = 300
INSTRUCTION = (
    "Review two style rankings over the same 34 anonymous candidates. "
    "Each row is [candidate number, first rank, first basis points, second rank, second basis points]. "
    "Lower rank and higher basis points are stronger. Columns are correlated evidence, "
    "not probabilities of correctness. Resolve weak leads using the other ranking. "
    "Compare all 34 candidates without a rank cutoff. IDs are randomly assigned. "
    "For close ties, flat scores, or incompatible leaders return 0 to abstain. "
    'Return only JSON {"choice":integer}. No commentary.'
)


class ReviewError(ValueError):
    pass


def preference(root):
    path = root / "references" / runtime.PREFERENCE
    try:
        if not path.exists():
            legacy = root / "references" / runtime.CONFIG
            if (
                legacy.is_file()
                and legacy.stat().st_size <= 2048
                and json.loads(legacy.read_bytes()).get("enabled") is True
            ):
                return {**DEFAULT, "mode": "local", "enhanced": True}
        if path.is_file() and path.stat().st_size <= 512:
            state = json.loads(path.read_bytes())
            if state.get("mode") in MODES and state.get("codex_model") in CODEX_MODELS:
                # Old versions used one choice for the scorer and the review channel.
                enhanced = state.get("enhanced", state["mode"] == "local")
                return {**{k: state[k] for k in DEFAULT}, "enhanced": enhanced is True}
    except (OSError, AttributeError, ValueError, RecursionError):
        pass
    return {**DEFAULT, "enhanced": False}


def _reader_state(root):
    try:
        catalog = inventory._catalog(root)
        config = runtime._read_settings(root, catalog, inspect_only=True)
        if not config or not (root / "models" / "reader-head.npz").is_file():
            return "no_head"
        from pathlib import Path

        from .reader import load_head
        from .reader_proxy import FILES

        load_head(
            root / "models" / "reader-head.npz",
            config["head_sha256"],
            config["labels"],
            config["catalog"],
        )
        if not all(
            (Path(config["model_dir"]) / f).stat().st_size == v[0]
            for f, v in FILES.items()
        ):
            return "missing"
        if any(
            importlib.util.find_spec(k) is None
            for k in ("torch", "transformers", "tokenizers", "safetensors")
        ):
            return "missing"
        return "configured"
    except (
        OSError,
        ImportError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RecursionError,
    ):
        return "missing"


def _column(catalog, evidence, key):
    values = evidence.get(key)
    if not runtime._valid(values):
        raise ReviewError("no_evidence")
    bare = {"labels": catalog["labels"], "id": catalog["id"]}
    scores = inventory._shares(bare, {"values": values, "id": evidence["id"]})
    if not scores or len(scores) != COUNT:
        raise ReviewError("no_evidence")
    rounded = [round(v * 10000) for v in scores.values()]
    return [(1 + sum(y > x for y in rounded), x) for x in rounded]


def _matrix(root, record, permutation):
    """Construct only integers, in the two original evidence streams, from an eligible final."""
    if record.get("client") != "codex" or record.get("phase") != "final":
        raise ReviewError("no_evidence")
    cat = inventory._catalog(root)
    from .reply_terms import auxiliary_weight

    ev = record["features"]["catalog_evidence"]
    if (
        ev.get("ranking") != inventory.UNIFORM_RANKING
        or auxiliary_weight(cat) is None
        or ev["id"] != cat["id"]
        or len(cat["labels"]) != COUNT
    ):
        raise ReviewError("no_evidence")
    columns = [_column(cat, ev, name) for name in ("values", "auxiliary")]
    rows = [[j, *columns[0][i], *columns[1][i]] for j, i in enumerate(permutation, 1)]
    return rows, [cat["labels"][i] for i in permutation]


def _prompt(rows):
    return INSTRUCTION + "\n" + json.dumps(rows, separators=(",", ":"))


def _api(prompt):
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        raise ReviewError("no_key")
    schema = {
        "type": "object",
        "properties": {"choice": {"type": "integer", "minimum": 0, "maximum": COUNT}},
        "additionalProperties": False,
        "required": ["choice"],
    }
    payload = {
        "model": API_MODEL,
        "input": prompt,
        "store": False,
        "tools": [],
        "reasoning": {"effort": "low"},
        "max_output_tokens": 768,
        "text": {
            "format": {
                "type": "json_schema",
                "name": "style_review",
                "strict": True,
                "schema": schema,
            }
        },
    }
    try:
        with httpx.Client(
            timeout=60, follow_redirects=False, trust_env=False
        ) as client:
            response = client.post(
                ENDPOINT, headers={"Authorization": "Bearer " + key}, json=payload
            )
        if response.status_code != 200 or len(response.content) > 256000:
            raise ReviewError("provider")
        result = response.json()
        if result["status"] != "completed":
            raise ReviewError("provider")
        outputs = [
            c
            for m in result["output"]
            if m.get("type") == "message"
            for c in m["content"]
        ]
        if len(outputs) != 1 or outputs[0].get("type") != "output_text":
            raise ReviewError("invalid")
        usage = result["usage"]
        return outputs[0]["text"], usage["input_tokens"], usage["output_tokens"]
    except (httpx.HTTPError, OSError, UnicodeError):
        raise ReviewError("provider") from None


def _remote(choice, rows):
    if type(choice) is not int or not 0 <= choice <= COUNT:
        raise ReviewError("invalid")
    if choice and (choice > len(rows) or rows[choice - 1][0] != choice):
        raise ReviewError("invalid")
    return choice


def _local(rows):
    # Conservative local check. Preserve disagreement rather than force a winner.
    winners = [[r[0] for r in rows if r[i] == 1] for i in (1, 3)]
    return winners[0][0] if len(winners[0]) == 1 and winners[0] == winners[1] else 0


class Inference:
    def __init__(self, store):
        self.store = store
        self.lock = threading.Lock()
        self.running = threading.Lock()
        self.pending = OrderedDict()

    def status(self):
        return {
            **preference(self.store.root),
            "reader": _reader_state(self.store.root),
            "api_model": API_MODEL,
            "api_configured": bool(os.environ.get("OPENAI_API_KEY", "").strip()),
            "codex_models": list(CODEX_MODELS),
        }

    def configure(self, mode, codex_model, *, enhanced=None):
        if mode not in MODES or codex_model not in CODEX_MODELS:
            raise ReviewError("invalid")
        if enhanced is None:
            enhanced = mode == "local"
        if type(enhanced) is not bool:
            raise ReviewError("invalid")
        folder = self.store.root / "references"
        with self.lock:
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / runtime.PREFERENCE
            tmp = path.with_suffix("." + secrets.token_hex(8) + ".tmp")
            with tmp.open("x", encoding="utf-8") as f:
                json.dump({"mode": mode, "codex_model": codex_model, "enhanced": enhanced}, f)
            tmp.replace(path)
            self.pending.clear()
            if not enhanced:
                runtime.shutdown()
        return self.status()

    def _read(self, rid, order):
        try:
            with self.store.db() as db:
                if not self.store.settings(db)["inference_enabled"]:
                    raise ReviewError("disabled")
                saved = db.execute(
                    "SELECT record FROM replies WHERE id=?", (rid,)
                ).fetchone()
            if not saved:
                raise ReviewError("no_evidence")
            return _matrix(self.store.root, json.loads(saved[0]), order)
        except (
            AttributeError,
            KeyError,
            TypeError,
            ValueError,
            ArithmeticError,
            RecursionError,
        ) as exc:
            if isinstance(exc, ReviewError):
                raise
            raise ReviewError("no_evidence") from None

    def preview(self, rid):
        with self.lock:
            config = preference(self.store.root)
            mode = config["mode"]
            if mode == "basic":
                raise ReviewError("disabled")
            order = list(range(COUNT))
            secrets.SystemRandom().shuffle(order)
            rows, labels = self._read(rid, order)
            ticket = secrets.token_hex(16)
            self.pending[ticket] = (
                monotonic(),
                config,
                rid,
                order,
                self.store.key(rows, labels),
            )
            while len(self.pending) > 32:
                self.pending.popitem(last=False)
            return {
                "mode": mode,
                "model": config["codex_model"]
                if mode == "codex"
                else API_MODEL
                if mode == "api"
                else None,
                "ticket": ticket,
                "rows": rows,
                "instruction": INSTRUCTION if mode != "local" else None,
            }

    def run(self, ticket, confirmed):
        if confirmed is not True:
            raise ReviewError("unconfirmed")
        if not self.running.acquire(blocking=False):
            raise ReviewError("busy")
        try:
            with self.lock:
                item = self.pending.pop(ticket, None)
                if not item:
                    raise ReviewError("expired")
                when, config, rid, order, digest = item
                if (
                    monotonic() - when > SECONDS
                    or preference(self.store.root) != config
                ):
                    raise ReviewError("expired")
                rows, labels = self._read(rid, order)
                if self.store.key(rows, labels) != digest:
                    raise ReviewError("expired")
            mode = config["mode"]
            inp = out = 0
            if mode == "local":
                choice = _local(rows)
            else:
                if mode == "api":
                    raw, inp, out = _api(_prompt(rows))
                elif mode == "codex":
                    with transport.subscription(config["codex_model"]) as send:
                        raw, inp, out = send(_prompt(rows))
                else:
                    raise ReviewError("disabled")
                if (
                    not isinstance(raw, str)
                    or len(raw) > 128
                    or any(
                        type(v) is not int or not 0 <= v <= 10**8 for v in (inp, out)
                    )
                ):
                    raise ReviewError("invalid")
                data = json.loads(raw)
                if not isinstance(data, dict) or set(data) != {"choice"}:
                    raise ReviewError("invalid")
                choice = _remote(data["choice"], rows)
            return {
                "mode": mode,
                "candidate": labels[choice - 1] if choice else None,
                "agreement": bool(choice and choice == _local(rows)),
                "input_tokens": inp,
                "output_tokens": out,
            }
        except transport.ProbeError:
            raise ReviewError("subscription") from None
        except (
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            RecursionError,
            IndexError,
        ) as exc:
            if isinstance(exc, ReviewError):
                raise
            raise ReviewError("invalid") from None
        finally:
            self.running.release()
