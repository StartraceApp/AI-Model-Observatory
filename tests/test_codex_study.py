import json
import subprocess
import sys

import pytest

from amo.codex_study import main, study
from amo.engine import ingest
from amo.schema import Event
from amo.storage import Store, dump


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path / "with # 中文")
    with store.db(True) as db:
        db.executemany(
            "INSERT INTO settings VALUES (?,?)",
            [("features_enabled", "false"), ("save_raw", "true")],
        )
    return store


def turn(
    store,
    n,
    *,
    message=None,
    thread="private-thread",
    client="codex",
    source="live",
    phase="final",
    tools=(),
    **meta,
):
    result = ingest(
        store,
        Event(
            event_id=f"private-event-{n}",
            message_id=message or f"private-message-{n}",
            conversation_id=thread,
            client=client,
            source=source,
            phase=phase,
            sequence=n,
            observed_at=f"2026-11-02T00:00:{n:02d}Z",
            metadata=meta,
            tools=list(tools),
            text="private-answer",
            prompt="private-prompt",
        ),
    )
    assert result["accepted"]


def test_final_dedup_thread_and_latest_partial(store):
    config = {
        "configured_model": "alpha",
        "reasoning_effort": "high",
        "client_version": "2.0",
    }
    turn(
        store,
        1,
        message="same",
        **config,
        model_slug="alpha",
        reasoning_output_tokens=0,
    )
    turn(
        store,
        2,
        message="same",
        source="import",
        configured_model="ignored",
        reasoning_output_tokens=999,
    )
    turn(store, 3, message="also", phase="partial", **config)
    turn(
        store,
        4,
        message="also",
        source="import",
        **config,
        requested_model_slug="alpha",
        resolved_model_slug="beta",
        reasoning_output_tokens=10,
    )
    turn(store, 5, thread="private-other", **config)
    turn(store, 6, phase="partial", configured_model="new", reasoning_effort="low")
    turn(store, 7, source="replay")
    turn(store, 8, client="chatgpt")
    turn(store, 9, phase="cancelled")
    turn(store, 10, phase="error")
    result = study(store)
    assert result["partial"] == 1
    assert result["recent"] == {
        "configured": "new",
        "effort": "low",
        "version": None,
        "reported": None,
        "phase": "partial",
        "updated_at": "2026-11-02T00:00:06+00:00",
        "assisted": None,
        "mixed_configuration": None,
    }
    (group,) = result["groups"]
    assert (group["configured"], group["effort"], group["version"]) == (
        "alpha",
        "high",
        "2.0",
    )
    assert (group["n"], group["threads"], group["reported"], group["rerouted"]) == (
        3,
        2,
        2,
        1,
    )
    assert (group["reasoning_median"], group["reasoning_n"]) == (5, 2)
    assert "private" not in dump(result)


def test_missing_zeros_paired_cache_and_tool_outcomes(store):
    turn(
        store,
        1,
        configured_model="a",
        input_tokens=100,
        cached_input_tokens=0,
        output_tokens=0,
        tests_passed=4,
        tests_failed=0,
        tools=[{"name": "private-tool", "status": "returned"}],
    )
    turn(
        store,
        2,
        configured_model="a",
        input_tokens=10,
        cached_input_tokens=10,
        output_tokens=4,
        tests_passed=0,
        tests_failed=2,
        tools=[{"name": "x", "status": "failed"}, {"name": "y", "status": "ok"}],
    )
    turn(store, 3, configured_model="a", input_tokens=99)
    turn(store, 4, configured_model="a", input_tokens=1, cached_input_tokens=2)
    turn(
        store,
        5,
        configured_model="a",
        reasoning_effort="low",
        input_tokens=0,
        cached_input_tokens=0,
        tools=[{"name": "x", "status": "started"}],
    )
    turn(
        store,
        6,
        configured_model="a",
        client_version="other",
        input_tokens=9,
        cached_input_tokens=0,
        requested_model_slug="a",
        resolved_model_slug="a",
    )
    result = study(store)
    other, low, group = result["groups"]
    assert result["recent"]["reported"] == "a"
    assert group["cached_fraction"] == pytest.approx(10 / 110)
    assert (group["cached_n"], group["invalid_cache_pairs"]) == (2, 1)
    assert group["output_median"] == 2 and group["reasoning_median"] is None
    assert (group["tools"], group["known_tools"], group["failed_tools"]) == (3, 2, 1)
    assert (group["tests_passed"], group["tests_failed"], group["tests_failed_n"]) == (
        4,
        2,
        2,
    )
    assert (
        low["tests_passed"]
        is low["tests_failed"]
        is low["cached_fraction"]
        is low["failed_tools"]
        is None
    )
    assert (
        other["cached_fraction"]
        == other["failed_tools"]
        == other["tools"]
        == other["rerouted"]
        == 0
    )
    assert "private" not in dump(result)


