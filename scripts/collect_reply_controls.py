"""Collect a balanced panel using the signed-in Codex CLI and neutral, shared prompts."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from amo.ml.features import STRUCTURE, extract

QUESTIONS = {
    "drying": "雨天在室内晾衣服怎么才能干得快些？解释原因，并给出一个具体做法。",
    "queue": "社区图书馆只有一台自助借书机，周末总排队。怎样用一天的观察找出问题？",
    "handover": "同事接手一项工作时经常漏掉细节。给小团队写一段可以照着做的交接建议。",
    "progress": "给同事写一条简短的工作进展。材料是：试用了四种提醒方式，每种各试了六次，最常被看到的是日历提醒；明天再试一天。",
    "sync": "用中英混排给同事解释 Offline Mode、Local Copy 和 Sync Pending 三个界面标签，保留这些英文词，并写出一条英文提示语。",
    "delivery": "用中英混排写一条版本交付消息。保留英文状态标签 Ready for Review、In Progress、Waiting for Feedback，并用一句英文告诉同事下一步。",
    "cache-code": "解释这段 Python 代码为什么两个列表会一起变，用简短示例写出修正方法：a = [[0]] * 3。",
    "arithmetic": "一本书共一百八十页，已经读了三分之一，再读十五页还剩几页？写出计算过程。",
    "summary": "请总结这条公告，写给明天要出门的居民：周三上午九点到十一点东门维修，行人走西门，车辆走北门，雨天顺延一天。",
    "visits": "给第一次去科技馆的家庭做一个半天的参观计划，孩子八岁，午饭前要到出口。",
    "translation": "翻译成英文，并用中文解释语气：这份草稿周四前给我就行，如果时间紧请直说。保留英文译文。",
    "storage-en": "In English, explain to a new teammate how to keep paper documents easy to find in a shared office.",
}
HOLDOUT = {
    "blinds": "朝西房间到了傍晚太晒。想先试一个花费很低的办法，你会怎么做，又怎么知道有没有用？"
}
INSTRUCTION = (
    "这些是独立的写作样本。按每道题的场景自然作答，每题大约八十至一百六十个汉字或相近篇幅。"
    "直接给答案，不寒暄，不署名，不使用工具。输出一个 JSON 对象，键为原题编号，值为答案字符串。"
    "字符串内保留你通常会使用的换行和排版。\n"
)


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def collect(
    cli,
    model,
    questions,
    cwd,
    *,
    full_features=False,
    instruction=INSTRUCTION,
    extra_features=None,
):
    command = [
        cli,
        "exec",
        "--ignore-user-config",
        "--disable",
        "hooks",
        "--disable",
        "plugins",
        "--disable",
        "apps",
        "--disable",
        "shell_tool",
        "--disable",
        "unified_exec",
        "-c",
        'web_search="disabled"',
        "--ephemeral",
        "--skip-git-repo-check",
        "--sandbox",
        "read-only",
        "-C",
        cwd,
        "-c",
        "project_doc_max_bytes=0",
        "-c",
        'model_reasoning_effort="medium"',
        "-m",
        model,
        "--json",
        "-",
    ]
    prompt = instruction + json.dumps(questions, ensure_ascii=False)
    result = subprocess.run(
        command,
        check=False,
        input=prompt,
        capture_output=True,
        encoding="utf-8",
        timeout=300,
        env={k: v for k, v in os.environ.items() if k != "CODEX_THREAD_ID"},
    )
    if result.returncode:
        failure_text = (result.stdout + result.stderr).lower()
        category = (
            "quota"
            if any(
                s in failure_text
                for s in ("usage limit", "insufficient_quota", "usage_limit_reached")
            )
            else "rate_limit"
            if any(s in failure_text for s in ("rate limit", "429"))
            else "cli_error"
        )
        raise RuntimeError(f"{model}: {category} ({result.returncode})")
    events = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    answers = []
    for event in events:
        kind, item = event["type"], event.get("item", {})
        if kind in {"error", "turn.failed"} or "rerout" in kind:
            raise ValueError(f"{model}: failed or rerouted request")
        if item and item.get("type") not in {"reasoning", "agent_message"}:
            raise ValueError(f"{model}: non-text item")
        if kind == "item.completed" and item.get("type") == "agent_message":
            answers.append(item["text"])
    if not events or events[-1]["type"] != "turn.completed" or len(answers) != 1:
        raise ValueError(f"{model}: incomplete text response")
    answer = answers[0].strip()
    if answer.startswith("```") and answer.endswith("```"):
        answer = answer.split("\n", 1)[1][:-3].strip()
    values = json.loads(answer)
    if not isinstance(values, dict) or (
        not full_features and values.keys() != questions.keys()
    ):
        raise ValueError(f"{model}: question identifiers did not match")
    rows = []
    for key, question in questions.items():
        text = values.get(key)
        if full_features and (not isinstance(text, str) or not text.strip()):
            continue
        if not isinstance(text, str):
            raise TypeError(f"{model}/{key}: missing response text")
        features = extract(text, question)
        if not full_features and features["usable_tokens"] < 32:
            raise ValueError(f"{model}/{key}: response too short")
        keep = {
            k: features[k] for k in ("version", "language", "task", "usable_tokens")
        }
        if full_features:
            keep.update(
                {
                    k: features[k]
                    for k in (
                        "estimated_tokens",
                        "input_chars",
                        "length_chars",
                        "behavior",
                    )
                }
            )
        else:
            keep["behavior"] = {k: features["behavior"][k] for k in STRUCTURE}
        if extra_features is not None:
            keep.update(extra_features(text))
        rows.append(
            {
                "configured_model": model,
                "prompt_id": key,
                "features": keep,
                "response_sha256": digest(text),
                **({"draft_task": extract(text)["task"]} if full_features else {}),
            }
        )
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "output",
        type=Path,
        help="new directory for the panel and separate held-out results",
    )
    parser.add_argument("models", nargs="+")
    args = parser.parse_args()
    if len(set(args.models)) < 2 or len(set(args.models)) != len(args.models):
        parser.error("provide at least two distinct models")
    cli = shutil.which("codex")
    if not cli:
        parser.error("Codex CLI is required")
    folder = args.output
    folder.mkdir(parents=True, exist_ok=True)
    training, heldout = [], []
    with (
        tempfile.TemporaryDirectory(prefix="amo-controls-") as cwd,
        ThreadPoolExecutor(max_workers=4) as pool,
    ):
        jobs = [
            (model, group, pool.submit(collect, cli, model, questions, cwd))
            for group, questions in (("training", QUESTIONS), ("heldout", HOLDOUT))
            for model in args.models
        ]
        for model, group, job in jobs:
            rows = job.result()
            (training if group == "training" else heldout).extend(rows)
            print(f"{model}: {len(rows)} {group}", flush=True)
    version = "cli-" + digest(json.dumps(training, sort_keys=True))[:12]
    panel = {
        "format": "amo-reply-controls-v1",
        "source_kind": "codex_controlled",
        "source_label": "Codex CLI 同题实测",
        "version": version,
        "samples": training,
        "created_at": datetime.now(UTC).isoformat(),
        "questions": QUESTIONS,
        "cli_version": subprocess.check_output(
            [cli, "--version"], encoding="utf-8"
        ).strip(),
        "reasoning_effort": "medium",
        "sampling": "one batch per requested model; text-only completed turns",
    }
    for name, value in (
        ("reply-controls-v1.json", panel),
        ("holdout.json", {"questions": HOLDOUT, "samples": heldout}),
    ):
        with (folder / name).open("x", encoding="utf-8") as file:
            json.dump(value, file, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
