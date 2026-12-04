import argparse
import json
import sys

from amo.schema import safe_name
from amo.storage import Store

from . import (
    DIMENSIONS,
    SPLITS,
    _local_url,
    estimate,
    generate,
    grade,
    public_item,
    require_active,
    run_local,
    save_result,
)


def show(data):
    print(json.dumps(data, ensure_ascii=False, indent=2), flush=True)


def main():
    parser = argparse.ArgumentParser(
        description="Generate, grade or explicitly run AMO diagnostic tasks."
    )
    parser.add_argument("action", choices=("show", "grade", "estimate", "run-local"))
    parser.add_argument("dimension", choices=DIMENSIONS)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--difficulty", type=int, choices=range(1, 6), default=2)
    parser.add_argument("--variant", type=int, default=0)
    parser.add_argument("--split", choices=SPLITS, default="train")
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--endpoint")
    parser.add_argument("--model")
    parser.add_argument(
        "--save",
        action="store_true",
        help="Save score and non-sensitive metadata to AMO",
    )
    parser.add_argument("--client", choices=("chatgpt", "codex", "local"))
    parser.add_argument("--target", help="Non-sensitive configuration label")
    parser.add_argument("--max-output-tokens", type=int, default=512)
    parser.add_argument("--max-requests", type=int, default=0)
    parser.add_argument(
        "--adaptive",
        action="store_true",
        help="Use training-only adaptive selection across levels 1..5",
    )
    parser.add_argument("--input-per-million", type=float)
    parser.add_argument("--output-per-million", type=float)
    parser.add_argument(
        "--sandbox",
        action="store_true",
        help="Allow isolated Python grading using local Docker",
    )
    args = parser.parse_args()
    try:
        execute(args, parser)
    except (PermissionError, ValueError) as error:
        parser.error(str(error))


def execute(args, parser):
    if args.save and args.action not in ("grade", "run-local"):
        parser.error("--save applies to grade or run-local")
    if (
        args.action == "grade"
        and args.save
        and (not args.client or not safe_name(args.target))
    ):
        parser.error("grade --save requires --client and a non-sensitive --target")
    if args.action == "run-local" and args.client not in (None, "local"):
        parser.error("run-local records always use client local")
    if args.save or args.action == "run-local":
        store = Store()
        require_active(store)
    if not 1 <= args.count <= 100 or (args.action == "grade" and args.count != 1):
        parser.error("count must be 1..100 and exactly 1 for stdin grading")
    if args.adaptive and (
        args.split != "train" or args.action not in ("estimate", "run-local")
    ):
        parser.error(
            "adaptive selection applies only to training estimates and local runs"
        )
    levels = range(1, 6) if args.adaptive else [args.difficulty]
    items = [
        generate(args.dimension, args.seed + i, level, args.variant, args.split)
        for i in range(args.count)
        for level in levels
    ]
    if args.action == "show":
        show([public_item(x) for x in items])
    elif args.action == "grade":
        result = grade(items[0], sys.stdin.read(32769), sandbox=args.sandbox)
        if args.save:
            result = save_result(store, args.client, args.target, items[0], result)
        show(result)
    else:
        longest = sorted(
            items, key=lambda item: len(item["prompt"].encode()), reverse=True
        )[: args.count]
        show(
            estimate(
                longest,
                args.max_output_tokens,
                args.input_per_million,
                args.output_per_million,
            )
        )
        if args.action == "run-local":
            if not args.model or not args.endpoint or args.count > args.max_requests:
                parser.error(
                    "specify --model, --endpoint and sufficient --max-requests"
                )
            args.endpoint = _local_url(args.endpoint)
            if not safe_name(args.model):
                parser.error("provide a non-sensitive local model identifier")
            print(
                "Only use an offline local server. A forwarding endpoint can consume paid quota."
            )
            if (
                not sys.stdin.isatty()
                or input(f"Type RUN {args.count} for {args.model} at {args.endpoint}: ")
                != f"RUN {args.count}"
            ):
                parser.error("cancelled")
            show(
                run_local(
                    items,
                    args.endpoint,
                    args.model,
                    confirmed=True,
                    max_requests=args.count,
                    max_output_tokens=args.max_output_tokens,
                    sandbox=args.sandbox,
                    adaptive=args.adaptive,
                    save=args.save,
                    target=args.target,
                )
            )


if __name__ == "__main__":
    main()
