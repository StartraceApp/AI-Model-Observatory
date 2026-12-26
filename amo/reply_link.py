"""Supply a turn-specific metrics footer to ordinary Codex replies."""

import hmac
import json
import os
import re
import shlex
import sqlite3
import sys
import time
from contextlib import ExitStack
from uuid import UUID

from .monitor_policy import (
    ReadOnlyIndex,
    main_header,
    pause_reason,
    session_file,
    session_root,
)
from .reply_display import model_caption, model_summary
from .schema import safe_name
from .storage import home

CAPTION_PATH = "/api/reply-caption"
_VALID_SECONDS = 4 * 3600


def reply_id(index, session_id, turn_id):
    conversation = index.key("codex", "live", index.key(str(UUID(session_id))))
    return index.key(conversation, str(UUID(turn_id)))


def reply_url(index, session_id, turn_id):
    return record_url(reply_id(index, session_id, turn_id))


def record_url(record_id):
    port = int(os.environ.get("AMO_PORT", "18765"))
    return f"http://127.0.0.1:{port}/#reply/{record_id}"


def caption_grant(index, thread, turn):
    """A short-lived capability for this one caption, never a dashboard session."""
    minute = int(time.time()) // 60
    signature = index.key("reply-caption-v1", thread, turn, minute)
    return f"AMO-Reply {thread}.{turn}.{minute}.{signature}"


def caption_target(store, auth):
    match = re.fullmatch(
        r"AMO-Reply ([a-f0-9-]{36})\.([a-f0-9-]{36})\.(\d{1,12})\.([a-f0-9]{32})",
        auth,
        re.ASCII,
    )
    if not match:
        return None
    thread, turn, issued, signature = match.groups()
    if not 0 <= time.time() - int(issued) * 60 <= _VALID_SECONDS:
        return None
    expected = store.key("reply-caption-v1", thread, turn, int(issued))
    return (thread, turn) if hmac.compare_digest(signature, expected) else None


def _draft_instructions(args, grant):
    program = json.dumps(args[0])
    options = json.dumps([*args[1:], "--draft-stdin"])
    port = int(os.environ.get("AMO_PORT", "18765"))
    endpoint = json.dumps(f"http://127.0.0.1:{port}{CAPTION_PATH}")
    return (
        "\n本机已启用回复特征推断。普通最终答复有待发送正文时，请使用下面的本机查询，"
        "仅传本轮即将公开发送的完整正文（不含指标行）。不要读取或传入用户输入、"
        "思考过程、工具输出或聊天记录。没有可传正文时使用上面的常规命令。"
        "两种方式只运行一种。勿把正文拼进 shell 命令或写入临时文件。"
        "\n用 Node REPL 查询本机 AMO，只返回本轮指标行。本机服务不可用时模板会尝试原命令。"
        "以下模板记为 snippet，在 functions.exec 中构造 "
        "code = snippet.replace('__AMO_DRAFT_JSON__', () => JSON.stringify(draft))，"
        "把 code 作为 Node REPL 的代码参数。\n"
        "{ const draft = __AMO_DRAFT_JSON__; "
        "let line; try { "
        f"const res = await fetch({endpoint}, {{method:'POST',redirect:'error',"
        f"headers:{{Authorization:{json.dumps(grant)},'Content-Type':'text/plain;charset=utf-8'}},"
        "body:Buffer.from(draft,'utf8'),signal:AbortSignal.timeout(5000)}); "
        "if(!res.ok) throw Error('AMO 服务不可用'); line=await res.text(); "
        "} catch { "
        "const {spawnSync} = await import('node:child_process'); "
        f"const r = spawnSync({program}, {options}, "
        "{input:Buffer.from(draft,'utf8'),encoding:'utf8',shell:false,windowsHide:true}); "
        "if(r.error || r.status!==0) throw Error('AMO 读取失败'); "
        "line=r.stdout; } nodeRepl.write(line.trimEnd()); }"
    )


