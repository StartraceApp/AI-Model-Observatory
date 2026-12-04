"""Package tracked sources plus the two release builds. Exclude local databases and caches."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "dist"


def archive(name, files):
    path = OUT / name
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for file, entry in sorted(files, key=lambda pair: pair[1]):
            if file.is_symlink() or not file.resolve().is_relative_to(ROOT):
                raise ValueError(entry)
            z.write(file, entry)
    with zipfile.ZipFile(path) as z:
        if z.testzip():
            raise ValueError("archive verification failed")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return digest + "  " + name


def smoke():
    with tempfile.TemporaryDirectory(prefix="amo-release-") as tmp:
        with zipfile.ZipFile(OUT / "AMO-source.zip") as src:
            if any(
                set(Path(name).parts) & {"node_modules", ".runtime", ".venv", "private"}
                or name.endswith((".db", ".sqlite", ".log", ".jsonl"))
                for name in src.namelist()
            ):
                raise ValueError("Unexpected local data")
            src.extractall(tmp)
        with zipfile.ZipFile(OUT / "AMO-extension.zip") as ext:
            manifest = json.loads(ext.read("manifest.json"))
            if manifest["manifest_version"] != 3:
                raise ValueError("Expected MV3")
            for name in ext.namelist():
                if ext.read(name) != (Path(tmp) / "extension/dist" / name).read_bytes():
                    raise ValueError(name)
        subprocess.run(
            [
                sys.executable,
                "-c",
                """
from pathlib import Path
import amo
from amo.api import create_app
from fastapi.testclient import TestClient
assert Path(amo.__file__).resolve().is_relative_to(Path.cwd())
with TestClient(create_app(port=18765), base_url='http://127.0.0.1:18765') as client:
    assert client.get('/api/health').is_success
    assert 'text/html' in client.get('/').headers['content-type']
""",
            ],
            cwd=tmp,
            env={**os.environ, "AMO_HOME": str(Path(tmp) / "state"), "PYTHONPATH": tmp},
            check=True,
        )


def main():
    OUT.mkdir(exist_ok=True)
    names = (
        subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
        .decode()
        .split("\0")
    )
    files = [(ROOT / key, key) for key in names if key]
    if any(
        "private/" in key or key.endswith((".sqlite3", ".joblib", ".onnx", ".env"))
        for _, key in files
    ):
        raise ValueError("Unexpected private artifact in tracked files")
    ext = ROOT / "extension/dist"
    web = ROOT / "web/dist"
    for required in (ext / "manifest.json", web / "index.html"):
        if not required.is_file():
            raise FileNotFoundError(required)
    assets = [p for folder in (ext, web) for p in folder.rglob("*") if p.is_file()]
    files.extend((p, p.relative_to(ROOT).as_posix()) for p in assets)
    lines = [
        archive("AMO-source.zip", files),
        archive(
            "AMO-extension.zip",
            [
                (p, p.relative_to(ext).as_posix())
                for p in assets
                if p.is_relative_to(ext)
            ],
        ),
    ]
    smoke()
    (OUT / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="ascii")
    print(*lines, sep="\n")


if __name__ == "__main__":
    main()
