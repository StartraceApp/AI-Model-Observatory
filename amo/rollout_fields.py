"""Allowlisted Codex *product* enrollment metadata, independent of attribution.

Input is an already framed protocol notification: (method, params, optional
observation time). Do not infer a method from transcript text or an arbitrary
nested dictionary. Nothing here reads files, calls a service or writes storage.
"""

import re
from datetime import UTC, datetime

SOURCE_FIELD = "thread/started.params.thread.daybreakProgramPropagationEnrolled"
EXPERIMENT = "daybreak_program_propagation"
METADATA_FIELDS = frozenset(
    {
        "rollout_audited",
        "rollout_signals",
        "rollout_tool_context",
        "rollout_tool_context_mixed",
        "compaction_config_tag",
        "compaction_config_mixed",
    }
)
_KEYS = {"kind", "experiment", "value", "source_field"}
# Accept timezone-qualified RFC3339 with RFC3339's UTC Z, or numeric offset.
# Reject ambiguous local dates and strings carrying other user content.
_STAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])\Z"
)


def _stamp(value):
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 35 or not _STAMP.fullmatch(value):
        raise ValueError("invalid observation timestamp")
    if value.endswith("-00:00"):
        raise ValueError("timestamp offset unknown")
    return datetime.fromisoformat(value).astimezone(UTC).isoformat()


def valid_rollout_signal(signal):
    """Validate a JSON signal before aggregating it. Missing time remains unknown."""
    if (
        type(signal) is not dict
        or signal.keys() - (_KEYS | {"observed_at"})
        or not _KEYS <= signal.keys()
    ):
        return False
    if (
        signal["kind"] != "assignment"
        or signal["experiment"] != EXPERIMENT
        or signal["source_field"] != SOURCE_FIELD
        or signal["value"] not in ("enrolled", "not_enrolled")
    ):
        return False
    try:
        _stamp(signal.get("observed_at"))
    except (ValueError, OverflowError):
        return False
    return True


def extract_rollout(outer, payload, stamp=None):
    """Return registered observations from exact protocol fields; never traverse text."""
    if outer != "thread/started" or type(payload) is not dict:
        return []
    thread = payload.get("thread")
    if type(thread) is not dict:
        return []
    enrolled = thread.get("daybreakProgramPropagationEnrolled")
    if type(enrolled) is not bool:
        return []
    try:
        observed = _stamp(stamp)
    except (ValueError, OverflowError):
        return []
    return [
        {
            "kind": "assignment",
            "experiment": EXPERIMENT,
            "value": "enrolled" if enrolled else "not_enrolled",
            "source_field": SOURCE_FIELD,
            "observed_at": observed,
        }
    ]


def notification_signal(obj):
    """Accept a standalone notification, optionally timestamped by a local recorder."""
    if (
        not isinstance(obj, dict)
        or set(obj) - {"jsonrpc", "method", "params", "timestamp"}
        or obj.get("jsonrpc", "2.0") != "2.0"
    ):
        return None
    values = extract_rollout(obj.get("method"), obj.get("params"), obj.get("timestamp"))
    return values[0] if values else None
