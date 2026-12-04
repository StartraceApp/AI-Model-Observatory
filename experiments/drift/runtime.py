"""Validate the deployed rule on controlled observations, including recovery."""

import json
import math
import random
import statistics
from pathlib import Path

from amo.drift import calibrate, observe

SEED = 1142
HORIZON = 32
TRIALS = 200


def control(rng):
    return {
        "features": {"a": rng.gauss(0, 1), "b": rng.gauss(0, 1)},
        "latency_ms": rng.lognormvariate(6, 0.25),
        "capability": float(rng.random() < 0.8),
        "reasoning_tokens": round(rng.lognormvariate(5, 0.3)),
    }


def changed(row, scenario):
    if scenario == "configuration_proxy":
        row.update(capability=0.0, reasoning_tokens=5)
    elif scenario == "model_proxy":
        row["features"]["a"] += 4
    elif scenario == "network":
        row["latency_ms"] *= 10
    return row


def wilson(count, n):
    z = 1.959964
    p = count / n
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    center = p + z * z / (2 * n)
    return [
        max(0.0, (center - half) / (1 + z * z / n)),
        min(1.0, (center + half) / (1 + z * z / n)),
    ]


def study():
    rng = random.Random(SEED)
    state = calibrate(
        [control(rng) for _ in range(9600)], target_fpr=0.05, horizon=HORIZON
    )
    streams = [[control(rng) for _ in range(3 * HORIZON)] for _ in range(TRIALS)]
    result = {
        "source": "synthetic matched response metrics",
        "seed": SEED,
        "trials": TRIALS,
        "horizon": HORIZON,
        "calibration": state["calibration"],
        "threshold": state["threshold"],
    }
    for scenario, expected in (
        ("stable", None),
        ("network", "performance"),
        ("model_proxy", "behavior_drift"),
        ("configuration_proxy", "suspected_budget_change"),
    ):
        false = detected = wrong_budget = 0
        delays = []
        recovery = []
        intervals = []
        for stream in streams:
            current = state
            events = []
            for i, base in enumerate(stream):
                row = dict(base, features=dict(base["features"]))
                if HORIZON <= i < 2 * HORIZON:
                    changed(row, scenario)
                update = observe(current, row)
                current = update["state"]
                events.extend(update["events"])
            alarms = [e for e in events if e["kind"] != "recovered"]
            false += int(any(e["index"] <= HORIZON for e in alarms))
            intervals.append(alarms[0]["index"] if alarms else len(stream))
            during = [e for e in alarms if HORIZON < e["index"] <= 2 * HORIZON]
            wrong_budget += int(
                any(e["kind"] == "suspected_budget_change" for e in during)
            )
            hits = [e for e in during if e["kind"] == expected]
            if hits:
                detected += 1
                delays.append(hits[0]["index"] - HORIZON - 1)
                channel = (
                    "capability_drop" if scenario == "configuration_proxy" else expected
                )
                recovered = [
                    e
                    for e in events
                    if e["kind"] == "recovered"
                    and e.get("channel") == channel
                    and e["index"] > 2 * HORIZON
                ]
                if recovered:
                    recovery.append(recovered[0]["index"] - 2 * HORIZON)
        if expected:
            result[scenario] = {
                "detected": detected,
                "rate_interval_95": wilson(detected, TRIALS),
                "budget_suspicions": wrong_budget,
                "recovered": len(recovery),
                "median_delay": statistics.median(delays) if delays else None,
                "median_recovery_observations": statistics.median(recovery)
                if recovery
                else None,
            }
        else:
            result[scenario] = {
                "false_blocks": false,
                "rate_interval_95": wilson(false, TRIALS),
                "mean_first_alarm_capped_at_96": statistics.mean(intervals),
            }
    return result


if __name__ == "__main__":
    Path(__file__).with_name("runtime.json").write_text(
        json.dumps(study(), indent=2) + "\n", encoding="utf-8"
    )
