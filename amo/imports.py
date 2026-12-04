"""User-selected offline JSON/JSONL imports. Ignore account and non-message data."""

import json
from datetime import UTC, datetime
from pathlib import Path

from .engine import ingest
from .schema import Event


def conversations(data):
    for conversation in data:
        if not isinstance(conversation, dict) or "mapping" not in conversation:
            raise ValueError("需要导出中的 conversations.json")
        mapping = conversation["mapping"]
        for key, node in mapping.items():
            message = node.get("message") or {}
            if (
                message.get("author", {}).get("role") != "assistant"
                or message.get("recipient", "all") != "all"
            ):
                continue
            if message.get("channel") not in (None, "final"):
                continue
            meta = message.get("metadata") or {}
            content = message.get("content") or {}
            if meta.get("is_visually_hidden_from_conversation") or content.get(
                "content_type"
            ) not in ("text", "multimodal_text"):
                continue
            timestamp = message.get("create_time")
            if not timestamp:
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
            if not cid or not text:
                continue
            yield Event(
                event_id=str(key),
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
                    )
                    if isinstance(meta.get(k), str)
                },
            )


def load(store, path):
    path = Path(path)
    with path.open(encoding="utf-8-sig") as f:
        if path.suffix.lower() == ".jsonl":
            rows = (
                Event.model_validate(json.loads(line) | {"source": "import"})
                for line in f
                if line.strip()
            )
        else:
            rows = conversations(json.load(f))
        return sum(ingest(store, row)["accepted"] for row in rows)
