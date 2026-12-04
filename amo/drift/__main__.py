import argparse
import json
from pathlib import Path

from . import calibrate, observe
from .replay import alpaca, b3it


def main():
    parser = argparse.ArgumentParser(
        description="AMO drift experiments and offline calibration"
    )
    parser.add_argument(
        "action", choices=("simulate", "b3it", "alpaca", "calibrate", "observe")
    )
    parser.add_argument(
        "--input", type=Path, help="JSONL observations or local B3IT phase_2.json"
    )
    parser.add_argument("--state", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--download", action="store_true", help="Fetch the pinned public B3IT archive"
    )
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--trials", type=int, default=160)
    parser.add_argument("--target-fpr", type=float, default=0.05)
    parser.add_argument("--horizon", type=int, default=32)
    parser.add_argument(
        "--planned-blocks",
        type=int,
        help="Share the error budget across this many future blocks",
    )
    args = parser.parse_args()
    if not 0 < args.target_fpr < 1 or args.trials < 1:
        parser.error("invalid target or trial count")
    if args.action == "simulate":
        from .study import simulate

        result = simulate(args.seed, args.trials, args.target_fpr)
    elif args.action == "b3it":
        if not args.download and not args.input:
            parser.error("provide --input or explicitly request --download")
        result = b3it(args.input)
    elif not args.input:
        parser.error("--input required")
    elif args.action == "alpaca":
        result = alpaca(args.input, args.seed, args.trials, args.target_fpr)
    else:
        rows = [
            json.loads(line)
            for line in args.input.read_text(encoding="utf-8-sig").splitlines()
            if line.strip()
        ]
        if args.action == "calibrate":
            result = calibrate(
                rows,
                args.target_fpr,
                args.horizon,
                args.seed,
                planned_blocks=args.planned_blocks,
            )
        else:
            if not args.state:
                parser.error("provide --state from calibrate")
            state = json.loads(args.state.read_text(encoding="utf-8-sig"))
            records = []
            for row in rows:
                record = observe(state, row)
                state = record.pop("state")
                records.append(record)
            result = {"observations": records, "state": state}
    output = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
    if args.output:
        args.output.write_text(output + "\n", encoding="utf-8")
    else:
        print(output)


if __name__ == "__main__":
    main()
