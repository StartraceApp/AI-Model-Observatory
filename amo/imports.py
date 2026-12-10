"""User-selected offline JSON/JSONL imports. Ignore account and non-message data."""

import io
import json
import re
import zipfile
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .engine import ingest
from .schema import Event


def conversations(data):
    for conversation in data:
        if not isinstance(conversation, dict) or "mapping" not in conversation:
            raise ValueError("需要导出中的 conversations.json")
        mapping = conversation["mapping"]
        parents = Counter(n.get("parent") for n in mapping.values() if n.get("parent"))
        branched = any(n > 1 for n in parents.values())
        for key, node in mapping.items():
            message = node.get("message") or {}
            if (
                message.get("author", {}).get("role") != "assistant"
                or message.get("recipient", "all") != "all"
            ):
                continue
            if message.get("channel") not in (None, "final") or message.get(
                "status"
            ) not in (None, "finished_successfully"):
                continue
            meta = message.get("metadata") or {}
            content = message.get("content") or {}
            if meta.get("is_visually_hidden_from_conversation") or content.get(
                "content_type"
            ) not in ("text", "multimodal_text"):
                continue
            timestamp = message.get("create_time")
            if (
                not isinstance(timestamp, (float, int))
                or not 0 < timestamp < 253402300799
            ):
                continue
            parent = mapping.get(node.get("parent"), {}).get("message") or {}
            prompt = ""
            if parent.get("author", {}).get("role") == "user":
                prompt = " ".join(
                    p
                    for p in parent.get("content", {}).get("parts", [])
                    if isinstance(p, str)
                )
            text = "\n".join(p for p in content.get("parts", []) if isinstance(p, str))
            cid = conversation.get("conversation_id") or conversation.get("id")
            if not cid or not text.strip():
                continue
            yield Event(
                event_id=f"{cid}/{key}",
                client="chatgpt",
                source="import",
                conversation_id=cid,
                message_id=message.get("id") or key,
                phase="final",
                sequence=0,
                observed_at=datetime.fromtimestamp(timestamp, UTC),
                text=text[:500000],
                prompt=prompt[:150000],
                metadata={
                    k: meta[k]
                    for k in (
                        "model_slug",
                        "default_model_slug",
                        "requested_model_slug",
                        "resolved_model_slug",
                        "reasoning_effort",
                        "model_version",
                    )
                    if isinstance(meta.get(k), str)
                }
                | {"branched_history": branched},
            )


def array_items(file):
    """Decode one conversation at a time. Limit memory on large multi-part exports."""
    decoder = json.JSONDecoder()
    buf = ""
    eof = False

    def fill(size=65536):
        nonlocal buf, eof
        block = file.read(size)
        eof = not block
        buf += block

    def peek():
        nonlocal buf
        buf = buf.lstrip()
        while not buf and not eof:
            fill()
            buf = buf.lstrip()
        return buf[:1]

    if peek() != "[":
        raise ValueError("需要 JSON 对话数组")
    buf = buf[1:]
    if peek() != "]":
        while True:
            if peek() != "{":
                raise ValueError("对话对象格式错误")
            while True:
                try:
                    obj, end = decoder.raw_decode(buf)
                    break
                except json.JSONDecodeError:
                    if eof or len(buf) >= 64 * 1024 * 1024:
                        raise ValueError("对话格式损坏或单条超过读取上限") from None
                    fill(max(65536, len(buf)))
            yield obj
            buf = buf[end:]
            if peek() == "]":
                break
            if peek() != ",":
                raise ValueError("对话分隔符错误")
            buf = buf[1:]
    buf = buf[1:]
    if peek():
        raise ValueError("对话数组后存在额外内容")


def archive_events(path):
    # Never unpack attachments, account files or other archive members.
    with zipfile.ZipFile(path) as z:
        members = [
            m
            for m in z.infolist()
            if re.fullmatch(
                r"conversations(?:[-_]\d+)?\.json", Path(m.filename).name, re.IGNORECASE
            )
        ]
        if not members:
            raise ValueError("压缩包中没有受支持的对话 JSON")
        for member in members:
            with (
                z.open(member) as raw,
                io.TextIOWrapper(raw, encoding="utf-8-sig") as stream,
            ):
                yield from conversations(array_items(stream))


def events(path):
    path = Path(path)
    if path.suffix.lower() == ".zip":
        yield from archive_events(path)
        return
    with path.open(encoding="utf-8-sig") as f:
        if path.suffix.lower() == ".jsonl":
            rows = (
                Event.model_validate(json.loads(line) | {"source": "import"})
                for line in f
                if line.strip()
            )
        else:
            rows = conversations(array_items(f))
        yield from rows


def load(store, path):
    return sum(ingest(store, row)["accepted"] for row in events(path))


def wizard(store):
    path = Path(
        input("请粘贴本机官方导出 ZIP 或对话 JSON 路径，文件无需上传。\n")
        .strip()
        .strip('"')
    )
    if path.suffix.lower() not in {".json", ".zip"}:
        raise SystemExit("仅支持对话 JSON 或 ZIP")
    with store.db() as db:
        settings = store.settings(db)
    if settings["save_raw"] or settings["store_vectors"]:
        raise SystemExit("请先关闭原文和向量保存。")
    days = settings["retention_days"]
    cutoff = datetime.now(UTC) - timedelta(days=days) if days else None
    count = expired = labelled = 0
    try:
        for row in events(path):
            count += 1
            if cutoff and row.observed_at < cutoff:
                expired += 1
            elif row.metadata.resolved_model_slug or row.metadata.model_slug:
                labelled += 1
        print(
            f"可解析 {count} 条，超出保留期跳过 {expired} 条。其余记录中 {labelled} 条带报告标签。"
        )
        if count == expired:
            return
        print("将分析可见回复与相邻用户提问，保存派生特征和元数据。重复消息会跳过。")
        if input("输入 IMPORT 开始，其他输入退出。").strip() != "IMPORT":
            return
        accepted = sum(
            ingest(store, row, private_only=True)["accepted"]
            for row in events(path)
            if not cutoff or row.observed_at >= cutoff
        )
        print(f"已写入 {accepted} 条。可在指纹分析页查看，入库后仍需审核。")
    except (
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        zipfile.BadZipFile,
        RuntimeError,
    ) as error:
        raise SystemExit(
            f"导入中止（{type(error).__name__}）。请核对文件和设置。已入库记录保留，可去重续导。"
        ) from None
