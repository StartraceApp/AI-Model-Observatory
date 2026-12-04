"""AMO's passive model-attribution API. Loading a model is optional."""

import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path

from .features import PREFIXES, VERSION, extract, prefixes, sanitize

__all__ = ["PREFIXES", "VERSION", "extract", "predict", "prefixes", "sanitize"]


def client_dir(root: Path, client: str) -> Path:
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", client):
        raise ValueError("invalid client")
    return Path(root) / client


@lru_cache(maxsize=4)
def _load(path: Path, checksum: str, stamp: int):
    import joblib

    # Only load locally trained artifacts in the trusted private AMO directory.
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != checksum:
            raise ValueError("model digest mismatch")
        stream.seek(0)
        return joblib.load(stream)


def _empty(reason: str) -> dict:
    return {
        "status": "insufficient",
        "label": None,
        "probabilities": {},
        "reason": reason,
    }


def predict(
    features: dict,
    client: str,
    model_dir: Path,
    metadata: dict | None = None,
    *,
    partial=False,
) -> dict:
    try:
        directory = client_dir(model_dir, client)
        pointer = json.loads((directory / "active.json").read_text(encoding="utf-8"))
        version = pointer["version"]
        if not re.fullmatch(r"[0-9a-f]{32}", version):
            return _empty("invalid_version")
        path = directory / version / "model.joblib"
        bundle = _load(path, pointer["sha256"], path.stat().st_mtime_ns)
        if (
            bundle["client"] != client
            or bundle["version"] != VERSION
            or features.get("version") != VERSION
        ):
            return _empty("incompatible_features")
        if features.get("usable_tokens", 0) < bundle["min_tokens"]:
            return _empty("short_response")
        row = {
            "features": features,
            "metadata": metadata or {},
            "prefix_tokens": features.get("estimated_tokens") if partial else None,
        }
        schemes = {}
        for name, model in bundle["models"].items():
            equivalent = bundle.get("equivalent", {}).get(name)
            if equivalent:
                schemes[name] = {
                    **schemes[equivalent],
                    "scheme": name,
                    "same_as": equivalent,
                }
            else:
                schemes[name] = model.predict_one(row)
        primary = (
            "B"
            if (features.get("tools") or features.get("timing"))
            and bundle["uses_context"]
            else "A"
        )
        return {
            **schemes[primary],
            "primary": primary,
            "schemes": schemes,
            "model_version": version,
            "provisional": partial,
        }
    except FileNotFoundError:
        return _empty("untrained")
    except Exception as error:  # noqa: BLE001 -- incompatible optional estimators must not interrupt collection
        return _empty("model_unavailable:" + type(error).__name__)
