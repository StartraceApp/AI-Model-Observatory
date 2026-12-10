"""Exercise the unpacked replay extension against an isolated real AMO database."""

import json
import os
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import uvicorn

from amo.api import create_app
from amo.field_audit import audit
from amo.storage import Store


def main():
    root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix=".test-real-", dir=root) as folder:
        store = Store(folder)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            server = uvicorn.Server(
                uvicorn.Config(create_app(store, port), log_level="error")
            )
            thread = threading.Thread(
                target=server.run, kwargs={"sockets": [sock]}, daemon=True
            )
            thread.start()
            try:
                deadline = time.monotonic() + 10
                while not server.started:
                    if not thread.is_alive() or time.monotonic() >= deadline:
                        raise RuntimeError("Local test service failed to start")
                    time.sleep(0.05)
                env = dict(
                    os.environ,
                    AMO_TEST_SERVICE=f"http://127.0.0.1:{port}",
                    AMO_TEST_PAIR=store.pairing(),
                )
                subprocess.run(
                    ["node", "tests/browser.mjs"],
                    cwd=root,
                    check=True,
                    env=env,
                    timeout=120,
                )
                with store.db() as db:
                    rows = db.execute(
                        "SELECT phase,source,raw,record FROM replies"
                    ).fetchall()
                    assert len(rows) == 2
                    assert all(
                        r["phase"] == "final"
                        and r["source"] == "replay"
                        and r["raw"] is None
                        for r in rows
                    )
                    record = next(
                        json.loads(r["record"])
                        for r in rows
                        if "fixture-final" in r["record"]
                    )
                    assert record["reported_model"] == "fixture-final"
                    assert "dom_report_difference" in record["conflicts"]
                    assert record["timing"]["ttft_ms"] >= 0
                    assert record["timing"]["network_ms"] == 75
                    assert record["timing"]["headers_ms"] >= 0
                    assert record["timing"]["long_task_ms"] >= 50
                    assert record["timing"]["page_hidden"] is True
                    assert record["features"]
                    assert record["features"]["task"] == "code"
                    assert record["features"]["input_chars"] > 0
                    assert "请写 Python" not in json.dumps(record, ensure_ascii=False)
                    assert record["metadata"]["historical_dom"] is False
                    assert record["metadata"]["web_capture"] == "sse"
                    assert record["metadata"]["sse_reported"] is True
                    assert audit(store.path)["status"] == "no_samples"
                    assert "64" in record["milestones"]
                    assert {"64", "128"} <= set(record["prefix_features"])
                    assert record["milestones"]["64"]["status"] == "insufficient"
                    assert "semantic" not in record["prefix_features"]["64"]
                    assert "secret-value" not in json.dumps(record)
                    print(
                        "SQLite verified two replay replies, merged evidence, live 64 milestone, reconstructed 64/128 features and raw=NULL"
                    )
            finally:
                server.should_exit = True
                thread.join(timeout=10)


if __name__ == "__main__":
    main()
