#!/usr/bin/env python3
"""Compare sensor window policies offline using a five-sensor ns-3 run.log."""

import argparse
import json
import math
import statistics
from pathlib import Path


def read_trace(path):
    """Read the nominal sample grid and fully valid decoded arrivals."""
    config = None
    result = None
    arrivals = {}
    seen = set()
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            event, *fields = line.rstrip().split(",")
            if event not in {"FIVE_SENSOR_CONFIG", "SENSOR_DECODED", "FIVE_SENSOR_RESULT"}:
                continue
            data = dict(field.split("=", 1) for field in fields)
            if event == "FIVE_SENSOR_CONFIG":
                if config is not None:
                    raise ValueError("Expected one five-sensor run per log")
                config = data
                continue
            if event == "FIVE_SENSOR_RESULT":
                if result is not None:
                    raise ValueError("Duplicate five-sensor result")
                result = data
                continue
            if config is None or result is not None:
                raise ValueError("Decoded samples must be between config and result")
            worker, sequence = int(data["worker"]), int(data["sequence"])
            received = float(data["time"])
            identity = (worker, sequence)
            if identity in seen:
                raise ValueError(f"Duplicate decoded sample: {identity}")
            seen.add(identity)
            if int(data["validity"]) == 31:
                arrivals.setdefault(worker, []).append((received, sequence))
    if config is None or result is None:
        raise ValueError("Expected a complete five-sensor run with config and final result")
    devices, samples = int(config["devices"]), int(config["samplesPerDevice"])
    if (int(result["gatewayReceived"]) != len(seen)
            or any(not (0 <= worker < devices and 0 <= seq < samples) for worker, seq in seen)):
        raise ValueError("Decoded samples do not match the reported run")
    return devices, samples, float(config["period"]), arrivals


def replay(arrivals, samples, period, window, max_missing, max_age, grace):
    """Evaluate both policies on the same nominal grid, using only prior arrivals.

    The five-sensor scenario starts generation at simulated second 1. Age is
    measured at the replay decision time. This tool does not replay the edge
    queue, inference or the alert-delivery scenario.
    """
    if not (1 <= window <= samples and 0 <= max_missing < window):
        raise ValueError("Require 1 <= window <= samples and 0 <= max_missing < window")
    if not (math.isfinite(period) and period > 0 and math.isfinite(grace)
            and 0 <= grace < period and math.isfinite(max_age) and max_age > 0):
        raise ValueError("Require positive period and max age, and 0 <= grace < period")

    def generation(sequence):
        return 1 + sequence * period

    ordered = sorted(arrivals)
    if any(not (0 <= seq < samples and math.isfinite(rx) and rx + 1e-8 >= generation(seq))
           for rx, seq in ordered):
        raise ValueError("Arrival violates the nominal sampling grid")

    cursor, newest = 0, None
    received = set()
    outcomes = {"latest_received": [], "clock_aligned": []}
    for sequence in range(samples):
        now = generation(sequence) + grace
        while cursor < len(ordered) and ordered[cursor][0] <= now + 1e-9:
            _, seq = ordered[cursor]
            received.add(seq)
            newest = seq if newest is None else max(newest, seq)
            cursor += 1
        if sequence < window - 1:
            continue
        for policy, anchor in (("latest_received", newest), ("clock_aligned", sequence)):
            ready = anchor is not None and anchor >= window - 1
            slots = range(anchor - window + 1, anchor + 1) if ready else ()
            missing = [slot for slot in slots if slot not in received]
            age = now - generation(newest) if newest is not None and newest in slots else None
            usable = ready and len(missing) <= max_missing and age is not None and age <= max_age + 1e-9
            outcomes[policy].append(dict(opportunity=sequence, time=now, anchor=anchor,
                                         missing=missing if ready else None,
                                         newest_age_seconds=age, usable=usable))
    return outcomes


def summarize(rows):
    usable = [row for row in rows if row["usable"]]
    return {
        "opportunities": len(rows),
        "usable": len(usable),
        "usable_percent": 100 * len(usable) / len(rows) if rows else None,
        "first_usable_seconds_from_first_sample": usable[0]["time"] - 1 if usable else None,
        "mean_newest_age_seconds_when_usable": (
            statistics.mean(row["newest_age_seconds"] for row in usable) if usable else None
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path, help="Five-sensor monitoring run.log")
    parser.add_argument("--window", type=int, required=True, help="Number of sampling slots")
    parser.add_argument("--max-missing", type=int, default=0)
    parser.add_argument("--max-age", type=float, required=True, help="Newest-sample age limit in seconds")
    parser.add_argument("--grace", type=float, default=0, help="Wait after each nominal generation time")
    parser.add_argument("--details", action="store_true", help="Include every decision and its missing slots")
    args = parser.parse_args()
    try:
        devices, samples, period, arrivals = read_trace(args.log)
        if devices < 1 or any(not 0 <= worker < devices for worker in arrivals):
            raise ValueError("Invalid worker count or sample identity")
        report = {"period_seconds": period, "window": args.window,
                  "max_missing": args.max_missing, "max_age_seconds": args.max_age,
                  "grace_seconds": args.grace, "workers": []}
        for worker in range(devices):
            outcomes = replay(arrivals.get(worker, []), samples, period, args.window,
                              args.max_missing, args.max_age, args.grace)
            report["workers"].append({"worker": worker, "summary": {
                name: summarize(rows) for name, rows in outcomes.items()
            }, **({"decisions": outcomes} if args.details else {})})
    except (OSError, ValueError, KeyError) as error:
        parser.exit(2, f"{error}\n")
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
