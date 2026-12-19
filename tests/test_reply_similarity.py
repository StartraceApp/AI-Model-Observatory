import json
import sqlite3
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from amo.ml.features import extract
from amo.reply_link import reply_id
from amo.reply_similarity import (
    has_history,
    historical_match,
    match_stored,
    reference_match,
)
from amo.storage import DEFAULTS

TEXT = "本地窗口已经更新。打开页面能看清楚当前的进度和每一步的记录。\n\n另外两项还在等待，稍后会逐一显示。"
THREAD, TURN = str(uuid4()), str(uuid4())


@pytest.fixture
def index(tmp_path):
    db = sqlite3.connect(tmp_path / "amo.sqlite3")
    db.execute(
        "CREATE TABLE replies(id, client, source, phase, observed_at, updated_at, review, record)"
    )
    db.execute("CREATE INDEX time_idx ON replies(observed_at)")
    db.execute("CREATE TABLE settings(name, value)")
    started = datetime.now(UTC) - timedelta(minutes=10)
    db.execute(
        "INSERT INTO settings VALUES('monitor_since',?)",
        (json.dumps((started - timedelta(hours=2)).isoformat()),),
    )
    state = SimpleNamespace(
        db=db,
        settings=DEFAULTS | {"monitor_enabled": True},
        key=lambda *args: "/".join(args),
        started=started,
    )
    yield state
    db.close()


def add(
    index,
    label,
    *,
    seconds=-60,
    ident=None,
    features=None,
    main=True,
    source="live",
    quarantine=False,
):
    stamp = (index.started + timedelta(seconds=seconds)).isoformat()
    record = {
        "metadata": {"configured_model": label, "background_main": main},
        "features": features if features is not None else extract(TEXT),
        "timing": {"started_at": stamp},
    }
    index.db.execute(
        "INSERT INTO replies VALUES(?,?,?,?,?,?,?,?)",
        (
            ident or str(uuid4()),
            "codex",
            source,
            "final",
            stamp,
            stamp,
            "quarantined" if quarantine else "pending",
            json.dumps(record),
        ),
    )


def match(index, **args):
    return historical_match(
        index,
        THREAD,
        TURN,
        {
            "state": "active",
            "started_at": index.started.isoformat(),
            "configured_model": "current-choice",
        },
        **args,
    )


def test_single_group_matches_draft_and_multiway_ties_are_visible(index):
    import sys

    heavy_before = "scipy.spatial" in sys.modules
    assert not has_history(index)
    add(index, "historical-A")
    assert has_history(index)
    assert ("scipy.spatial" in sys.modules) == heavy_before
    one = match(index, draft=TEXT)
    assert (one["label"], one["config_count"], one["distance"], one["score"]) == (
        "historical-A",
        1,
        0,
        1,
    )
    add(index, "historical-B")
    tied = match(index, draft=TEXT)
    assert tied["labels"] == ["historical-A", "historical-B"] and tied["label"] is None
    assert tied["sample_count"] == 2 and tied["config_count"] == 2


def test_distance_uses_measured_structure_independently_of_current_label(index):
    f = extract(TEXT)
    f["behavior"]["sentence_chars_mean"] *= 2
    add(index, "a-different-configuration", features=f)
    result = match(index, draft=TEXT)
    assert result["distance"] == pytest.approx((1 / 3) / result["dimensions"])
    assert result["score"] == pytest.approx(1 - result["distance"])
    add(index, "closer")
    assert match(index, draft=TEXT)["label"] == "closer"


def test_temporal_policy_and_comparability_boundaries(index):
    add(index, "future", seconds=1)
    add(index, "before-opt-in", seconds=-3 * 3600)
    add(index, "not-main", main=False)
    add(index, "imported", source="import")
    add(index, "quarantined", quarantine=True)
    add(index, "unrelated", features=extract(TEXT) | {"task": "math"})
    add(
        index,
        "no-common-vector",
        features=extract(TEXT) | {"behavior": {"sentence_chars_mean": 2}},
    )
    add(index, "self", ident=reply_id(index, THREAD, TURN))
    assert match(index, draft=TEXT) is None
    assert match(index, draft="短") is None
    add(index, "eligible")
    index.settings["store_vectors"] = True
    assert not has_history(index) and match(index, draft=TEXT) is None


