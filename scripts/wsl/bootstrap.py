"""Install a pinned Linux uv binary into AMO's private runtime directory."""

import hashlib
import os
import platform
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

# Linux wheels and their published SHA-256 values, from PyPI's uv 0.13.1 release.
ARTIFACTS = {
    "x86_64": (
        (
            "14/0b/6602a613533602e7a083e908c4375f9b0e78a94ba2e21c29b21c41a0a611/"
            "uv-0.13.1-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
        ),
        "696dcf6d807d85da978f4db8472da81dccc1254b18b52cbd1367c4d923c421e0",
    ),
    "aarch64": (
        (
            "9f/6a/ff4c51a245345a167eed090e8cea27d5979e8b665c97617805bb8748966f/"
            "uv-0.13.1-py3-none-manylinux_2_17_aarch64.manylinux2014_aarch64.musllinux_1_1_aarch64.whl"
        ),
        "f2518450da2f6d0ea8a943c9f402abda63d5a66acc9999216c2792115b922ba4",
    ),
}


def main():
    runtime = Path(os.environ["AMO_WSL_ENV"])
    binary = runtime / "bin" / "uv"
    arch = platform.machine()
    if arch not in ARTIFACTS:
        raise SystemExit(
            "Provide a native Linux uv executable on PATH for this architecture."
        )
    artifact, expected = ARTIFACTS[arch]
    url = "https://files.pythonhosted.org/packages/" + artifact
    cache = runtime / "downloads" / Path(artifact).name
    cache.parent.mkdir(parents=True, exist_ok=True)
    binary.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=runtime) as temp:
        wheel = cache
        if not wheel.exists():
            if "--offline" in sys.argv:
                raise SystemExit(f"Offline installation requires {cache}")
            wheel = Path(temp) / cache.name
            with (
                urllib.request.urlopen(url, timeout=60) as response,
                wheel.open("wb") as out,
            ):
                shutil.copyfileobj(response, out)
        if hashlib.sha256(wheel.read_bytes()).hexdigest() != expected:
            raise SystemExit(f"Invalid uv archive checksum: {wheel}")
        candidate = Path(temp) / "uv"
        with zipfile.ZipFile(wheel) as archive:
            candidate.write_bytes(archive.read("uv-0.13.1.data/scripts/uv"))
        candidate.chmod(0o700)
        if wheel != cache:
            wheel.replace(cache)
        candidate.replace(binary)


if __name__ == "__main__":
    main()
