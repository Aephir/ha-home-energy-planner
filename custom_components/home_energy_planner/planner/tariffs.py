"""Danish grid tariffs and fees by date, for turning spot prices into buy prices.

A Danish buy price is

    (spot + grid tariff[hour] + Energinet's fees + electricity tax + supplier's
    markup) × 1.25 VAT

The grid tariff depends on the hour and changes with the season (winter from
October to March, summer from April to September) and usually on 1 January,
and Energinet's fees and the tax change on 1 January. So a buy price sensor
read today says nothing reliable about the buy price after such a change.

Energinet publishes every grid company's tariffs, with the dates they apply
from, in the DatahubPricelist dataset of Energi Data Service, usually months
ahead. This module reads those records, finds which grid tariff the household
pays by matching them against its own buy and spot prices, and gives the
tariffs and fees for any hour.

The household's own extras (the supplier's markup, which may differ by hour)
are still learned from the buy price sensor; only what changes by date comes
from the published tariffs.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, tzinfo
import math
from statistics import pstdev
from typing import Any

from .price_model import fit_tariff

VAT = 1.25
"""Danish VAT on electricity, tariffs, fees and tax."""

GRID_NOTES = ("Nettarif C", "Nettarif C time")
"""Names of the household (C customer) grid tariffs."""

FEE_NOTES = ("Transmissions nettarif", "Systemtarif", "Elafgift")
"""Charges every Danish household pays on top of the grid tariff."""

MATCH_LIMIT = 0.005
"""A grid tariff matches when what is left over varies less than this by hour
(currency per kWh, VAT included)."""


@dataclass(frozen=True, slots=True)
class Charge:
    """One price list entry: a charge's price per local hour over a period."""

    owner: str
    code: str
    note: str
    valid_from: datetime
    """Local time, without time zone, as published."""

    valid_to: datetime | None
    prices: tuple[float, ...]
    """24 prices per kWh without VAT, for local hours 0–23."""

    @property
    def key(self) -> str:
        """Identifies the tariff across its periods."""
        return f"{self.owner}|{self.code}"

    def covers(self, local: datetime) -> bool:
        """Whether it applies at this local time (without time zone)."""
        return self.valid_from <= local and (self.valid_to is None or local < self.valid_to)


def _price_list(row: Mapping[str, Any]) -> tuple[float, ...] | None:
    first = row.get("Price1")
    if first is None:
        return None
    prices = []
    for hour in range(1, 25):
        value = row.get(f"Price{hour}")
        prices.append(float(first if value is None else value))
    return tuple(prices)


def _local(value: Any) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(str(value)).replace(tzinfo=None)


def parse_charges(records: Sequence[Mapping[str, Any]]) -> list[Charge]:
    """Charges from DatahubPricelist records; skips what cannot be read."""
    charges = []
    for row in records:
        prices = _price_list(row)
        start = _local(row.get("ValidFrom"))
        if prices is None or start is None:
            continue
        charges.append(
            Charge(
                owner=str(row.get("ChargeOwner") or ""),
                code=str(row.get("ChargeTypeCode") or ""),
                note=str(row.get("Note") or ""),
                valid_from=start,
                valid_to=_local(row.get("ValidTo")),
                prices=prices,
            )
        )
    return charges


