"""Learned house load profile.

The model keeps a running average and a running 75th percentile of house load
(without cars) for every 15 minute slot of the day, split by:

* day kind: workday, or weekend/holiday
* occupancy: away, home, or home with guests

When a bucket has too little data it falls back to related buckets, so a new
install still gives a sensible forecast.

History whose occupancy is unknown (most of the seed from long-term
statistics) is kept in separate "general" buckets per day kind. They are only a
fallback and are never mixed into the away, home or guests profiles.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

MODEL_VERSION = 1
MIN_SAMPLES = 4
AWAY_FALLBACK_FACTOR = 0.6
GUEST_FALLBACK_FACTOR = 1.2
DEFAULT_LOAD_KW = 0.5
GENERAL = "general"
"""Bucket label for load whose occupancy is unknown."""


class DayKind(StrEnum):
    """Kind of day for the load profile."""

    WORKDAY = "workday"
    OFF = "off"


class Occupancy(StrEnum):
    """Who is home."""

    AWAY = "away"
    HOME = "home"
    GUESTS = "guests"


@dataclass(frozen=True, slots=True)
class LoadContext:
    """Conditions for one slot."""

    day: DayKind
    occupancy: Occupancy


def slot_of_day(moment: datetime) -> int:
    """Index 0..95 of the 15 minute slot in the local day."""
    return moment.hour * 4 + moment.minute // 15


@dataclass(slots=True)
class _Bucket:
    mean: float
    high: float
    count: int

    def update(self, value: float, quantile: float = 0.75) -> None:
        self.count += 1
        alpha = max(1.0 / self.count, 0.05)
        self.mean += alpha * (value - self.mean)
        scale = max(abs(self.mean), 0.1)
        step = alpha * scale * 2
        self.high += step * (quantile - (1.0 if value < self.high else 0.0))
        self.high = max(self.high, self.mean)


class LoadModel:
    """Running load statistics per slot, day kind and occupancy."""

    def __init__(self) -> None:
        self._buckets: dict[str, _Bucket] = {}

    @staticmethod
    def _key(day: DayKind, occupancy: Occupancy | str, slot: int) -> str:
        return f"{day}|{occupancy}|{slot}"

    @property
    def samples(self) -> int:
        """Total number of samples learned."""
        return sum(bucket.count for bucket in self._buckets.values())

    def update(self, moment: datetime, load_kw: float, context: LoadContext) -> None:
        """Learn one observation (``moment`` in local time)."""
        self._learn(self._key(context.day, context.occupancy, slot_of_day(moment)), load_kw)

    def update_general(self, moment: datetime, load_kw: float, day: DayKind) -> None:
        """Learn one observation whose occupancy is not known."""
        self._learn(self._key(day, GENERAL, slot_of_day(moment)), load_kw)

    def _learn(self, key: str, load_kw: float) -> None:
        if load_kw < 0 or load_kw > 100:
            return
        bucket = self._buckets.get(key)
        if bucket is None:
            self._buckets[key] = _Bucket(load_kw, load_kw * 1.2, 1)
        else:
            bucket.update(load_kw)

    def _get(self, day: DayKind, occupancy: Occupancy | str, slot: int) -> _Bucket | None:
        bucket = self._buckets.get(self._key(day, occupancy, slot))
        if bucket is not None and bucket.count >= MIN_SAMPLES:
            return bucket
        return None

    def estimate(self, moment: datetime, context: LoadContext) -> tuple[float, float]:
        """Expected and cautious (high) load in kW for one slot."""
        slot = slot_of_day(moment)
        exact = self._get(context.day, context.occupancy, slot)
        if exact is not None:
            return exact.mean, exact.high
        other_day = DayKind.OFF if context.day is DayKind.WORKDAY else DayKind.WORKDAY
        factor_home = self._factor(context.occupancy)
        fallbacks: tuple[tuple[Occupancy | str, float], ...] = (
            (context.occupancy, 1.0),
            (Occupancy.HOME, factor_home),
            (GENERAL, factor_home),
        )
        for occupancy, factor in fallbacks:
            for day in (context.day, other_day):
                bucket = self._get(day, occupancy, slot)
                if bucket is not None:
                    return bucket.mean * factor, bucket.high * factor
        nearby = [
            bucket
            for key, bucket in self._buckets.items()
            if bucket.count >= MIN_SAMPLES and key.endswith(f"|{slot}")
        ]
        if nearby:
            mean = sum(b.mean for b in nearby) / len(nearby)
            high = sum(b.high for b in nearby) / len(nearby)
            return mean, high
        everything = [b for b in self._buckets.values() if b.count >= MIN_SAMPLES]
        if everything:
            mean = sum(b.mean for b in everything) / len(everything)
            high = sum(b.high for b in everything) / len(everything)
            return mean, high
        return DEFAULT_LOAD_KW, DEFAULT_LOAD_KW * 1.5

    @staticmethod
    def _factor(occupancy: Occupancy) -> float:
        if occupancy is Occupancy.AWAY:
            return AWAY_FALLBACK_FACTOR
        if occupancy is Occupancy.GUESTS:
            return GUEST_FALLBACK_FACTOR
        return 1.0

    def forecast(
        self, moments: Sequence[datetime], contexts: Sequence[LoadContext]
    ) -> tuple[list[float], list[float]]:
        """Expected and cautious load for a run of slots."""
        expected: list[float] = []
        high: list[float] = []
        for moment, context in zip(moments, contexts, strict=True):
            mean, upper = self.estimate(moment, context)
            expected.append(mean)
            high.append(upper)
        return expected, high

    def as_dict(self) -> dict[str, Any]:
        """Serialise for storage."""
        return {
            "version": MODEL_VERSION,
            "buckets": {
                key: [round(b.mean, 4), round(b.high, 4), b.count]
                for key, b in self._buckets.items()
            },
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> LoadModel:
        """Restore from storage. Unknown versions start empty."""
        model = cls()
        if not data or data.get("version") != MODEL_VERSION:
            return model
        buckets = data.get("buckets", {})
        if isinstance(buckets, Mapping):
            for key, value in buckets.items():
                try:
                    mean, high, count = value
                    model._buckets[str(key)] = _Bucket(float(mean), float(high), int(count))
                except (TypeError, ValueError):
                    continue
        return model
