from types import SimpleNamespace

import pytest

from amo import review_panel as rp
from amo.multiturn import VERSION


def test_shadow_only_no_rewrites(monkeypatch):
    source = {"turns": 3, "consensus": "B", "leader": "B"}
    monkeypatch.setattr(rp, "diagnostics", lambda *_: source)
    monkeypatch.setattr(rp, "_reference_path", lambda _: None)
    monkeypatch.setattr(rp, "_load_snapshot", lambda _: (None, {}))
    frames = [
        ({"version": VERSION, "scores": {"A": p, "B": 1 - p}}, {})
        for p in (0.01, 0.04, 0.09)
    ]
    monkeypatch.setattr(rp, "_history", lambda *_: frames)
    monkeypatch.setattr(rp, "signal", lambda _, ev: ev)
    db = SimpleNamespace(
        execute=lambda _: SimpleNamespace(fetchone=lambda: ['"2026-12-18T10:00:00Z"'])
    )
    index = SimpleNamespace(db=db)
    base = {"metadata": {"configured_model": "A"}}
    assert rp.panel(index, "r", base) == {**source, "review_suggested": True}
    assert rp.panel(index, "r", base | {"response_model": "A"})["review_suggested"]
    for record in (
        {},
        {"metadata": {"configured_model": "B"}},
        base | {"requested_models": ["C"]},
        base | {"reported_models": ["A", "B"]},
        base | {"response_model": "B"},
        base | {"routing_conflict": True},
    ):
        assert rp.panel(index, "r", record) == source
    assert "review_suggested" not in source


@pytest.mark.parametrize("turns", [0, 1, 2])
def test_no_short_or_empty_suggestion(monkeypatch, turns):
    partial = {"turns": turns, "leader": "C"}
    monkeypatch.setattr(rp, "diagnostics", lambda *_: partial)
    assert rp.panel(None, "r", {}) is partial