def _console_instructions(command):
    """Use one literal command for the two mutually exclusive Windows paths."""
    cmd = json.dumps(command, ensure_ascii=False)
    return (
        "Windows 用 functions.exec。draft 只含你将展示的完整答复正文，不含指标行。"
        "不要读取或传入用户输入、思考过程、工具输出或聊天记录。"
        "正文只能经不回显的标准输入发送给本机 AMO，禁止写入命令行、文件或日志。"
        "需权限时按规定申请，未获批准不得继续。无正文时仅运行 cmd，否则定义 draft 后执行以下代码。"
        "只输出指标行，不打印原始结果。\n"
        f"const cmd={cmd};"
        "let r=await tools.exec_command({cmd:cmd+' --draft-stdin --console-json',tty:true,"
        "sandbox_permissions:'require_escalated',justification:'允许星鉴仅用本条公开答复和本机指标计算指纹吗？不读取会话文件，不保存正文。',yield_time_ms:1500});"
        "const s=r.session_id,io=(chars='')=>tools.write_stdin({session_id:s,chars,yield_time_ms:10000});"
        "if(!s||!(r.output+(r.output.includes('AMO_READY')?'':(await io()).output)).includes('AMO_READY'))throw Error('AMO 未就绪');"
        # Raw console input can drop even BMP characters such as U+00B7.
        # Encode each UTF-16 unit as ASCII and check the frame before scoring.
        r"const raw=JSON.stringify(draft).replace(/[^\x20-\x7e]/g,c=>'\\u'+c.charCodeAt(0).toString(16).padStart(4,'0'));"
        "let a=1,b=0;for(let i=0;i<raw.length;i++){a=(a+raw.charCodeAt(i))%65521;b=(b+a)%65521}"
        "const frame='A1:'+String(b*65536+a)+':'+raw;"
        "r=await tools.write_stdin({session_id:s,chars:frame+'\\r',yield_time_ms:15000});"
        "let v=r.output;while(r.session_id){r=await io();v+=r.output}"
        r"v=v.replace(/\x1b\[[0-9;?]*[a-zA-Z]|[\r\n]/g,'').trim();"
        r"if(r.exit_code!==0||v&&!/^\[[^()\r\n]+\]\(http:\/\/127\.0\.0\.1:\d+\/#reply\/[a-f0-9]{32}\)$/.test(v))throw Error('AMO 查询失败');text(v);"
    )


def reply_context(event):
    if event.get("hook_event_name") != "UserPromptSubmit" or event.get("agent_id"):
        return {}
    transcript = event.get("transcript_path")
    if not transcript:
        return {}
    with ExitStack() as stack:
        root = home()
        index = ReadOnlyIndex(stack, root)
        if (
            not index.db
            or not index.settings["monitor_enabled"]
            or pause_reason(index.settings)
        ):
            return {}
        path = session_file(transcript, session_root())
        if not path:
            return {}
        with path.open("rb") as stream:
            header = main_header(stream, index)
        if not header or header["payload"]["id"] != event["session_id"]:
            return {}
        url = reply_url(index, event["session_id"], event["turn_id"])
        can_infer = False
        if index.settings["inference_enabled"]:
            can_infer = (root / "models" / "codex" / "active.json").is_file() or (
                root / "references" / "reply-controls-v1.json"
            ).is_file()
            if not can_infer:
                from .reply_similarity import has_history

                can_infer = has_history(index)
    model = event.get("model") or ""
    label = "模型未知"
    valid_model = (
        isinstance(model, str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", model)
        and safe_name(model)
    )
    if valid_model:
        label = model_caption(
            model_summary(
                {"configured_model": model},
                rollouts_enabled=index.settings["rollouts_enabled"],
            )
        )
    thread, turn = str(UUID(event["session_id"])), str(UUID(event["turn_id"]))
    if os.name == "nt" and index.settings["recovery_enabled"] is True:
        from .reply_compare import stale_monitor

        if stale_monitor(root):
            from .recovery import recover_on_activity

            recover_on_activity(root)
    args = [
        sys.executable,
        "-I",
        "-X",
        "utf8",
        "-m",
        "amo.reply_snapshot",
        turn,
        "--thread",
        thread,
        "--preview",
    ]
    if valid_model:
        args.extend(["--configured", model])
    draft_context = ""
    if os.name == "nt":
        command = "& '" + args[0].replace("'", "''") + "' " + " ".join(args[1:])
        if can_infer:
            draft_context = _console_instructions(command)
    else:
        command = shlex.join(args)
        if can_infer:
            draft_context = _draft_instructions(
                args, caption_grant(index, thread, turn)
            )
    instructions = (
        draft_context
        if os.name == "nt" and can_infer
        else f"本轮命令：{command}{draft_context}"
    )
    return {
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": (
                "普通聊天在最终答复前只读查询一次，末尾仅附一行指标。"
                "返回 Markdown 链接时原样输出，纯文本则整行链接到备用地址，保留百分比和灰测标记。"
                "成功但无输出时省略指标行，执行失败时原样输出备用行。"
                "精确格式、纯代码、结构化输出或供复制转发时省略查询和指标。\n"
                f"{instructions}"
                f"\n备用行：[{label}]({url})"
            ),
        }
    }


