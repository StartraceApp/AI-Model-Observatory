"""Re-run the local acceptance suite. Store concise per-test evidence without credentials."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "experiments" / "verification.json"


def main():
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    env.pop("AMO_ENCODER_DIR", None)
    pnpm = shutil.which("pnpm.cmd" if os.name == "nt" else "pnpm")
    if not pnpm:
        raise SystemExit("pnpm required")
    results = {
        "utc": datetime.now(UTC).isoformat(),
        "platform": sys.platform,
        "python": sys.version.split()[0],
        "steps": [],
    }

    def run(name, cmd, cwd=ROOT):
        print(name, flush=True)
        process = subprocess.run(
            cmd,
            check=False,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
        )
        item = {"name": name, "exit_code": process.returncode}
        results["steps"].append(item)
        OUT.write_text(
            json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        if process.returncode:
            print(process.stdout[-2500:])
            raise SystemExit(process.returncode)
        return item, process.stdout

    with tempfile.TemporaryDirectory(prefix="amo-verify-") as temp:
        env["AMO_HOME"] = temp
        report = Path(temp) / "tests.xml"
        run("Python lint", [sys.executable, "-m", "ruff", "check", "amo", "tests"])
        item, _ = run(
            "Python unit and integration",
            [sys.executable, "-m", "pytest", "tests", "-q", "--junitxml", str(report)],
        )
        cases = ET.parse(report).findall(".//testcase")
        item["passed"] = [
            c.attrib["classname"] + "." + c.attrib["name"] for c in cases if not len(c)
        ]
        item["skipped"] = [
            c.attrib["name"] for c in cases if c.find("skipped") is not None
        ]
        for part in ("web", "extension"):
            run(part + " build", [pnpm, "run", "build"], ROOT / part)
        item, output = run("Extension unit", [pnpm, "test"], ROOT / "extension")
        item["summary"] = [
            line
            for line in output.splitlines()
            if re.search(r"(pass|fail|tests|skipped) \d+$", line)
        ]
        run("Dashboard paired desktop and mobile layout", [pnpm, "test"], ROOT / "web")
        run(
            "Service performance and restart",
            [sys.executable, "-m", "experiments.acceptance"],
        )
    print("Passed", len(results["steps"]), "steps")


if __name__ == "__main__":
    main()
