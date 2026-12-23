"""Parse time series from sensor attributes and resample them to slots.

Price and forecast integrations publish their series in different shapes.
This module accepts the common ones and turns them into intervals:

* ``[{"start": ..., "end": ..., "value": ...}]`` (Nord Pool, many price sensors)
* ``[{"hour": ..., "price": ...}]`` (hourly price lists)
* ``[{"period_start": ..., "pv_estimate": ...}]`` (Solcast, kW per period)
* ``{"2026-01-01T10:00:00+01:00": 1234, ...}`` (Open-Meteo Solar Forecast)

Timestamps may be ``datetime`` objects or ISO 8601 strings.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from statistics import median
from typing import Any

from .models import SLOT

TIME_KEYS = ("start", "period_start", "hour", "time", "datetime", "from")
END_KEYS = ("end", "period_end", "to")


@dataclass(frozen=True, slots=True)
class Interval:
    """A value that holds from ``start`` until ``end``."""

    start: datetime
    end: datetime
    value: float


def parse_time(value: Any) -> datetime | None:
    """Parse a datetime or ISO string. Naive values are taken as UTC."""
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, str):
        try:
            result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if result.tzinfo is None:
        result = result.replace(tzinfo=UTC)
    return result


def _to_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _first_key(item: Mapping[str, Any], keys: Iterable[str]) -> str | None:
    for key in keys:
        if key in item:
            return key
    return None


def _close_intervals(
    points: list[tuple[datetime, datetime | None, float]],
) -> list[Interval]:
    """Fill in missing ends from the next start or the typical step."""
    points.sort(key=lambda p: p[0])
    steps = [(b[0] - a[0]).total_seconds() for a, b in pairwise(points) if b[0] > a[0]]
    step = timedelta(seconds=median(steps)) if steps else timedelta(hours=1)
    result: list[Interval] = []
    for index, (start, given_end, value) in enumerate(points):
        end = given_end
        if end is None:
            nxt = points[index + 1][0] if index + 1 < len(points) else None
            end = nxt if nxt is not None and nxt - start <= step else start + step
        if end > start:
            result.append(Interval(start, end, value))
    return result


def parse_series(raw: Any, value_key: str | None = None) -> list[Interval]:
    """Turn a list or mapping from an attribute into sorted intervals.

    ``value_key`` picks the value field when an item has several, for example
    ``pv_estimate90`` for a cautious solar forecast.
    """
    points: list[tuple[datetime, datetime | None, float]] = []
    if isinstance(raw, Mapping):
        for key, item in raw.items():
            start = parse_time(key)
            value = _to_float(item)
            if start is not None and value is not None:
                points.append((start, None, value))
        return _close_intervals(points)
    if not isinstance(raw, Sequence) or isinstance(raw, str):
        return []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        time_key = _first_key(item, TIME_KEYS)
        if time_key is None:
            continue
        start = parse_time(item[time_key])
        if start is None:
            continue
        end_key = _first_key(item, END_KEYS)
        end = parse_time(item[end_key]) if end_key else None
        keys = (value_key,) if value_key else ("value", "price", "pv_estimate", "total", "power")
        found = _first_key(item, keys)
        value = _to_float(item[found]) if found else None
        if value is None:
            continue
        points.append((start, end, value))
    return _close_intervals(points)


def floor_slot(moment: datetime) -> datetime:
    """Round down to the start of the 15 minute slot."""
    minute = moment.minute - moment.minute % 15
    return moment.replace(minute=minute, second=0, microsecond=0)


def slot_starts(first: datetime, count: int) -> list[datetime]:
    """Return ``count`` consecutive slot starts from ``first``."""
    return [first + SLOT * index for index in range(count)]


def resample(intervals: Sequence[Interval], starts: Sequence[datetime]) -> list[float | None]:
    """Time-weighted average of the intervals over each slot.

    A slot that no interval touches gets ``None``.
    """
    result: list[float | None] = []
    ordered = sorted(intervals, key=lambda i: i.start)
    for start in starts:
        end = start + SLOT
        weight = 0.0
        total = 0.0
        for interval in ordered:
            if interval.start >= end:
                break
            if interval.end <= start:
                continue
            overlap = (min(end, interval.end) - max(start, interval.start)).total_seconds()
            if overlap > 0:
                weight += overlap
                total += overlap * interval.value
        result.append(total / weight if weight else None)
    return result


def horizon_end(intervals: Sequence[Interval]) -> datetime | None:
    """The end of the last interval, if any."""
    return max((i.end for i in intervals), default=None)