def _missing_fingerprint(message, url, thread, turn):
    """A link-only reply may get a separate local result in its Stop notice."""
    from .engine import _split_monitor_footer
    from .reply_snapshot import draft_snapshot

    body, caption = _split_monitor_footer(message, url.rsplit("/", 1)[-1])
    if (
        not body.strip()
        or not caption
        or not re.fullmatch(
            r"模型未知|[A-Za-z0-9][A-Za-z0-9_.-]{0,95}（配置）(?:【灰测】)?", caption
        )
    ):
        return None
    # The body comes only from this Stop event. No transcript, request,
    # receipt or user-selected model is supplied to the fingerprint scorer.
    item = draft_snapshot(thread, turn, draft=body)
    if (
        not item
        or item.get("detail_url") != url
        or item.get("reminders_enabled") is False
    ):
        return None
    summary = item.get("behavior_summary") or {}
    if summary.get("source") == "inferred" and summary.get("models"):
        return model_caption(summary), item.get("catalog_scope")
    return None


def stop_output(event):
    """A reviewed Stop hook may surface a confirmed ID after the message."""
    if event.get("hook_event_name") != "Stop" or event.get("stop_hook_active"):
        return {}
    if event.get("agent_type") == "subagent" or event.get("agent_id"):
        return {}
    tail = event.get("last_assistant_message")
    if not isinstance(tail, str):
        return {}
    from .engine import monitor_footer_candidate

    tail = monitor_footer_candidate(tail.rstrip())
    if "/#reply/" not in tail[-150:]:
        return {}
    from .reply_display import gray_names
    from .reply_snapshot import snapshot

    thread, turn = event["session_id"], event["turn_id"]
    for attempt in range(2):
        result = snapshot(thread, turn, event.get("transcript_path"), stop_receipt=True)
        if not result or not tail.endswith("](" + result["detail_url"] + ")"):
            return {}
        if result.get("routing_conflict"):
            return {"systemMessage": "AMO · 终稿回执冲突，请查看详情"}
        model = result.get("reported_model") or result.get("response_model")
        if model:
            break
        if not attempt:
            time.sleep(0.15)
    fingerprint = None
    try:
        fingerprint = _missing_fingerprint(tail, result["detail_url"], thread, turn)
    except (
        OSError,
        sqlite3.Error,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        ArithmeticError,
    ):
        # An optional fingerprint must never suppress the final receipt.
        pass
    from .catalog_scope import caption

    scope = caption(result)
    if fingerprint:
        scores, preview = fingerprint
        # A final receipt supersedes provisional step and target notices.
        if not model or (preview or {}).get("reason") in ("atypical", "ambiguous"):
            scope = scope or caption({"catalog_scope": preview})
        fingerprint = ("库内最像 " if scope else "指纹 ") + scores
    if not model:
        if not fingerprint:
            return {}
        return {"systemMessage": "AMO · " + (scope + " · " if scope else "") + fingerprint}
    requested = result.get("requested_models") or []
    target = (
        requested[0]
        if len(requested) == 1
        else (None if requested else result.get("configured_model"))
    )
    source = "终稿型号头" if result.get("reported_model") else "终稿响应体"
    label = source + " " + model + ("【灰测】" if gray_names([model]) else "")
    if target and target.casefold() != model.casefold():
        label += " · 与请求不符" if requested else " · 与配置不符"
    if scope:
        label += " · " + scope
    if fingerprint:
        label += " · " + fingerprint
    return {"systemMessage": "AMO · " + label}


def main():
    try:
        event = json.load(sys.stdin)
        output = (
            stop_output(event)
            if sys.argv[1:] == ["--receipt"]
            else reply_context(event)
        )
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError):
        output = {}
    print(json.dumps(output))


if __name__ == "__main__":
    main()
