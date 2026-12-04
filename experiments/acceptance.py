"""Isolated, offline service performance and restart check. All generated inputs are fixtures."""

import json
import os
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import psutil

from amo.engine import ingest
from amo.schema import Event
from amo.storage import Store, now


def command(*args):
    return subprocess.check_output(
        [sys.executable, "-m", "amo", *args], text=True, encoding="utf8"
    )


def run(folder):
    os.environ["AMO_HOME"] = folder
    os.environ.pop("AMO_ENCODER_DIR", None)
    os.environ["PYTHONUTF8"] = "1"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    os.environ["AMO_PORT"] = str(port)
    store = Store()
    timings = []
    data = (
        "An offline fixture measures local processing. 这是一条用于测量本地处理开销的合成消息。"
        * 8
    )
    calls = 0

    def deny(*args, **kwargs):
        nonlocal calls
        calls += 1
        raise AssertionError("unexpected outbound socket")

    start = time.process_time()
    with patch.object(socket.socket, "connect", deny):
        for n in range(120):
            event = Event(
                client="chatgpt",
                source="replay",
                conversation_id="fixture-" + str(n // 12),
                message_id=str(n),
                observed_at=now(),
                event_id=str(n),
                phase="final",
                sequence=n,
                text=data,
                metadata={"model_slug": "fixture-a" if n % 12 < 6 else "fixture-b"},
            )
            t = time.perf_counter()
            ingest(store, event)
            timings.append(1000 * (time.perf_counter() - t))
    cpu = time.process_time() - start
    with store.db() as db:
        count, raw = db.execute("SELECT count(*),count(raw) FROM replies").fetchone()
        switches = db.execute(
            "SELECT count(*) FROM changes WHERE kind='reported_switch'"
        ).fetchone()[0]
        assert count == 120 and switches == 10 and raw == 0 and calls == 0
    result = {
        "time": now(),
        "source": "synthetic local replay",
        "records": count,
        "characters_per_record": len(data),
        "first_ingest_ms": timings[0],
        "warm_median_ms": statistics.median(timings[1:]),
        "warm_p95_ms": statistics.quantiles(timings[1:], n=100)[94],
        "process_cpu_seconds": cpu,
        "driver_rss_bytes": psutil.Process().memory_info().rss,
        "sqlite_bytes": store.path.stat().st_size,
        "outbound_socket_connect_attempts_in_ingest": calls,
        "raw_rows": raw,
        "reported_switches": switches,
    }
    try:
        command("start")
        first = json.loads(command("status"))
        command("restart")
        second = json.loads(command("doctor"))
        assert (
            first["running"]
            and second["running"]
            and first["records"] == second["records"] == count
        )
        assert second["database"] == "ok"
        result["restart_preserved"] = count
        pid = json.loads((Path(folder) / "process.json").read_text())["pid"]
        proc = psutil.Process(pid)
        result["idle_service_rss_bytes"] = proc.memory_info().rss
        result["idle_cpu_pct_one_second"] = proc.cpu_percent(interval=1)
    finally:
        command("stop")
    return result


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="amo-accept-") as folder:
        result = run(folder)
    Path(__file__).with_name("acceptance.json").write_text(
        json.dumps(result, indent=2) + "\n", encoding="utf-8"
    )
    print(result)
