"""Write a synthetic sample scenario: ``python -m backtest.make_sample out.json``.

Prices, load and solar follow simple daily shapes with seeded noise. Nothing in
it comes from a real house.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import math
from pathlib import Path
import random
import sys

DAYS = 10


def build(seed: int = 1) -> dict[str, object]:
    """Build the scenario dictionary."""
    rng = random.Random(seed)
    start = datetime(2026, 11, 2, tzinfo=UTC)
    buy, spot, load, pv = [], [], [], []
    for hour in range(DAYS * 24):
        when = start + timedelta(hours=hour)
        h = when.hour
        evening = 1.0 if 16 <= h < 20 else 0.0
        night = 1.0 if h < 5 else 0.0
        day_level = rng.uniform(0.4, 1.4)
        raw = day_level * (0.9 + 0.8 * evening - 0.5 * night) + rng.gauss(0, 0.1)
        tariff = 0.9 + 0.6 * evening
        spot.append({"start": when.isoformat(), "value": round(raw, 4)})
        buy.append({"start": when.isoformat(), "value": round(raw * 1.25 + tariff, 4)})
        base = 0.4 + 0.6 * evening + 0.3 * (7 <= h < 9) + rng.uniform(0, 0.3)
        load.append({"start": when.isoformat(), "value": round(base, 3)})
        sun = max(0.0, math.sin(math.pi * (h - 8) / 8)) if 8 <= h <= 16 else 0.0
        pv.append({"start": when.isoformat(), "value": round(3.5 * sun * rng.uniform(0.2, 1), 3)})
    sessions = []
    for day in range(DAYS):
        arrive = start + timedelta(days=day, hours=16, minutes=30)
        sessions.append(
            {
                "arrive": arrive.isoformat(),
                "depart": (arrive + timedelta(hours=14)).isoformat(),
                "soc": rng.randint(30, 60),
                "target": 80,
            }
        )
    return {
        "timezone": "Europe/Copenhagen",
        "site": {"phases": 3, "fuse_a": 25},
        "sell_fee": 0.015,
        "day_ahead_publish_hour": 13,
        "battery": {
            "capacity_kwh": 20,
            "min_soc": 0.15,
            "max_soc": 0.9,
            "max_charge_kw": 5,
            "max_discharge_kw": 5,
            "round_trip_efficiency": 0.9,
            "wear_cost": 0.07,
            "start_soc": 0.5,
        },
        "cars": [
            {
                "id": "car",
                "capacity_kwh": 75,
                "max_kw": 11,
                "efficiency": 0.9,
                "limit": 90,
                "sessions": sessions,
            }
        ],
        "series": {"buy": buy, "spot": spot, "load": load, "pv": pv},
    }


def main() -> int:
    """Write the sample file."""
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("backtest/sample/sample.json")
    target.write_text(json.dumps(build(), indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
