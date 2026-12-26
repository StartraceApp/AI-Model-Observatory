r"""Build the Windows source release with the project's Python 3.12.

    .venv\Scripts\python.exe -I -B scripts\package_observatory.py --check
    .venv\Scripts\python.exe -I -B scripts\package_observatory.py

No checkout enumeration, live profile access, package downloads or service startup.
"""

import argparse
import ast
import gzip
import hashlib
import io
import json
import lzma
import os
import re
import stat
import subprocess
import sys
import sysconfig
import tempfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT.parent / "AMO-Research" / "release-windows"
MAX_BYTES = 100_000_000
DUBIAS_INDEX = "third_party/dubias/manifest.json"
DUBIAS_DIGEST = "05229cf1d1c8f4e882d157292c0b39fee18ff29884edd13987f36f3f750555c2"
LIBRARY = "models/controlled/aux34-dec18.json.gz"
BUNDLED = LIBRARY.removesuffix(".gz") + ".xz"
COMPRESSED = "3f1e380f200eab6772da48e6380af3a64ceafe01a8002ff1202f0b8036e86c5a"
PLAIN = "96fc334229df78d34f92479f5cb22c3d8d4a6ec2aee54ddd7583edd6de0ef633"

# New modules must be reviewed here. Never discover release content by walking
# the checkout, or assume a tracked/untracked file is safe to redistribute.
FILES = {
    "": """README.md pyproject.toml uv.lock amo.cmd amo.sh Check-ChatGPT.cmd
        Codex-Hook.cmd Codex-Observed.cmd Codex-Receipts.cmd Codex-Study.cmd Doctor.cmd
        Import-ChatGPT.cmd Install-AMO.cmd Pair.cmd Start.cmd Status.cmd
        Stop.cmd Watch-Codex.cmd""",
    "amo": """__init__.py __main__.py api.py background.py capability.py catalog.py
        catalog_explanation.py catalog_scope.py catalog_traits.json balanced_trial.py balanced22.npz
        rank_text.py signature_trial.py signature34.npz dynamic_evidence.py
        probe_screen.py screen_jobs.py screen34.npz
        cli.py codex.py codex_context.py codex_history.py codex_hook.py hook_review.py codex_study.py
        github_update.py update_package.py gray_lab.py gray_weekly.py gray_sources.py receipt_setup.py receipt_launcher.cs model_inventory.py daily_accuracy.py
        fingerprint_trend.py reply_pair.py trajectory_evidence.py multiturn.py paired19.json traceone.py review_panel.py
        dubias.py dubias_tokenizer.py probes.py probe_queue.py probe_transport.py probe_context.py
        health_station.py station_session.py station_tasks.py station_verdict.py live_audit.py codex_calibration.py
        same_name.py same_history.py web_probe.py web_chat.py setup_options.py
        codex_test.py engine.py field_audit.py imports.py monitor_alerts.py
        monitor_capture.py preview_context.py monitor_catalog.py monitor_notify.py monitor_policy.py
        monitor_signals.py observed.py reader.py reader_proxy.py reader_runtime.py inference.py
        receipt_bridge.py receipt_cache.py recovery.py
        reference_setup.py reply_compare.py reply_display.py reply_ensemble.py
        reply_evidence.py reply_explanation.py reply_forest.py reply_link.py
        reply_prediction.py reply_similarity.py reply_snapshot.py reply_style.py
        reply_terms.py reply_transport.py rollout_behavior.py rollout_fields.py
        rollout_markers.py rollout_monitor.py rollouts.py schema.py storage.py
        web_check.py windows_toast.ps1""",
    "amo/gray_packs": "knowledge-2026-12-v1.json",
    "models/traceone": "LICENSE ModelTrace-LICENSE identity-pairs48-v1.txt pairs48-v1.json astra63-v1.json",
    "amo/diagnostics": "__init__.py __main__.py bank.py sandbox.py",
    "amo/drift": "__init__.py __main__.py replay.py routing.py study.py",
    "amo/ml": """__init__.py __main__.py evaluation.py features.py model.py
        novelty.py novelty_eval.py semantic.py splits.py train.py""",
    "amo/migrations": """001_initial.sql 002_report_index.sql
        003_rollout_notifications.sql 004_weekly_comparison.sql 005_monitor_alerts.sql""",
    "scripts": "windows-autostart.ps1",
    "scripts/wsl": "autostart.py bootstrap.py install.sh",
    "docs": """acceptance.md background-monitor.md codex-history.md codex-hook.md
        codex-rollouts.md codex-study.md codex-tests.md diagnostics.md drift.md
        fingerprint-library.md handoff.md live-check.md ml.md observed-codex.md gray-lab.md updates.md
        dubias.md probes.md trajectory-evidence.md multiturn.md reader.md
        open-set-next.md privacy.md reply-reporting.md research.md rollout-behavior.md
        rollout-fields.md routing.md windows-monitor.md wsl.md""",
    "web": "index.html package.json pnpm-lock.yaml pnpm-workspace.yaml tsconfig.json",
    "web/src": """codex-monitor.css codex-monitor.tsx codex-rollouts.tsx connection.tsx model-inventory.tsx model-inventory.css
        codex-study.css codex-study.tsx evaluation.tsx i18n.tsx identity-check.css
        gray-lab.tsx gray-lab.css lab-copy.ts release-settings.tsx hook-review.tsx
        dubias-lab.tsx dubias-copy.ts dubias-lab.css number-comparison.tsx web-probe.tsx station.tsx station.css
        identity-check.tsx inference.tsx inference.css main.tsx match-report.css match-report.tsx monitor-copy.ts
        monitor-home.css monitor-home.tsx orbit.tsx plots.tsx preferences.css preferences.tsx reply-match.tsx
        reply-record.ts report-copy.ts style.css theme.css theme.tsx workbench.css""",
    "web/public": "amo-orbit.svg",
    "web/dist": "index.html amo-orbit.svg",
    "extension": """README.md build.mjs package.json pnpm-lock.yaml
        pnpm-workspace.yaml tsconfig.json""",
    "extension/public": "manifest.json popup.css popup.html",
    "extension/src": """content.ts env.d.ts observer.ts popup.ts protocol.ts
        stream.ts worker.ts""",
    "extension/dist": """manifest.json popup.css popup.html content.js
        worker.js observer.js popup.js""",
}
CHUNK = re.compile(
    rb"""["'](?:/?assets/|\./)((?:index|evaluation|plots)-[\w-]{8}\.(?:js|css))["']"""
)
PRIVATE = re.compile(
    r"(?<![\w\\])[a-z]:[\\/]|(?<![\w.])/(?:users|home|mnt|root|private|tmp)/|file://"
    r"|(?:[\\/])(?:CodexData|AgentWorkspaces|AppData)[\\/]"
    r"|codex://threads/|(?:^|\W)desktop-[a-z0-9]{7}\b"
    r"|\b(?:sk-|gh[oprsu]_|github_pat_)[a-z0-9_-]{20,}"
    r"|-----BEGIN [\w ]*PRIVATE KEY-----|https?://[^/\s:@]+:[^/\s@]+@"
    r"|\bBearer [a-z0-9._~+/\-]{20,}|\b(?:api_key|password|secret|token)\b"
    r"""["']?\s*[:=]\s*["'][a-z0-9._~+/\-]{20,}["']""",
    re.IGNORECASE,
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read(name, budget, pinned=None):
    path = ROOT.joinpath(name)
    for item in [path, *path.parents]:
        if item == ROOT:
            break
        info = item.lstat()
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError(f"Linked release input: {name}")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > budget:
        raise ValueError(f"Expected a regular file within the size limit: {name}")
    with path.open("rb") as stream:
        data = stream.read(budget + 1)
    if not data or len(data) > budget:
        raise ValueError(f"Invalid release file size: {name}")
    if pinned:
        if not name.endswith(".bin"):
            data = data.replace(b"\r\n", b"\n")
        if sha(data) != pinned:
            raise ValueError(f"Unverified Dubias asset: {name}")
        return data
    if name == LIBRARY:
        if sha(data) != COMPRESSED:
            raise ValueError("Unreviewed reference library")
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
            plain = stream.read(MAX_BYTES + 1)
        if sha(plain) != PLAIN:
            raise ValueError("Unverified reference library contents")
        return lzma.compress(plain, preset=6)
    if name == "amo/screen34.npz":
        if (
            sha(data)
            != "2169b959b5d716bbf6255511e552090e6214ce72fcffa4cb5e92ceb0cf420db6"
        ):
            raise ValueError("Unreviewed probe reference")
        return data
    if name == "amo/signature34.npz":
        if (
            sha(data)
            != "5916f5bf2bd400ddd4ca3acf1ae57ecf9cfdd717eb75b450c665af59ecd5bbfa"
        ):
            raise ValueError("Unreviewed signature classifier")
        return data
    if name == "amo/balanced22.npz":
        if (
            sha(data)
            != "c91ac9e89bb2eb94a70eb9096ef7fc912f23b69b953ce36086aaa8a4d7fcb3c4"
        ):
            raise ValueError("Unreviewed balanced classifier")
        return data
    text = data.decode("utf-8")
    if name.endswith(".cmd"):
        # cmd.exe can misread LF-only multi-line blocks, notably after UTF-8 text.
        text = text.replace("\r\n", "\n").replace("\n", "\r\n")
    if name.endswith(".md"):
        if name == "docs/dubias.md":
            text = text.replace("](../third_party/dubias/", "](../models/dubias/")
        # The release copy must not suggest a developer's user or drive.
        text = re.sub(
            r"(?m)^cd /mnt/\w/Users/[^/\r\n]+/Projects/AI-Model-Observatory(?=\r?$)",
            "cd ./AI-Model-Observatory",
            text,
        )
        text = re.sub(r"D:(?=\\(?:sessions|selected|example|选定目录)\b)", ".", text)
        text = text.replace("/mnt/d/sessions", "./sessions")
    # The native Windows notification helper falls back to the OS system root.
    scan = (
        text.replace('r"C:\\Windows"', '""')
        if name == "amo/monitor_notify.py"
        else text
    )
    if "\x00" in scan or PRIVATE.search(scan):
        raise ValueError(f"Possible private path, credential or binary data: {name}")
    return text.encode("utf-8")


def collect():
    pending = {
        (Path(folder) / f).as_posix()
        for folder, files in FILES.items()
        for f in files.split()
    } | {LIBRARY}
    files, missing, size = {}, set(), 0
    index = read(DUBIAS_INDEX, MAX_BYTES, DUBIAS_DIGEST)
    reviewed = json.loads(index)["files"] | {DUBIAS_INDEX: DUBIAS_DIGEST}
    for name, checksum in reviewed.items():
        # Release 0.2.0 already accepts new model data under models/.
        if (
            not name.startswith(("amo/dubias_vendor/", "third_party/dubias/"))
            or ".." in name
        ):
            raise ValueError("Unexpected third-party entry")
        content = read(name, MAX_BYTES - size, checksum)
        files[name.replace("third_party/dubias/", "models/dubias/")] = content
        size += len(content)
    while pending:
        name = pending.pop()
        if name in files:
            continue
        try:
            data = read(name, MAX_BYTES - size)
        except FileNotFoundError:
            missing.add(name)
            continue
        files[BUNDLED if name == LIBRARY else name] = data
        size += len(data)
        # Follow the Vite entry and lazy imports only. No wildcard export of
        # stale chunks, source maps, developer overrides or files under public/.
        if name == "web/dist/index.html" or name.startswith("web/dist/assets/"):
            pending.update(
                "web/dist/assets/" + part.decode() for part in CHUNK.findall(data)
            )
    if missing:
        raise ValueError("Missing release inputs: " + ", ".join(sorted(missing)))
    if {p.name for p in (ROOT / "amo/gray_packs").glob("*.json")} != set(
        FILES["amo/gray_packs"].split()
    ):
        raise ValueError(
            "Review the new question packs and list them under amo/gray_packs"
        )
    # Never add unreviewed modules or migrations automatically. A new source
    # file may be imported only at runtime (CLI dispatch, rollover, notification).
    for folder in ("amo", "amo/ml", "amo/drift", "amo/diagnostics", "amo/migrations"):
        suffix = "*.sql" if folder.endswith("migrations") else "*.py"
        if any(
            p.relative_to(ROOT).as_posix() not in files
            for p in (ROOT / folder).glob(suffix)
        ):
            raise ValueError(f"Review unlisted modules or migrations in {folder}")
    if files["web/public/amo-orbit.svg"] != files["web/dist/amo-orbit.svg"]:
        raise ValueError("Rebuild the dashboard icon")
    for source in (ROOT / "web/src").rglob("*"):
        if (
            source.suffix in {".ts", ".tsx", ".css"}
            and source.relative_to(ROOT).as_posix() not in files
        ):
            raise ValueError(f"Review unlisted dashboard source: {source.name}")
    for kind in (b"index-", b"plots-", b"evaluation-"):
        if (
            sum(
                Path(key).name.encode().startswith(kind) and key.endswith(".js")
                for key in files
                if key.startswith("web/dist/assets/")
            )
            != 1
        ):
            raise ValueError("Missing or ambiguous dashboard bundle")
    if not any(
        key.startswith("web/dist/assets/index-") and key.endswith(".css")
        for key in files
    ):
        raise ValueError("Missing dashboard stylesheet")
    manifest = json.loads(files["extension/dist/manifest.json"])
    if (
        manifest != json.loads(files["extension/public/manifest.json"])
        or manifest.get("manifest_version") != 3
    ):
        raise ValueError("Unexpected browser extension or replay build")
    for key, data in files.items():
        if key.endswith(".py"):
            tree = ast.parse(data, filename=key)
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    module = node.module.replace(".", "/")
                    if node.level:
                        base = Path(key).parents[node.level - 1]
                        module = (base / module).as_posix()
                    if module.startswith("amo/") and not (
                        f"{module}.py" in files or f"{module}/__init__.py" in files
                    ):
                        raise ValueError(f"Missing AMO import in {key}")
        elif key.endswith(".json"):
            json.loads(data)
    project = tomllib.loads(files["pyproject.toml"].decode())["project"]
    lock = tomllib.loads(files["uv.lock"].decode())["package"]
    if project["scripts"].get("amo") != "amo.cli:main" or not any(
        p["name"] == project["name"]
        and p["version"] == project["version"]
        and p.get("source") == {"editable": "."}
        for p in lock
    ):
        raise ValueError("Inconsistent editable Python project and lock")
    files["startrace-release.json"] = json.dumps(
        {
            "format": 1,
            "repository": "a13718434469/AI-Model-Observatory",
            "version": project["version"],
            "files": {k: sha(v) for k, v in files.items()},
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    print(f"Audited {len(files)} files, {size:,} bytes including the reviewed library.")
    return files


# Run only the unpacked source. -I -S excludes user site, PYTHONPATH and the
# existing editable install. The venv contributes third-party dependencies only.
SMOKE = """
import hashlib, importlib, os, sys
from pathlib import Path
root = Path.cwd().resolve()
sys.path[:0] = [str(root), sys.argv[1]]
for src in sorted((root / "amo").rglob("*.py")):
    name = src.relative_to(root).with_suffix("").parts
    mod = importlib.import_module(".".join(name[:-1] if name[-1] == "__init__" else name))
    assert Path(mod.__file__).resolve() == src
from amo.api import create_app
from amo import __version__, gray_lab, update_package, dubias
assert dubias.info()["reference_count"] >= 3565 and len(dubias.challenges())==3
assert update_package.baseline(root, __version__)
assert gray_lab.catalog()["packs"]
from amo import reference_setup
from amo.storage import Store
from fastapi.testclient import TestClient
store = Store()
assert store.root == Path(os.environ["AMO_HOME"]).resolve()
reference_setup.install()
reference = store.root / "references" / "reply-controls-v1.json"
assert hashlib.sha256(reference.read_bytes()).hexdigest() == sys.argv[2]
before = reference.stat().st_mtime_ns
reference_setup.install()
assert reference.stat().st_mtime_ns == before
with store.db() as db:
    assert db.execute("PRAGMA user_version").fetchone()[0] == len(list((root / "amo/migrations").glob("*.sql")))
client = TestClient(create_app(store=store, port=18765), base_url="http://127.0.0.1:18765")
check = client.get("/api/health").json()
assert check["service"] == "amo" and check["dashboard"]
assert client.get("/").content == (root / "web/dist/index.html").read_bytes()
for file in (root / "web/dist/assets").iterdir():
    assert client.get("/assets/" + file.name).content == file.read_bytes()
client.close()
assert not (Path(os.environ["CODEX_HOME"]) / "hooks.json").exists()
"""


def smoke(archive, files, temp):
    empty = temp / "Install AMO"
    empty.mkdir()
    with zipfile.ZipFile(archive) as z:
        if z.namelist() != sorted(files) or z.testzip():
            raise ValueError("Archive manifest or CRC failed")
        # Verify uncompressed bytes and reconstruct only trusted relative names.
        for name, data in files.items():
            if z.read(name) != data:
                raise ValueError(f"Release verification failed: {name}")
            path = empty / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    env = {
        key: os.environ[key]
        for key in ("SystemRoot", "WINDIR", "PATH", "PATHEXT", "COMSPEC", "SystemDrive")
        if key in os.environ
    }
    for k in (
        "TEMP",
        "TMP",
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "AMO_HOME",
        "CODEX_HOME",
    ):
        directory = temp / k
        directory.mkdir(exist_ok=True)
        env[k] = str(directory)
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-B",
            "-X",
            "utf8",
            "-c",
            SMOKE,
            sysconfig.get_path("purelib"),
            PLAIN,
        ],
        cwd=empty,
        env=env,
        stdin=subprocess.DEVNULL,
        check=True,
        timeout=120,
    )
    print(
        "Verified extracted modules, reference setup, fresh migrations, in-process API, HTML and assets."
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate inputs and smoke-test without publishing an archive",
    )
    args = parser.parse_args()
    files = collect()
    OUT.mkdir(parents=True, exist_ok=True)
    if OUT.resolve() != OUT:
        raise ValueError("Linked release output directory")
    with tempfile.TemporaryDirectory(prefix=".amo-package-", dir=OUT) as work:
        temp = Path(work)
        archive = temp / "pending.zip"
        with zipfile.ZipFile(archive, "x") as z:
            for name, data in sorted(files.items()):
                # Fixed timestamps. Do not embed workstation filesystem metadata.
                if name == BUNDLED:
                    z.writestr(zipfile.ZipInfo(name), data, zipfile.ZIP_STORED)
                else:
                    z.writestr(zipfile.ZipInfo(name), data, zipfile.ZIP_DEFLATED, 9)
        smoke(archive, files, temp)
        if args.check:
            return
        digest = sha(archive.read_bytes())
        version = json.loads(files["startrace-release.json"])["version"]
        folder = OUT / f"Startrace-v{version}-{digest[:12]}"
        if folder.is_symlink() or folder.is_junction():
            raise ValueError("Unsafe version directory")
        folder.mkdir(exist_ok=True)
        destination = folder / f"Startrace-Windows-v{version}.zip"
        sums = destination.with_suffix(".zip.sha256")
        line = f"{digest}  {destination.name}\n".encode("ascii")
        for path, source in ((destination, archive), (sums, temp / "sha256")):
            if path == sums:
                source.write_bytes(line)
            if path.is_symlink() or path.is_junction():
                raise ValueError("Unsafe existing output")
            if path.exists():
                if path.read_bytes() != source.read_bytes():
                    raise FileExistsError(path.name)
            elif os.name == "nt":
                source.rename(path)
            else:
                os.link(source, path)
        print(line.decode("ascii").strip())
        print(destination)


if __name__ == "__main__":
    main()
