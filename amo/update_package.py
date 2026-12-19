"""Integrity-checked, reversible application updates. User data is outside this tree."""

import hashlib
import io
import json
import os
import re
import stat
import tempfile
import tomllib
import zipfile
from pathlib import Path, PureWindowsPath

REPO = "a13718434469/AI-Model-Observatory"
MANIFEST = "startrace-release.json"
MAX_ZIP = 35_000_000
MAX_TOTAL = 90_000_000
VERSION = r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}"
REQUIRED = {
    "amo/__init__.py",
    "amo/api.py",
    "amo/cli.py",
    "amo/github_update.py",
    "amo/update_package.py",
    "web/dist/index.html",
    "uv.lock",
    "pyproject.toml",
    "Install-AMO.cmd",
}


class ManualUpdate(ValueError):
    """An installation requires human review before any files change."""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def _valid(name):
    if (
        not isinstance(name, str)
        or len(name) > 200
        or not re.fullmatch(r"[a-zA-Z0-9_./-]+", name)
    ):
        return False
    parts = name.split("/")
    if any(
        not part
        or part.startswith(".")
        or part.endswith(".")
        or PureWindowsPath(part).is_reserved()
        for part in parts
    ):
        return False
    if len(parts) == 1:
        return name in {
            MANIFEST,
            "README.md",
            "pyproject.toml",
            "uv.lock",
            "amo.sh",
        } or name.endswith(".cmd")
    return (
        parts[0] in {"amo", "web", "extension", "models", "docs", "scripts"}
        and not any(p.lower() in {"node_modules", "__pycache__"} for p in parts)
        and not name.lower().endswith((".sqlite", ".sqlite3", ".log", ".jsonl", ".db"))
    )


def _manifest(data, version):
    info = json.loads(data)
    if (
        not isinstance(info, dict)
        or info.get("format") != 1
        or info.get("repository") != REPO
        or info.get("version") != version
        or not re.fullmatch(VERSION, version)
    ):
        raise ValueError("wrong release")
    files = info.get("files")
    if (
        not isinstance(files, dict)
        or not REQUIRED.issubset(files)
        or len(files) > 1500
        or len({name.lower() for name in files}) != len(files)
        or any(
            not _valid(n)
            or n.lower() == MANIFEST
            or not isinstance(v, str)
            or not re.fullmatch(r"[0-9a-f]{64}", v)
            for n, v in files.items()
        )
    ):
        raise ValueError("invalid file list")
    return files


def unpack(payload, version, expected):
    if len(payload) > MAX_ZIP or digest(payload) != expected:
        raise ValueError("digest mismatch")
    with zipfile.ZipFile(io.BytesIO(payload)) as z:
        infos = z.infolist()
        if not 1 <= len(infos) <= 1501 or sum(f.file_size for f in infos) > MAX_TOTAL:
            raise ValueError("package too large")
        files = {}
        for f in infos:
            if (
                f.filename != f.orig_filename
                or not _valid(f.filename)
                or f.filename in files
                or f.flag_bits & 1
                or stat.S_ISLNK(f.external_attr >> 16)
                or f.compress_type not in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED)
            ):
                raise ValueError("unsafe file")
            files[f.filename] = z.read(f)
    hashes = _manifest(files[MANIFEST], version)
    if {k: digest(v) for k, v in files.items() if k != MANIFEST} != hashes:
        raise ValueError("content mismatch")
    version_line = f'__version__ = "{version}"'.encode()
    if version_line not in files["amo/__init__.py"].splitlines():
        raise ValueError("version mismatch")
    return files


def _path(root, name):
    path = root / name
    current = path
    while current != root:
        if current.is_symlink() or current.is_junction():
            raise ManualUpdate("linked path")
        current = current.parent
    if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
        raise ManualUpdate("non-regular file")
    return path


def baseline(root, current):
    if (root / ".git").exists() or (root / ".git").is_symlink():
        raise ManualUpdate("source checkout")
    data = _path(root, MANIFEST).read_bytes()
    return _manifest(data, current) | {MANIFEST: digest(data)}


def _requirements(project, lock, version):
    spec = tomllib.loads(project.decode("utf8"))
    dependencies = tomllib.loads(lock.decode("utf8"))
    package = spec["project"]
    matches = [p for p in dependencies["package"] if p["name"] == package["name"]]
    if (
        len(matches) != 1
        or package.pop("version") != version
        or matches[0].pop("version") != version
    ):
        raise ValueError("package version mismatch")
    return (spec, dependencies)


def plan(root, current, version, files):
    """Reject local edits, path conflicts, dependency or schema changes."""
    old = baseline(root, current)
    new = {name: digest(data) for name, data in files.items()}
    if new != _manifest(files[MANIFEST], version) | {MANIFEST: new[MANIFEST]}:
        raise ValueError("invalid file list")
    if tuple(map(int, version.split("."))) <= tuple(map(int, current.split("."))):
        raise ValueError("downgrade")
    for name in old.keys() | new.keys():
        path = _path(root, name)
        if name in old:
            if (
                not path.is_file()
                or path.stat().st_size > MAX_TOTAL
                or digest(path.read_bytes()) != old[name]
            ):
                raise ManualUpdate("local changes")
        elif path.exists():
            raise ManualUpdate("unmanaged file")
    before = _requirements(
        (root / "pyproject.toml").read_bytes(), (root / "uv.lock").read_bytes(), current
    )
    after = _requirements(files["pyproject.toml"], files["uv.lock"], version)
    changed = sorted(
        n for n in old.keys() | new.keys() if n != MANIFEST and old.get(n) != new.get(n)
    )
    if before != after or any(n.startswith("amo/migrations/") for n in changed):
        raise ManualUpdate("runtime change")
    return changed + [MANIFEST]


def replace_release(root, current, version, files, start):
    """Only replace manifest-owned files. Roll back on write or health failure."""
    changes = plan(root, current, version, files)
    backups = root / ".startrace-backups"
    if backups.is_symlink() or backups.is_junction():
        raise ManualUpdate("linked backups")
    backups.mkdir(exist_ok=True)
    backup = Path(tempfile.mkdtemp(dir=backups, prefix=current + "-"))
    moved = []
    with tempfile.TemporaryDirectory(dir=root, prefix=".startrace-stage-") as staging:
        for name in changes:
            if name in files:
                temp = Path(staging) / name
                temp.parent.mkdir(parents=True, exist_ok=True)
                temp.write_bytes(files[name])
        try:
            for name in changes:
                path = _path(root, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                saved = backup / name
                if path.exists():
                    saved.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(path, saved)
                moved.append(name)
                if name in files:
                    os.replace(Path(staging) / name, path)
            start(version)
        except BaseException:
            for name in reversed(moved):
                path = root / name
                saved = backup / name
                if saved.exists():
                    os.replace(saved, path)
                elif path.is_file():
                    temp = Path(staging) / name
                    os.replace(path, temp)
            raise
    return backup
