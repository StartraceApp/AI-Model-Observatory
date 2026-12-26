"""Developer tool to pin the MIT Dubias SDK, score bank and tokenizer projections.

Requires GitHub CLI, curl and pyarrow. Reads the pinned public GitHub + npm files.
Never called by the app. Review manifest and pin its checksum in amo/dubias.py.
"""

import hashlib
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = "Ikaleio/dubias"
COMMIT = "fec1f13a4a747eddbe6b787dd07d4d70a6eb5c08"
NPM = "0.0.1797940686959"
BINARY_SIZE = 13_127_708
ROOT = Path(__file__).resolve().parents[1]
PYTHON = "sdk/python/src/lmfpd/"
VENDOR = ROOT / "amo" / "dubias_vendor"
DATA = ROOT / "third_party" / "dubias"
MODULES = [
    "_analysis.py",
    "_challenge.py",
    "_codec.py",
    "_context.py",
    "_features.py",
    "_ranker.py",
    "_rerank.py",
    "_sequence.py",
    "_types.py",
]
PATHS = [
    "LICENSE",
    "sdk/python/pyproject.toml",
    "data/tokenizer_bank.json",
    PYTHON + "templates.json",
    *(PYTHON + name for name in MODULES),
]


def gh(path):
    return subprocess.check_output(
        [
            "gh",
            "api",
            "--hostname",
            "github.com",
            f"repos/{REPO}/{path}",
            "-H",
            "Accept: application/vnd.github.raw+json",
        ],
        timeout=45,
    )


def sha(data):
    return hashlib.sha256(data).hexdigest()


def release():
    import base64
    import io
    import tarfile

    import pyarrow as pa

    expected = "1dud2HttmlQSm1WNeWH47mB/c5tScTNK7xIoZ+BE0sqSfTH4LueA7lLjtkT3nUxG49N6wtIj3QG4ltqs1BzuMg=="
    tgz = subprocess.check_output(
        [
            "curl.exe",
            "-fsSL",
            "--max-time",
            "40",
            f"https://registry.npmjs.org/lmfpd-data/-/lmfpd-data-{NPM}.tgz",
        ],
        timeout=45,
    )
    if hashlib.sha512(tgz).digest() != base64.b64decode(expected):
        raise ValueError("Unexpected npm package")
    with tarfile.open(fileobj=io.BytesIO(tgz), mode="r:gz") as payload:
        bank = payload.extractfile("package/bundle.json").read()
        desc = json.loads(bank)["files"]["shared_detector.bin"]
        chunks = b"".join(
            payload.extractfile("package/chunks/" + name).read()
            for name in desc["parts"]
        )
    data = pa.decompress(
        chunks, decompressed_size=BINARY_SIZE, codec="zstd", asbytes=True
    )
    if (
        len(chunks) != desc["bytes"]
        or hashlib.sha256(data).hexdigest()
        != "3910a6041914fdcee18b55bbd7e210a1d59164087365d81e934023549a8b0a82"
    ):
        raise ValueError("Invalid reference archive")
    return bank, data


def main():
    metadata = json.loads(gh(f"git/trees/{COMMIT}?recursive=1"))
    if metadata["sha"] != COMMIT or metadata["truncated"]:
        raise ValueError("Unexpected upstream revision")
    tree = {f["path"]: f for f in metadata["tree"]}

    def download(name):
        info = tree[name]
        if info["type"] != "blob" or info["size"] > 24_000_000:
            raise ValueError(name)
        try:
            data = gh("git/blobs/" + info["sha"])
        except subprocess.SubprocessError:
            data = gh(f"contents/{name}?ref={COMMIT}")
        key = hashlib.sha1(
            f"blob {len(data)}\0".encode() + data, usedforsecurity=False
        ).hexdigest()
        if len(data) != info["size"] or key != info["sha"]:
            raise ValueError(name)
        print("Verified", name, len(data), flush=True)
        return data

    with ThreadPoolExecutor(max_workers=5) as pool:
        js = pool.submit(release)
        inputs = dict(zip(PATHS, pool.map(download, PATHS), strict=True))
        inputs["bundle.json"], inputs["data/shared_detector.bin"] = js.result()
    if (
        hashlib.sha1(
            f"blob {BINARY_SIZE}\0".encode() + inputs["data/shared_detector.bin"],
            usedforsecurity=False,
        ).hexdigest()
        != tree["data/shared_detector.bin"]["sha"]
    ):
        raise ValueError("GitHub and npm differ")
    import tomllib

    version = tomllib.loads(inputs["sdk/python/pyproject.toml"].decode())["project"][
        "version"
    ]
    book = json.loads(inputs["bundle.json"])
    # As in _data._reference_data, only the model descriptors are needed by the
    # upstream frozen detector. Keep the reference features in its native arrays.
    bank = {
        "built_at": book["built_at"],
        "models": [
            {
                key: m[key]
                for key in [
                    "id",
                    "display_name",
                    "family",
                    "family_name",
                    "response_count",
                ]
            }
            for m in book["models"]
        ],
    }
    outputs = {
        DATA / "bank.json": (
            json.dumps(bank, ensure_ascii=False, indent=2) + "\n"
        ).encode(),
        DATA / "LICENSE": inputs["LICENSE"],
        DATA / "tokenizer_bank.json": inputs["data/tokenizer_bank.json"],
        DATA / "shared_detector.bin": inputs["data/shared_detector.bin"],
        VENDOR / "templates.json": inputs[PYTHON + "templates.json"],
        VENDOR
        / "__init__.py": b'"""Dubias (lmfpd) offline SDK subset, MIT. See third_party/dubias/LICENSE."""\n',
    }
    for mod in MODULES:
        data = inputs[PYTHON + mod]
        if mod == "_challenge.py":
            if data.count(b'files("lmfpd")') != 1:
                raise ValueError("Recheck upstream template lookup")
            data = data.replace(b'files("lmfpd")', b"files(__package__)")
        outputs[VENDOR / mod] = data
    descriptor = {
        "repository": REPO,
        "revision": COMMIT,
        "sdk": version,
        "npm": f"lmfpd-data@{NPM}",
        "upstream_sha256": {key: sha(v) for key, v in inputs.items()},
        "files": {p.relative_to(ROOT).as_posix(): sha(v) for p, v in outputs.items()},
    }
    manifest = DATA / "manifest.json"
    outputs[manifest] = (
        json.dumps(descriptor, indent=2, sort_keys=True) + "\n"
    ).encode()
    for path, data in outputs.items():
        if path.exists() and path.read_bytes() != data:
            raise FileExistsError(
                f"Review upstream changes before replacing {path.name}"
            )
    for path, data in outputs.items():
        if not path.exists():
            path.parent.mkdir(exist_ok=True, parents=True)
            with path.open("xb") as f:
                f.write(data)
    print("Manifest SHA256", sha(outputs[manifest]))
    print(json.dumps(descriptor["files"], indent=2))


if __name__ == "__main__":
    main()
