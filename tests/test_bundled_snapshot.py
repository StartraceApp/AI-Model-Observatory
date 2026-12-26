"""The short-lived CLI and Stop hooks must produce the full verifier's scores."""

import gzip
import hashlib
import json
import lzma
from types import SimpleNamespace

import pytest

from amo import reference_setup, reply_similarity, reply_style


@pytest.mark.parametrize(
    "suffix, encode", [(".gz", gzip.compress), (".xz", lzma.compress)]
)
def test_reference_install_checks_content_and_keeps_custom_library(
    tmp_path, monkeypatch, suffix, encode
):
    payload = b'{"fixture":1}'
    monkeypatch.setattr(reference_setup, "SIZE", len(payload))
    monkeypatch.setattr(reference_setup, "DIGEST", hashlib.sha256(payload).hexdigest())
    source = tmp_path / ("reference.json" + suffix)
    target = tmp_path / "references/reply-controls-v1.json"
    for invalid in (payload + b"!", b'{"fixture":2}'):
        source.write_bytes(encode(invalid))
        with pytest.raises(ValueError, match="完整性"):
            reference_setup.install(tmp_path, source)
        assert not target.exists()
    source.write_bytes(encode(payload))
    reference_setup.install(tmp_path, source)
    assert target.read_bytes() == payload
    target.write_bytes(b"custom")
    reference_setup.install(tmp_path, source)
    assert target.read_bytes() == b"custom"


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
