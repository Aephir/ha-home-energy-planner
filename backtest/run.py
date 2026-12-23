"""Command line entry: ``python -m backtest.run scenario.json``."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys
import time

from .simulate import Result, finish, load_scenario, run_baseline, run_planner


def _row(result: Result) -> str:
    return (
        f"{result.name:<11} {result.adjusted_cost:>10.2f} {result.cost:>10.2f} "
        f"{result.import_kwh:>9.1f} {result.export_kwh:>9.1f} {result.shortfall_kwh:>9.1f}"
    )


def main(argv: list[str] | None = None) -> int:
    """Run all strategies on one scenario and print a table."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", type=Path)
    parser.add_argument("--replan-minutes", type=int, default=60)
    parser.add_argument("--warmup-days", type=int, default=7)
    parser.add_argument("--oracle-load", action="store_true", help="plan with the actual load")
    parser.add_argument("--steps", type=int, default=40, help="battery levels in the planner")
    parser.add_argument(
        "--house-reserve",
        type=float,
        default=0.0,
        help="share (0-1) of the house need until the next cheap hours kept when selling",
    )
    parser.add_argument("--json", action="store_true", help="print JSON instead of a table")
    args = parser.parse_args(argv)

    scenario = load_scenario(json.loads(args.scenario.read_text()))
    started = time.monotonic()
    results = [
        run_baseline(scenario, battery_self_use=False),
        run_baseline(scenario, battery_self_use=True),
        run_planner(
            scenario,
            replan_minutes=args.replan_minutes,
            warmup_days=args.warmup_days,
            oracle_load=args.oracle_load,
            steps=args.steps,
            house_reserve=args.house_reserve,
        ),
    ]
    if scenario.battery is None:
        results.pop(1)
    finish(scenario, results)
    elapsed = time.monotonic() - started
    if args.json:
        print(json.dumps([asdict(r) for r in results]))
        return 0
    print(f"{len(scenario.starts)} slots, {elapsed:.1f} s")
    print(
        f"{'strategy':<11} {'adjusted':>10} {'cost':>10} {'import':>9} {'export':>9} {'short':>9}"
    )
    for result in results:
        print(_row(result))
    planner = results[-1]
    if planner.modes:
        print("battery modes:", ", ".join(f"{k} {v}" for k, v in sorted(planner.modes.items())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
