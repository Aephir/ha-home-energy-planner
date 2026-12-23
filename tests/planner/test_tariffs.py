"""Tests for published tariffs: reading, applying by date, and finding the household's."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from custom_components.home_energy_planner.planner.tariffs import (
    VAT,
    Tariffs,
    detect_grid_tariff,
    parse_charges,
    rank_grid_tariffs,
)

TZ = ZoneInfo("Europe/Copenhagen")


def _row(owner: str, note: str, start: str, end: str | None, prices: list[Any]) -> dict[str, Any]:
    row: dict[str, Any] = {
        "ChargeOwner": owner,
        "ChargeTypeCode": "X",
        "Note": note,
        "ValidFrom": start,
        "ValidTo": end,
    }
    row.update({f"Price{i}": p for i, p in enumerate(prices, start=1)})
    return row


def _season(low: float, day: float, peak: float) -> list[float]:
    return [low] * 6 + [day] * 11 + [peak] * 4 + [day] * 3


RECORDS = [
    # Like a Danish grid company: summer to 1 October, winter after.
    _row(
        "Grid A",
        "Nettarif C",
        "2026-04-01T00:00:00",
        "2026-10-01T00:00:00",
        _season(0.106, 0.159, 0.414),
    ),
    _row(
        "Grid A",
        "Nettarif C",
        "2026-10-01T00:00:00",
        "2027-01-01T00:00:00",
        _season(0.106, 0.319, 0.956),
    ),
    _row(
        "Grid B",
        "Nettarif C time",
        "2026-01-01T00:00:00",
        None,
        _season(0.05, 0.15, 0.45),
    ),
    _row(
        "Energinet", "Transmissions nettarif", "2026-01-01T00:00:00", "2027-01-01T00:00:00", [0.043]
    ),
    _row("Energinet", "Systemtarif", "2026-01-01T00:00:00", "2027-01-01T00:00:00", [0.072]),
    _row("Energinet", "Elafgift", "2026-01-01T00:00:00", "2028-01-01T00:00:00", [0.008]),
    _row("Energinet", "Systemtarif", "2027-01-01T00:00:00", None, [0.049]),
    _row("Broken", "Nettarif C", None, None, [0.1]),  # type: ignore[arg-type]
]


def _at(local: str) -> datetime:
    return datetime.fromisoformat(local).replace(tzinfo=TZ).astimezone(UTC)


def test_parse_fills_a_flat_day_and_skips_broken_rows() -> None:
    charges = parse_charges(RECORDS)
    assert len(charges) == len(RECORDS) - 1
    fee = next(c for c in charges if c.note == "Elafgift")
    assert fee.prices == (0.008,) * 24


def test_tariffs_follow_the_season_and_new_year() -> None:
    tariffs = Tariffs(parse_charges(RECORDS), "Grid A|X")
    fees = 0.043 + 0.072 + 0.008
    # 30 September, 18:00: summer peak. The next day: winter peak.
    assert abs(tariffs.at(_at("2026-09-30T18:00"), TZ) - VAT * (0.414 + fees)) < 1e-9
    assert abs(tariffs.at(_at("2026-10-01T18:00"), TZ) - VAT * (0.956 + fees)) < 1e-9
    assert abs(tariffs.at(_at("2026-10-01T03:00"), TZ) - VAT * (0.106 + fees)) < 1e-9
    # Not published yet for the grid company in 2027.
    assert tariffs.at(_at("2027-01-01T18:00"), TZ) is None
    assert tariffs.changes_between(_at("2026-09-29T00:00"), _at("2026-10-03T00:00"), TZ) == [
        "2026-10-01"
    ]
    described = tariffs.describe(_at("2026-10-01T18:00"), TZ)
    assert described["grid"]["valid_from"].startswith("2026-10-01")
    # Without a grid tariff only the fees. A fee that is not published yet means unknown.
    fees_only = Tariffs(parse_charges(RECORDS), None)
    assert abs(fees_only.at(_at("2026-12-31T18:00"), TZ) - VAT * fees) < 1e-9
    assert fees_only.at(_at("2027-01-01T18:00"), TZ) is None


def _pairs(grid: str, markup: float = 0.1) -> list[tuple[datetime, float, float]]:
    """Hourly (hour, spot, buy) for two October days, priced with ``grid``'s tariff."""
    tariffs = Tariffs(parse_charges(RECORDS), grid)
    pairs = []
    start = _at("2026-10-10T00:00")
    for i in range(48):
        hour = start + timedelta(hours=i)
        spot = 1.0 + 0.5 * ((i * 7) % 5) / 5
        pairs.append((hour, spot, VAT * spot + tariffs.at(hour, TZ) + markup))
    return pairs


def test_the_household_grid_tariff_is_found() -> None:
    charges = parse_charges(RECORDS)
    match = detect_grid_tariff(_pairs("Grid A|X"), charges, TZ)
    assert match is not None
    assert match.key == "Grid A|X"
    assert match.spread < 1e-6
    ranked = rank_grid_tariffs(_pairs("Grid A|X"), charges, TZ)
    assert [m.key for m in ranked] == ["Grid A|X", "Grid B|X"]


def test_no_match_when_no_tariff_fits() -> None:
    charges = parse_charges(RECORDS)
    pairs = [
        (h, s, b + (0.5 if 8 <= h.astimezone(TZ).hour < 10 else 0))
        for h, s, b in _pairs("Grid A|X")
    ]
    assert detect_grid_tariff(pairs, charges, TZ) is None
    assert detect_grid_tariff([], charges, TZ) is None
