import json
from math import log2, sqrt

import pytest

from amo.ml.features import extract
from amo.trajectory_evidence import trajectory_evidence, trajectory_stability


def test_records_and_anonymous_sequences_reveal_only_coarse_counts():
    tools = [
        {"name": "functions.exec_command", "status": "failed"},
        {"name": "command", "status": "ok"},
        {"name": "write_stdin", "status": "returned"},
        {"name": "private-test-file", "status": "started"},
        {"name": "functions.wait", "status": "ok"},
    ]
    row = {
        "metadata": {"tests_after_change_passed": 7, "tests_after_change_failed": 1},
        "tools": tools,
    }
    result = trajectory_evidence(row)
    assert result["status"] == "observed"
    assert result["calls"] == 5
    assert result["counts"] == {"run": 2, "continue": 1, "unknown": 1, "wait": 1}
    assert result["switches"] == 3
    assert result["known_outcomes"] == 3
    assert result["failures"] == result["retries"] == result["recoveries"] == 1
    assert result["tests_after_change"] == {"passed": 7, "failed": 1}
    assert "private" not in json.dumps(result)
    assert (
        trajectory_evidence(
            {
                **row,
                "text": "private",
                "reported_model": "private",
                "metadata": {**row["metadata"], "configured_model": "private"},
                "tools": [
                    dict(t, duration_ms=3000, arguments="private") for t in tools
                ],
            }
        )
        == result
    )
    assert trajectory_evidence(["run", "wait"]) == trajectory_evidence(
        {"tool_sequence": ["run", "wait"], "tools": {"tool_count": 300}}
    )


def test_shell_calls_do_not_establish_recovery_or_verification():
    result = trajectory_evidence(
        [
            {"kind": "read", "status": "failed"},
            {"kind": "read", "status": "returned"},
            {"kind": "edit", "status": "failed"},
            {"kind": "run", "status": "completed", "command": "pytest"},
        ]
    )
    assert (result["failures"], result["retries"]) == (2, 1)
    assert result["recoveries"] is None
    assert result["tests_after_change"] is None
    anonymous = trajectory_evidence(["run", "wait", "other"])
    assert (
        anonymous["failures"] is anonymous["retries"] is anonymous["recoveries"] is None
    )


def test_desktop_aggregates_never_invent_the_missing_outcomes():
    features = extract(
        "",
        tools=[
            {"name": "exec_command", "status": "failed"},
            {"name": "exec_command", "status": "ok"},
            {"name": "apply_patch", "status": "ok"},
        ],
    )
    result = trajectory_evidence(features)
    assert result == trajectory_evidence({"features": features})
    assert result == trajectory_evidence(features["tools"])
    assert result["source"] == "summary"
    assert result["counts"] == {"run": 2, "edit": 1}
    assert result["failures"] == result["retries"] == result["switches"] == 1
    assert result["recoveries"] is result["tests_after_change"] is None
    assert trajectory_evidence({"tool_count": 3, "tool_run": 3})["switches"] is None


@pytest.mark.parametrize(
    ("record", "reason"),
    [
        (None, "no_tools"),
        ([], "no_tools"),
        ({"tools": {}}, "no_tools"),
        ({"tools": [{"name": []}]}, "unclassified_tools"),
        ({"tools": ["functions.exec", "mcp"]}, "unclassified_tools"),
        ({"tools": ["run"], "phase": "partial"}, "unfinished"),
        ({"tools": ["run"], "metadata": {"assisted": True}}, "mixed_context"),
        ({"tool_count": 2, "tool_run": True, "tool_other": 1}, "invalid_summary"),
        ({"tool_count": 2, "tool_run": 3}, "invalid_summary"),
        (["read"] * 2048, "possibly_truncated"),
    ],
)
def test_no_classification_on_ambiguous_evidence(record, reason):
    result = trajectory_evidence(record)
    assert (result["status"], result["reason"]) == ("insufficient", reason)


def test_distance_weights_turns_equally_and_does_not_leak_the_current_turn():
    a = ["run"] * 50
    b = ["read"] * 2
    assert trajectory_stability([a, a, a])["distance"] == 0.0
    assert trajectory_stability([a, a, b])["distance"] == 1.0
    assert trajectory_stability([a, b, ["run", "read"]])["distance"] == 0.0
    result = trajectory_stability([a, b, b])
    assert result["status"] == "observed"
    assert result["distance"] == pytest.approx(
        sqrt(0.25 + 0.25 * log2(2 / 3) + 0.5 * log2(4 / 3))
    )


def test_windows_do_not_cross_missing_turns_or_capture_boundaries():
    row = {"tools": ["run", "read"], "conversation_id": "thread"}
    for rows in (
        [row, row],
        [row, [], row, row],
        [row, row, dict(row, conversation_id="different")],
        [row, row, dict(row, metadata={"rollout_tool_context": "different"})],
        [row, row, dict(row, tools=["read"])],
        [row, row, dict(row, tools={"tool_count": 2, "tool_read": 2})],
    ):
        result = trajectory_stability(rows)
        assert result["status"] == "insufficient"
        assert result["distance"] is None