class Tariffs:
    """A grid tariff and the national fees, by local hour."""

    def __init__(self, charges: Sequence[Charge], grid_key: str | None) -> None:
        """Use the fees from ``charges`` and the grid tariff ``grid_key``."""
        self.grid_key = grid_key
        self._grid = sorted(
            (c for c in charges if c.key == grid_key), key=lambda c: c.valid_from, reverse=True
        )
        self._fees: dict[str, list[Charge]] = {}
        for charge in charges:
            if charge.note in FEE_NOTES:
                self._fees.setdefault(charge.note, []).append(charge)
        for entries in self._fees.values():
            entries.sort(key=lambda c: c.valid_from, reverse=True)

    @staticmethod
    def _find(entries: Sequence[Charge], local: datetime) -> Charge | None:
        return next((c for c in entries if c.covers(local)), None)

    def at(self, moment: datetime, tz: tzinfo) -> float | None:
        """Grid tariff plus fees, VAT included, or ``None`` when not published."""
        local = moment.astimezone(tz).replace(tzinfo=None)
        total = 0.0
        if self.grid_key is not None:
            grid = self._find(self._grid, local)
            if grid is None:
                return None
            total += grid.prices[local.hour]
        for note in FEE_NOTES:
            fee = self._find(self._fees.get(note, []), local)
            if fee is None:
                return None
            total += fee.prices[local.hour]
        return total * VAT

    def describe(self, moment: datetime, tz: tzinfo) -> dict[str, Any]:
        """What applies at ``moment``, for logs and diagnostics."""
        local = moment.astimezone(tz).replace(tzinfo=None)
        out: dict[str, Any] = {}
        if self.grid_key is not None:
            grid = self._find(self._grid, local)
            out["grid"] = (
                {
                    "tariff": self.grid_key,
                    "valid_from": grid.valid_from.isoformat(),
                    "valid_to": grid.valid_to.isoformat() if grid.valid_to else None,
                    "prices": list(grid.prices),
                }
                if grid
                else None
            )
        for note in FEE_NOTES:
            fee = self._find(self._fees.get(note, []), local)
            out[note] = fee.prices[0] if fee else None
        return out

    def changes_between(self, start: datetime, end: datetime, tz: tzinfo) -> list[str]:
        """Dates at which a tariff or fee changes in ``[start, end)``."""
        lo = start.astimezone(tz).replace(tzinfo=None)
        hi = end.astimezone(tz).replace(tzinfo=None)
        entries = [*self._grid, *(c for v in self._fees.values() for c in v)]
        return sorted({c.valid_from.date().isoformat() for c in entries if lo < c.valid_from < hi})


def adjusted_pairs(
    pairs: Sequence[tuple[datetime, float, float]], tariffs: Tariffs, tz: tzinfo
) -> list[tuple[datetime, float, float]]:
    """(hour, spot, buy − tariffs) for the pairs whose tariffs are known."""
    out = []
    for moment, spot, buy in pairs:
        charge = tariffs.at(moment, tz)
        if charge is not None:
            out.append((moment, spot, buy - charge))
    return out


@dataclass(frozen=True, slots=True)
class Match:
    """How well a grid tariff explains the buy prices."""

    key: str
    spread: float
    """How much what is left over varies by hour; 0 is a perfect match."""


def rank_grid_tariffs(
    pairs: Sequence[tuple[datetime, float, float]],
    charges: Sequence[Charge],
    tz: tzinfo,
) -> list[Match]:
    """Grid tariffs in force at the latest pair, best match first.

    Once the right tariff and the fees are taken off, what is left of the buy
    price is ``factor × spot`` plus the supplier's markup, which is nearly the
    same in every hour. The tariff with the flattest remainder fits best.
    """
    if not pairs:
        return []
    latest = max(p[0] for p in pairs).astimezone(tz).replace(tzinfo=None)
    matches = []
    for key in sorted({c.key for c in charges if c.note in GRID_NOTES and c.covers(latest)}):
        adjusted = adjusted_pairs(pairs, Tariffs(charges, key), tz)
        if len(adjusted) < len(pairs) * 0.9:
            continue
        fitted = fit_tariff(adjusted, tz)
        if fitted is None:
            continue
        spread = pstdev(fitted[1].values())
        if math.isfinite(spread):
            matches.append(Match(key, spread))
    return sorted(matches, key=lambda m: m.spread)


def detect_grid_tariff(
    pairs: Sequence[tuple[datetime, float, float]],
    charges: Sequence[Charge],
    tz: tzinfo,
) -> Match | None:
    """The grid tariff that explains the (hour, spot, buy) pairs, if one fits."""
    ranked = rank_grid_tariffs(pairs, charges, tz)
    if ranked and ranked[0].spread <= MATCH_LIMIT:
        return ranked[0]
    return None
