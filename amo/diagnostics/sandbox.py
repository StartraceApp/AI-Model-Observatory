"""Run one hidden Python case per disposable, local, isolated container."""

import json
import os
import subprocess
import threading
import uuid

IMAGE = "python:3.12-slim"
_BOOT = """import json,sys
payload=json.load(sys.stdin)
ns={}
exec(payload['source'],ns)
print(json.dumps(ns['solve'](*payload['args']),allow_nan=False))
"""


def run_case(source, args):
    host = (
        "npipe:////./pipe/docker_engine"
        if os.name == "nt"
        else "unix:///var/run/docker.sock"
    )
    docker = ["docker", "--host", host]
    name = "amo-case-" + uuid.uuid4().hex
    command = docker + [
        "run",
        "--pull=never",
        "--name",
        name,
        "--rm",
        "--interactive",
        "--network=none",
        "--read-only",
        "--user=65534:65534",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=16",
        "--memory=128m",
        "--memory-swap=128m",
        "--cpus=0.5",
        "--ulimit",
        "cpu=2:3",
        "--ulimit",
        "nofile=64:64",
        "--log-driver=none",
        "--entrypoint=python",
        IMAGE,
        "-I",
        "-S",
        "-B",
        "-c",
        _BOOT,
    ]
    # No shell, mounts, environment forwarding or case answers in the container.
    child = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    expired = threading.Event()

    def stop():
        expired.set()
        child.kill()
        try:
            subprocess.run(
                docker + ["rm", "-f", name], timeout=5, capture_output=True, check=False
            )
        except (OSError, subprocess.TimeoutExpired):
            pass

    timer = threading.Timer(12, stop)
    timer.start()
    try:
        with child:
            try:
                child.stdin.write(json.dumps({"source": source, "args": args}).encode())
                child.stdin.close()
            except BrokenPipeError:
                pass
            output = child.stdout.read(16385)
            if len(output) > 16384:
                stop()
                return "invalid_output", None
            code = child.wait()
        if expired.is_set():
            return "timeout", None
        if code in (125, 126, 127) or code < 0:
            return "sandbox_unavailable", None
        if code:
            return "execution_error", None
        try:
            return "ok", json.loads(output)
        except (ValueError, RecursionError):
            return "invalid_output", None
    finally:
        timer.cancel()
