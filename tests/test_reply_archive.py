"""Preserve a stored aggregate score and limits across a reference replacement."""
from amo import reply_similarity as sim


def test_pinned_terms_only_use_matching_archive(tmp_path, monkeypatch):
    path = tmp_path / "reply-controls-v1.json"
    key = "c" * 64
    archive = tmp_path / f"reply-archive-{key}.json"
    archive.touch()
    current = ({}, {"labels": ["x", "y"], "ensemble": {"terms": {"id": "a" * 64}}})
    prior = ({}, {"labels": ["x", "y"], "ensemble": {"terms": {"id": key}}})
    reads = []

    def load(p):
        reads.append(p)
        if p == path:
            return current
        assert p == archive
        return prior

    monkeypatch.setattr(sim, "_load_snapshot", load)
    for bad in ("a" * 64, "../relative", "f", 1, None):
        assert sim._snapshot_for_reply(path, {"style_evidence": {"id": bad}}) is current
    assert set(reads) == {path}
    stored = {"style_evidence": {"id": key}}
    assert sim._snapshot_for_reply(path, stored) is prior
    current[1]["labels"] = ["v", "x", "x2", "y", "z"]
    assert sim._snapshot_for_reply(path, stored) is prior
    current[1]["labels"] = ["v", "x", "z"]
    assert sim._snapshot_for_reply(path, stored) is current
    current[1]["labels"] = ["x", "y"]
    prior[1]["labels"].reverse()
    assert sim._snapshot_for_reply(path, stored) is current
    prior[1]["labels"].reverse()
    prior[1]["ensemble"]["terms"]["id"] = "wrong"
    assert sim._snapshot_for_reply(path, stored) is current
    prior = ({}, None)
    assert sim._snapshot_for_reply(path, stored) is current
