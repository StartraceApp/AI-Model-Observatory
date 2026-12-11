"""Identify comparable visible tool policies without persisting their contents."""

import json


def tool_policy_tag(store, provider, context):
    workspace = context.get("cwd")
    approval = context.get("approval_policy")
    permission = context.get("permission_profile")
    sandbox = context.get("sandbox_policy")
    disabled = context.get("disabled_plugin_ids")
    mode = context.get("collaboration_mode")
    if (
        not all(isinstance(v, str) and v for v in (workspace, provider, approval))
        or not all(
            isinstance(v, dict) and isinstance(v.get("type"), str)
            for v in (sandbox, permission)
        )
        or not isinstance(disabled, list)
        or not all(isinstance(v, str) for v in disabled)
        or not isinstance(mode, dict)
        or not isinstance(mode.get("mode"), str)
    ):
        return None
    # Only the digest leaves this function. Include complete visible permission
    # policies since two policies of the same type can grant different access.
    scope = [
        workspace,
        provider,
        approval,
        sandbox,
        permission,
        sorted(set(disabled)),
        mode["mode"],
    ]
    normalized = json.dumps(
        scope, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    if len(normalized) > 32768:
        return None
    return store.key("codex.visible-tool-policy.v1", normalized)