def test_score_groups_first_scored_seed_and_equivalent_variants(store):
    base = {
        "client": "codex",
        "target": "chosen",
        "dimension": "logic",
        "difficulty": 2,
        "split": "validation",
        "version": 1,
        "seed": 0,
        "score": 0,
        "status": "invalid_output",
        "item_id": "private-0",
    }
    changes = [
        {"score": None},
        {},
        {
            "score": 1,
            "item_id": "private-variant",
            "variant": 1,
            "group": "v1/logic/validation/2/0",
        },
        {"score": 1, "seed": 1, "item_id": "private-1"},
        {"score": 1, "seed": 2, "item_id": "private-2", "repeat": True},
        {"split": "acceptance"},
        {"version": 2},
        {"target": "other"},
        {"dimension": "math"},
        {"difficulty": 3},
        {"client": "local"},
        {"source": "replay"},
        {"split": "train", "score": None},
        {"seed": None, "item_id": "legacy"},
        {"seed": None, "item_id": "legacy"},
    ]
    with store.db(True) as db:
        db.executemany(
            "INSERT INTO diagnostics(created,result) VALUES ('2026',?)",
            [(dump(base | change),) for change in changes],
        )
    report = study(store)
    assert report["recent"] is None and report["groups"] == []
    assert len(report["scores"]) == 7
    main_group = next(g for g in report["scores"] if g["n"] == 3)
    assert main_group["mean"] == pytest.approx(1 / 3)
    assert main_group["repeats"] == 3 and main_group["unscored"] == 1
    assert sum(g["n"] for g in report["scores"]) == 8
    assert next(g for g in report["scores"] if g["split"] == "train")["mean"] is None
    assert "private" not in dump(report)


def test_explicit_counts_do_not_infer_commands_or_success_from_wrappers(store):
    turn(
        store,
        1,
        command_count=2,
        failed_commands=1,
        file_changes=1,
        tests_after_change_passed=3,
        tests_after_change_failed=0,
        usage_records=5,
        reroute_count=2,
        mixed_configuration=True,
        assisted=True,
        tools=[{"name": "wrapper"}],
    )
    turn(store, 2, command_count=1, failed_commands=0, usage_records=2, assisted=False)
    turn(store, 3)
    (group,) = study(store)["groups"]
    assert (group["rerouted"], group["reroute_count"], group["usage_records"]) == (
        1,
        2,
        7,
    )
    assert (group["tools"], group["command_count"], group["failed_commands"]) == (
        1,
        3,
        1,
    )
    assert (
        group["file_changes"],
        group["tests_after_change_passed"],
        group["tests_after_change_failed"],
    ) == (1, 3, 0)
    assert (group["mixed_configuration"], group["mixed_configuration_n"]) == (1, 1)
    assert (group["assisted"], group["assisted_n"]) == (1, 2)


def test_cli_snapshot_and_missing_path(store, tmp_path):
    missing = tmp_path / "missing.sqlite3"
    with pytest.raises(SystemExit):
        main(["--db", str(missing)])
    assert not missing.exists()
    expected = {"partial": 0, "recent": None, "groups": [], "scores": [], "trials": []}
    assert study(store) == expected
    turn(store, 1, configured_model="测试")
    run = subprocess.run(
        [sys.executable, "-m", "amo.codex_study", "--db", str(store.path)],
        capture_output=True,
        check=True,
    )
    assert json.loads(run.stdout) == study(store)
    assert b"private" not in run.stdout


def test_dashboard_shape_and_cli_save_share_the_same_seed(store):
    from amo.capability import append_score
    from amo.diagnostics import generate, save_result

    item = generate("math", 17, 1, 0, "validation")
    with store.db(True) as db:
        db.execute("INSERT INTO settings VALUES ('active_enabled','true')")
        append_score(
            store,
            db,
            {
                "client": "codex",
                "target": "manual",
                "dimension": "math",
                "split": "validation",
                "difficulty": 1,
                "seed": 17,
                "variant": 0,
                "item_id": item["id"],
                "version": item["version"],
                "score": 0.0,
                "status": "graded",
            },
        )
    variant = generate("math", 17, 1, 1, "validation")
    save_result(
        store,
        "codex",
        "manual",
        variant,
        {"score": 1.0, "status": "graded", "details": {}},
    )
    (score,) = study(store)["scores"]
    assert (score["n"], score["mean"], score["repeats"]) == (1, 0, 1)
