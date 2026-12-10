"""Prepare independent Codex Desktop trials offline and grade selected completed rollouts."""

import argparse
import ast
import hashlib
import html
import json
import random
import re
from pathlib import Path

from .capability import append_score
from .codex import Reader
from .diagnostics import generate, grade
from .schema import safe_name
from .storage import Store, dump

PREFIX = "Solve this standalone diagnostic without using tools, files, web, or other agents. Do not provide reasoning or commentary. Return only the requested final answer.\n"
DIMS = ("math", "logic", "instruction", "coding")


def trial(dimension, seed):
    if dimension != "coding":
        item = generate(dimension, seed, 4, 0, "validation")
    else:
        # The oracle enumerates overlapping intervals independently of the repair.
        group = f"desktop-repair-v1/{seed}"
        item = {
            "id": hashlib.sha256(group.encode()).hexdigest(),
            "group": group,
            "version": 101,
            "family": "half_open_overlap",
            "seed": seed,
            "variant": 0,
            "split": "validation",
            "difficulty": 4,
            "dimension": "coding",
            "prompt": """Repair this Python interval predicate. Endpoints are integers. Each pair may be reversed, equal endpoints mean an empty interval, and the normalized interval is half-open. Return true exactly when the two intervals share at least one integer.
def overlaps(a,b,c,d):
    return a <= d and c <= b
Return only the replacement Python expression after return, as plain text. Use only a,b,c,d, min(x,y), max(x,y), comparisons, parentheses, and, or, not. No fences or quotes.""",
        }
    return item | {"prompt": PREFIX + item["prompt"]}


def expression(node, env):
    # Interpret a small expression grammar, never execute submitted code.
    if isinstance(node, ast.Name) and node.id in env:
        return env[node.id]
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in ("min", "max")
        and len(node.args) == 2
        and not node.keywords
    ):
        args = [expression(a, env) for a in node.args]
        return (min if node.func.id == "min" else max)(args)
    if isinstance(node, ast.Compare):
        vals = [expression(x, env) for x in [node.left, *node.comparators]]
        result = True
        for i, op in enumerate(node.ops):
            a, b = vals[i : i + 2]
            checks = {
                ast.Lt: a < b,
                ast.Gt: a > b,
                ast.LtE: a <= b,
                ast.GtE: a >= b,
                ast.Eq: a == b,
                ast.NotEq: a != b,
            }
            if type(op) not in checks:
                raise ValueError
            result = result and checks[type(op)]
        return result
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return not expression(node.operand, env)
    if isinstance(node, ast.BoolOp):
        values = [expression(x, env) for x in node.values]
        if any(type(x) is not bool for x in values):
            raise ValueError
        return (all if isinstance(node.op, ast.And) else any)(values)
    raise ValueError


def score(item, answer):
    if item["dimension"] != "coding":
        return grade(item, answer)
    import itertools

    try:
        if len(answer) > 1024:
            raise ValueError
        node = ast.parse(answer.strip(), mode="eval").body
        if sum(1 for _ in ast.walk(node)) > 128:
            raise ValueError
        rng = random.Random(item["seed"])
        cases = [
            *itertools.product(range(-2, 3), repeat=4),
            *(tuple(rng.randrange(-50, 51) for _ in range(4)) for _ in range(200)),
        ]
        passed = 0
        for a, b, c, d in cases:
            expected = bool(set(range(*sorted((a, b)))) & set(range(*sorted((c, d)))))
            result = expression(node, {"a": a, "b": b, "c": c, "d": d})
            passed += result is expected
        return {
            "score": float(passed == len(cases)),
            "status": "graded",
            "details": {"passed": passed, "total": len(cases)},
        }
    except (SyntaxError, ValueError, RecursionError, TypeError):
        return {"score": 0.0, "status": "invalid_output", "details": {}}


