"""Only explicitly supported observations may enter persistent storage."""

import re
from typing import Annotated, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
)


class Strict(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        allow_inf_nan=False,
        str_max_length=512,
        hide_input_in_errors=True,
    )


Duration = Annotated[float, Field(ge=0, le=604800000)]
Count = Annotated[int, Field(ge=0, le=10**15)]
Identifier = Annotated[str, Field(min_length=1, max_length=512)]
SECRET = re.compile(
    r"(?i)(?:\b(?:sk-|ghp_|github_pat_|AKIA|eyJ)[\w.-]{10,}|"
    r"\b(?:authorization|bearer|password|cookie|api[_ -]?key|access[_ -]?token|secret)\s*[:= ]\s*[^\r\n]+|"
    r"[\w.+-]+@[\w.-]+\.[a-z]{2,}|https?://\S+|"
    r"-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*?(?:-----END [^-]*PRIVATE KEY-----|$)|"
    r"(?<!\d)1[3-9]\d{9}(?!\d))"
)


def scrub(value: str) -> str:
    return SECRET.sub("[已过滤]", value)


def reply_body(value: str) -> str:
    """Use the same line endings and boundaries for preview and collected text."""
    return scrub(value.replace("\r\n", "\n").replace("\r", "\n").strip())


def safe_name(value):
    if value is None:
        return None
    if (
        len(value) > 128
        or SECRET.search(value)
        or not re.fullmatch(r"[\w .:/+()@#$%·\-]{1,128}", value)
    ):
        return None
    return value.strip() or None


class Metadata(Strict):
    rollout_audited: bool | None = None
    rollout_tool_context: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    rollout_tool_context_mixed: bool | None = None
    compaction_config_tag: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    compaction_config_mixed: bool | None = None
    rollout_signals: list[dict] | None = Field(default=None, max_length=16)

    @field_validator("rollout_signals")
    @classmethod
    def registered_signals(cls, value):
        from .rollout_fields import valid_rollout_signal

        if value and not all(valid_rollout_signal(s) for s in value):
            raise ValueError("unregistered rollout signal")
        return value

    service_tier: str | None = None
    assisted: bool | None = None
    command_count: Count | None = None
    failed_commands: Count | None = None
    file_changes: Count | None = None
    tests_after_change_passed: Count | None = None
    tests_after_change_failed: Count | None = None
    usage_records: Count | None = None
    reroute_count: Count | None = None
    mixed_configuration: bool | None = None
    branched_history: bool | None = None
    web_capture: Literal["dom", "history_json", "sse", "sse_fallback"] | None = None
    sse_reported: bool | None = None
    tool_environment: str | None = None
    task_difficulty: int | None = Field(default=None, ge=1, le=5)
    historical_dom: bool | None = None
    selected_model: str | None = None
    model_slug: str | None = None
    dom_model_slug: str | None = None
    default_model_slug: str | None = None
    requested_model_slug: str | None = None
    resolved_model_slug: str | None = None
    configured_model: str | None = None
    reasoning_effort: str | None = None
    client_version: str | None = None
    error_code: str | None = None
    model_version: str | None = None
    context_length: Count | None = None
    context_window: Count | None = None
    parser_version: Count | None = None
    compact_count: Count | None = None
    input_tokens: Count | None = None
    cached_input_tokens: Count | None = None
    output_tokens: Count | None = None
    reasoning_output_tokens: Count | None = None
    total_tokens: Count | None = None
    quota_used_pct: float | None = Field(default=None, ge=0, le=100)
    secondary_used_pct: float | None = Field(default=None, ge=0, le=100)
    quota_reset_at: Count | None = None
    tests_passed: Count | None = None
    tests_failed: Count | None = None
    task_outcome: Literal["passed", "failed", "unknown"] | None = None

    @field_validator("*", mode="after")
    @classmethod
    def filter_strings(cls, v, info: ValidationInfo):
        if info.field_name in {"rollout_tool_context", "compaction_config_tag"}:
            return v  # Already restricted to a 32-character hex digest.
        return safe_name(v) if isinstance(v, str) else v


class Timing(Strict):
    headers_ms: Duration | None = None
    page_hidden: bool | None = None
    long_task_ms: Duration | None = None
    ttft_ms: Duration | None = None
    total_ms: Duration | None = None
    reasoning_ms: Duration | None = None
    network_ms: Duration | None = None
    intervals_ms: list[Duration] = Field(default_factory=list, max_length=8192)
    started_at: AwareDatetime | None = None


class Tool(Strict):
    name: str
    status: str = "unknown"
    duration_ms: Duration | None = None

    @field_validator("name", "status")
    @classmethod
    def filter_strings(cls, v):
        return safe_name(v) or "unknown"


class Event(Strict):
    event_id: Identifier
    client: Literal["chatgpt", "codex", "local"]
    source: Literal["live", "replay", "import", "controlled"]
    conversation_id: Identifier
    message_id: Identifier
    phase: Literal["partial", "final", "cancelled", "error"]
    observed_at: AwareDatetime
    sequence: int = Field(ge=0, le=2**63 - 1)
    metadata: Metadata = Field(default_factory=Metadata)
    timing: Timing = Field(default_factory=Timing)
    tools: list[Tool] = Field(default_factory=list, max_length=2048)
    text: str = Field(default="", max_length=500000)
    prompt: str = Field(default="", max_length=150000)
    family_id: Identifier | None = None
