"""Command line entry point for local attribution experiments."""

import argparse
import json
from pathlib import Path

from amo.storage import home

from .evaluation import frozen_report
from .train import activate, train


def read_rows(path):
    with path.open(encoding="utf-8-sig") as stream:
        for i, line in enumerate(stream, 1):
            if line.strip():
                try:
                    yield json.loads(line)
                except ValueError:
                    raise ValueError(f"invalid JSON on line {i}") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    fit = commands.add_parser(
        "train", help="compare, calibrate and freeze a client model"
    )
    fit.add_argument("input", type=Path, help="approved features in JSONL format")
    fit.add_argument("--seed", type=int, default=42)
    fit.add_argument("--strategy", choices=["auto", "group", "time"], default="auto")
    fit.add_argument(
        "--unknown",
        action="append",
        default=[],
        help="reserve a source for final unknown testing",
    )
    fit.add_argument(
        "--holdout",
        nargs=2,
        metavar=("FIELD", "VALUE"),
        help="transfer test, never promoted",
    )
    fit.add_argument(
        "--alpha", type=float, default=0.05, help="per-gate tail probability"
    )
    fit.add_argument("--min-tokens", type=int, default=32)
    fit.add_argument(
        "--algorithm",
        action="append",
        help="restrict the comparison to named candidate(s)",
    )
    fit.add_argument(
        "--freeze-only", action="store_true", help="keep existing active version"
    )
    select = commands.add_parser(
        "activate", help="promote or roll back to a trusted local version"
    )
    select.add_argument("version")
    evaluate = commands.add_parser(
        "evaluate", help="print frozen metrics or score an independent JSONL file"
    )
    evaluate.add_argument("input", nargs="?", type=Path)
    evaluate.add_argument(
        "--version", help="frozen version, defaults to the active model"
    )
    for command in (fit, select, evaluate):
        command.add_argument("--model-dir", type=Path, default=home() / "models")
        command.add_argument("--client", required=True)
    args = parser.parse_args()
    try:
        if args.command == "evaluate":
            records = read_rows(args.input) if args.input else None
            report = frozen_report(args.model_dir, args.client, args.version, records)
            print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
            return
        if args.command == "activate":
            activate(args.model_dir, args.client, args.version)
            return
        if args.holdout and args.holdout[0] not in {
            "language",
            "task",
            "environment",
            "client",
        }:
            parser.error("--holdout requires language, task, environment or client")
        result = train(
            read_rows(args.input),
            args.model_dir,
            args.client,
            seed=args.seed,
            strategy=args.strategy,
            alpha=args.alpha,
            min_tokens=args.min_tokens,
            holdout=args.holdout,
            unknown=args.unknown,
            algorithms=args.algorithm,
            publish=not args.freeze_only,
        )
        print(result / "report.json")
    except (KeyError, OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
