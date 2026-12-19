"""Resume pre-registered, paired text-only Codex controls without retaining answer text."""

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from collect_reply_controls import INSTRUCTION, collect, digest
from reply_control_questions import BLIND, DEVELOPMENT

MODELS = ("gpt-5.6-luna", "gpt-6.1-terra", "gpt-6.2-astra", "gpt-6.2-sol")


def atomic(path, document):
    tmp = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        tmp.write_text(
            json.dumps(document, ensure_ascii=False, allow_nan=False), encoding="utf8"
        )
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


@contextmanager
def lock(folder):
    """OS releases the writer lock if a collection process exits unexpectedly."""
    with (folder / ".collection.lock").open("a+b") as f:
        if f.tell() == 0:
            f.write(b"0")
            f.flush()
        f.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def prepare(folder, split, text, cli_version):
    groups = []
    seen = set()
    for number, lines in enumerate(text.strip().split("\n\n"), 1):
        fold = f"{split}-b{number:02}"
        prompts = {}
        for line in lines.splitlines():
            key, question = line.split("|", 1)
            if key in seen or not question.strip():
                raise ValueError("expected unique, nonempty prompts")
            seen.add(key)
            prompts[key] = question
        if len(prompts) != 6:
            raise ValueError("expected six prompts per fold")
        groups.append({"fold_group": fold, "prompts": prompts})
    manifest = {
        "format": "amo-balanced-controls-v2",
        "split": split,
        "models": MODELS,
        "cli_version": cli_version,
        "effort": "medium",
        "instruction": INSTRUCTION,
        "folds": groups,
        "target_count": len(seen) * len(MODELS),
        "label_source": "requested_configuration",
        "retain_short_answers": True,
    }
    path = folder / "manifest.json"
    canonical = json.dumps(manifest, sort_keys=True, ensure_ascii=False)
    if path.exists():
        if (
            json.dumps(
                json.loads(path.read_text(encoding="utf8")),
                sort_keys=True,
                ensure_ascii=False,
            )
            != canonical
        ):
            raise ValueError("existing manifest does not match this run")
    else:
        atomic(path, manifest)
    (folder / "batches").mkdir(exist_ok=True)
    return manifest


def get_group(folder, fold, model):
    path = folder / "batches" / f"{fold}-{model}.json"
    return path, json.loads(path.read_text(encoding="utf8")) if path.exists() else {
        "samples": [],
        "calls": [],
    }


def run_group(cli, cwd, folder, split, group, model):
    fold, prompts = group["fold_group"], group["prompts"]
    path, result = get_group(folder, fold, model)
    for attempt in range(3):
        known = {row["prompt_id"] for row in result["samples"]}
        questions = {k: v for k, v in prompts.items() if k not in known}
        if not questions:
            break
        batch_id = uuid4().hex
        call = {
            "batch_id": batch_id,
            "requested": list(questions),
            "started_at": datetime.now(UTC).isoformat(),
        }
        try:
            samples = collect(cli, model, questions, cwd, full_features=True)
            for row in samples:
                tag = row["prompt_id"]
                row.update(
                    batch_id=batch_id,
                    fold_group=fold,
                    family_id=f"{split}-{tag}",
                    prompt_sha256=digest(questions[tag]),
                    label_source="requested_configuration",
                )
            result["samples"].extend(samples)
            call.update(
                status="ok" if len(samples) == len(questions) else "missing_items",
                accepted=len(samples),
            )
        except (
            OSError,
            ValueError,
            TypeError,
            RuntimeError,
            subprocess.TimeoutExpired,
        ) as error:
            # CLI stdout/stderr and validation snippets can contain actual answer text.
            kind = (
                "quota"
                if isinstance(error, RuntimeError) and ": quota " in str(error)
                else type(error).__name__
            )
            call.update(status=kind, accepted=0)
        call["finished_at"] = datetime.now(UTC).isoformat()
        result["calls"].append(call)
        atomic(path, result)
        if len(result["samples"]) == len(prompts) or call["status"] == "quota":
            break
        if attempt < 2:
            time.sleep(2**attempt)
    return len(result["samples"]), result["calls"][-1]["status"]


def publish(folder, manifest):
    rows, counts, calls = [], {}, 0
    for group in manifest["folds"]:
        for model in MODELS:
            _, result = get_group(folder, group["fold_group"], model)
            rows.extend(result["samples"])
            counts[model] = counts.get(model, 0) + len(result["samples"])
            calls += len(result["calls"])
    complete = len(rows) == manifest["target_count"]
    version = "cli-" + digest(json.dumps(rows, sort_keys=True, ensure_ascii=False))[:12]
    atomic(
        folder / "features.json",
        {
            "format": "amo-reply-controls-v1",
            "split": manifest["split"],
            "source_kind": "codex_controlled",
            "source_label": "Codex CLI 同题实测",
            "version": version,
            "protocol": manifest["format"],
            "reasoning_effort": "medium",
            "cli_version": manifest["cli_version"],
            "schema": "AMO text-only anonymous features",
            "complete": complete,
            "counts": counts,
            "target_count": manifest["target_count"],
            "call_count": calls,
            "samples": rows,
        },
    )
    return complete, counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("development", type=Path)
    parser.add_argument("sealed", type=Path)
    parser.add_argument("--workers", type=int, default=6, choices=range(1, 9))
    parser.add_argument("--prepare", action="store_true")
    args = parser.parse_args()
    if args.development.resolve() == args.sealed.resolve():
        parser.error("provide separate development and sealed directories")
    cli = shutil.which("codex.exe") or shutil.which("codex")
    if not cli:
        parser.error("Codex CLI not found")
    version = subprocess.check_output([cli, "--version"], encoding="utf8").strip()
    with ExitStack() as stack:
        for directory in (args.development, args.sealed):
            directory.mkdir(parents=True, exist_ok=True)
            stack.enter_context(lock(directory))
        dev = prepare(args.development, "dev", DEVELOPMENT, version)
        blind = prepare(args.sealed, "blind", BLIND, version)
        if {k for g in dev["folds"] for k in g["prompts"]} & {
            k for g in blind["folds"] for k in g["prompts"]
        }:
            raise ValueError("overlapping prompt IDs")
        items = [(args.development, dev), (args.sealed, blind)]
        for directory, manifest in items:
            publish(directory, manifest)
        if args.prepare:
            return
        cwd = stack.enter_context(tempfile.TemporaryDirectory(prefix="amo-reference-"))
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=args.workers))
        futures = {}
        for i in range(len(dev["folds"])):
            for directory, manifest in items:
                if i >= len(manifest["folds"]):
                    continue
                group = manifest["folds"][i]
                for model in MODELS:
                    future = pool.submit(
                        run_group, cli, cwd, directory, manifest["split"], group, model
                    )
                    futures[future] = (directory, manifest, group["fold_group"], model)
        for job in as_completed(futures):
            directory, manifest, fold, model = futures[job]
            n, status = job.result()
            publish(directory, manifest)
            print(f"{fold} {model}: {n}/6 {status}", flush=True)
        if not all(publish(path, manifest)[0] for path, manifest in items):
            raise SystemExit("Incomplete panels: rerun to resume only missing cells.")


if __name__ == "__main__":
    main()