class TrialReader(Reader):
    def consume(self, o, start, end):
        p = o.get("payload") or {}
        if o.get("type") == "session_meta":
            self.delegated = p.get("thread_source") == "agent_created_thread"
        if (
            self.turn
            and getattr(self, "delegated", False)
            and o.get("type") == "response_item"
            and p.get("type") == "function_call_output"
            and p.get("name") == "create_thread"
        ):
            match = re.fullmatch(
                r"<codex_delegation>\s*<source_thread_id>[0-9a-f-]+</source_thread_id>\s*<input>(.*?)</input>\s*</codex_delegation>",
                p.get("output", "").strip(),
                re.DOTALL,
            )
            if match:
                self.turn["prompt"] = html.unescape(match[1])
        return super().consume(o, start, end)

    def emit(self, offset, stamp):
        if self.turn and self.turn["phase"] == "final":
            self.finished.append(self.turn.copy())
        return 0


def collect(store, path, item, save=False):
    # No normal observation, cursor, prompt or response is written by this reader.
    reader = TrialReader(store, path)
    reader.finished = []
    reader.version = None
    reader.thread = store.key("selected-test")
    with reader.path.open("rb") as f:
        while line := f.readline():
            if not line.endswith(b"\n"):
                break
            reader.consume(json.loads(line), f.tell() - len(line), f.tell())
    matching = [
        r
        for r in reader.finished
        if r["prompt"].strip().replace("\r\n", "\n") == item["prompt"]
    ]
    if len(matching) != 1 or len(reader.finished) != 1:
        raise ValueError("Expected one completed standalone turn with the exact prompt")
    r = matching[0]
    m = r["metadata"]
    model = safe_name(m.get("configured_model"))
    effort = safe_name(m.get("reasoning_effort"))
    if not model or not effort:
        raise ValueError("Missing configuration or effort")
    target = safe_name(f"{model} / {effort} / desktop")
    if not target:
        raise ValueError("Invalid configuration")
    answer = r.get("text", "")
    if (
        r["tools"]
        or m.get("assisted")
        or m.get("mixed_configuration")
        or m.get("reroute_count")
        or m.get("error_code")
        or not answer.strip()
    ):
        result = {"status": "incomparable", "score": None, "details": {}}
    else:
        result = score(item, answer)
    entry = {
        k: item[k]
        for k in (
            "dimension",
            "difficulty",
            "split",
            "seed",
            "variant",
            "version",
            "group",
            "family",
        )
    }
    entry.update(
        result,
        client="codex",
        target=target,
        item_id=item["id"],
        source="desktop_trial",
        configured=model,
        effort=effort,
        reported=m.get("resolved_model_slug"),
        client_version=m.get("client_version"),
        tool_count=len(r["tools"]),
        reasoning_tokens=m.get("reasoning_output_tokens"),
        input_tokens=m.get("input_tokens"),
        cached_input_tokens=m.get("cached_input_tokens"),
        output_tokens=m.get("output_tokens"),
        usage_records=m.get("usage_records"),
        elapsed_ms=r["timing"].get("total_ms"),
        ttft_ms=r["timing"].get("ttft_ms"),
    )
    if save:
        # Explicit offline score import is scoped to this selected task. It cannot launch a request.
        key = store.key("desktop-trial", reader.thread, r["message_id"], item["id"])
        with store.db(True) as db:
            settings = store.settings(db)
            if not settings["codex_enabled"] or not settings["capture_enabled"]:
                raise PermissionError("Codex collection is paused")
            prior = db.execute(
                "SELECT result FROM diagnostics WHERE json_extract(result,'$.trial_key')=?",
                (key,),
            ).fetchone()
            if prior:
                entry = json.loads(prior[0])
            else:
                entry["trial_key"] = key
                append_score(store, db, entry)
    return {
        k: v for k, v in entry.items() if k not in ("trial_key", "profile", "drift")
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dimension", choices=DIMS)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--file", type=Path)
    parser.add_argument("--save", action="store_true")
    args = parser.parse_args()
    item = trial(args.dimension, args.seed)
    if not args.file:
        if args.save:
            parser.error("--save requires --file")
        print(item["prompt"])
        return
    try:
        print(dump(collect(Store(), args.file, item, args.save)))
    except (ValueError, OSError, TypeError, KeyError, AttributeError) as exc:
        parser.error(
            "Cannot match a single completed diagnostic or store paused: "
            + type(exc).__name__
        )


if __name__ == "__main__":
    main()