def test_finished_reply_reads_stored_features_and_excludes_post_start_samples(index):
    record_id = reply_id(index, THREAD, TURN)
    add(index, "near")
    add(index, "later", seconds=1)
    add(index, "self", seconds=0, ident=record_id)
    result = historical_match(index, THREAD, TURN, {"state": "final"}, draft="ignored")
    assert result["label"] == "near" and result["sample_count"] == 1
    assert match_stored(index, record_id) == result


def control(label, prompt, factor=1):
    features = extract(TEXT)
    features["behavior"]["sentence_chars_mean"] *= factor
    return {"prompt_id": prompt, "configured_model": label, "features": features}


def write_controls(tmp_path, samples, kind="codex_controlled"):
    directory = tmp_path / "references"
    directory.mkdir(exist_ok=True)
    file = directory / "reply-controls-v1.json"
    file.write_text(
        json.dumps(
            {
                "format": "amo-reply-controls-v1",
                "version": "test-v1",
                "source_kind": kind,
                "source_label": "独立公开对照",
                "samples": samples,
            }
        ),
        encoding="utf8",
    )
    return file


def test_controls_use_same_prompts_and_do_not_mix_user_history(index, tmp_path):
    # The nearest local row and the unpaired single-model prompt cannot win.
    add(index, "local-identical")
    first = control("a", "first", 2)
    write_controls(
        tmp_path,
        [
            first,
            first,
            control("b", "first", 3),
            control("a", "second", 1.5),
            control("b", "second", 4),
            control("b", "unpaired"),
            control("outsider", "alone"),
        ],
    )
    result = match(index, draft=TEXT)
    assert result["label"] == "a" and result["pool"] == "controlled_reference"
    assert result["samples_by_config"] == {"a": 2, "b": 2}
    assert (
        result["sample_count"],
        result["prompt_count"],
        result["available_config_count"],
    ) == (4, 2, 3)
    assert result["version"] == "test-v1"
    assert result["distance"] == pytest.approx((0.5 / 2.5) / result["dimensions"])


def test_repeated_responses_have_one_median_distance_per_model_prompt(index, tmp_path):
    write_controls(
        tmp_path,
        [
            control("org/a", "q"),
            control("org/a", "q", 4),
            control("org/a", "q", 5),
            control("org/b", "q", 2),
        ],
        "public_model_responses",
    )
    assert has_history(index)
    result = reference_match(index, extract(TEXT))
    assert result["labels"] == ["org/b"] and result["pool"] == "public_reference"
    assert result["comparison_count"] == 2 and result["samples_by_config"] == {
        "org/a": 3,
        "org/b": 1,
    }
    # Explicitly disclosed settings in public-model references are never reclassified as Codex.
    assert result["prompt_count"] == 1
    index.settings["inference_enabled"] = False
    assert reference_match(index, extract(TEXT)) is None and not has_history(index)


def test_bad_or_incomparable_controls_fall_back_to_live_history(index, tmp_path):
    add(index, "local")
    one = control("a", "not-shared")
    diff = control("b", "not-shared")
    diff["features"]["language"] = "en"
    path = write_controls(tmp_path, [one, diff])
    assert match(index, draft=TEXT)["pool"] == "local_history"
    write_controls(tmp_path, [one, control("b", "not-shared")], "unsupported")
    assert match(index, draft=TEXT)["pool"] == "local_history"
    path.write_text("truncated", encoding="utf8")
    assert match(index, draft=TEXT)["label"] == "local"


def test_snapshot_version_can_score_a_preexisting_authorized_completed_record(
    index, tmp_path
):
    write_controls(tmp_path, [control("a", "shared"), control("b", "shared")])
    ident = reply_id(index, THREAD, TURN)
    add(index, "previous", seconds=-3 * 3600, ident=ident)
    result = match_stored(index, ident)
    assert result["labels"] == ["a", "b"] and result["sample_count"] == 2


def test_cross_task_only_when_a_same_language_balanced_panel_is_missing(
    index, tmp_path
):
    same = control("same", "prompt-1", 2)
    first = control("other-a", "prompt-2")
    second = control("other-b", "prompt-2", 3)
    for sample in (first, second):
        sample["features"]["task"] = "math"
    write_controls(tmp_path, [same, first, second])
    cross = match(index, draft=TEXT)
    assert (cross["match_scope"], cross["label"], cross["sample_count"]) == (
        "same_language",
        "other-a",
        2,
    )
    write_controls(tmp_path, [same, control("same-b", "prompt-1", 4), first, second])
    exact = match(index, draft=TEXT)
    assert (exact["match_scope"], exact["label"], exact["sample_count"]) == (
        "same_task",
        "same",
        2,
    )
