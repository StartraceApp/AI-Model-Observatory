"""The short-lived CLI and Stop hooks must produce the full verifier's scores."""

import gzip
import hashlib
import json
from types import SimpleNamespace

from amo import reference_setup, reply_similarity, reply_style


def test_packaged_decoder_preserves_every_model_field(monkeypatch):
    with gzip.open(reference_setup.SOURCE, "rb") as stream:
        raw = stream.read()
    assert len(raw) == reference_setup.SIZE
    assert hashlib.sha256(raw).hexdigest() == reference_setup.DIGEST
    original = json.loads(raw)
    assert reply_style.artifact_matches(original["style_model"], original)
    seen = []
    monkeypatch.setattr(reply_style, "artifact_matches", lambda *args: seen.append(1))
    document, model = reply_similarity._read_reference.__wrapped__(
        SimpleNamespace(read_bytes=lambda: raw), None
    )
    assert document == original and model == original["style_model"] and not seen
    assert len(model["ensemble"]["catalog"]["labels"]) == 34
    monkeypatch.setattr(reply_style, "VERSION", "next-extractor")
    assert not reply_style.artifact_compatible(model, document)


def test_custom_model_still_requires_the_full_verifier(monkeypatch):
    raw = b'\xef\xbb\xbf{"style_model": {"format": "custom"}}'
    monkeypatch.setattr(reference_setup, "SIZE", len(raw))
    calls = []

    def check(model, document):
        calls.append((model, document))
        return False

    monkeypatch.setattr(reply_style, "artifact_matches", check)
    document, model = reply_similarity._read_reference.__wrapped__(
        SimpleNamespace(read_bytes=lambda: raw), None
    )
    assert calls == [(document["style_model"], document)] and model is None
