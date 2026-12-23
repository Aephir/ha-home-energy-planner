"""Turn car state into what the planner needs."""

from __future__ import annotations

from datetime import datetime, time, timedelta

from .models import CarNeed


def next_departure(now: datetime, departure: time, override: datetime | None = None) -> datetime:
    """Next departure: a one-off override if it lies ahead, else the daily time.

    ``now`` must be in local time; the result has the same time zone.
    """
    if override is not None and override > now:
        return override
    candidate = now.replace(hour=departure.hour, minute=departure.minute, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate


def need_from_soc(
    car_id: str,
    soc_pct: float,
    capacity_kwh: float,
    target_pct: float,
    limit_pct: float,
    deadline: datetime | None,
    max_kw: float,
    value_price: float | None,
    efficiency: float = 0.9,
    min_kw: float = 0.0,
    phases: int = 3,
    asap: bool = False,
) -> CarNeed:
    """Need for a car that reports its charge level.

    Energy up to ``target_pct`` must be in by the deadline. Energy between the
    target and the car's own charge limit is taken only when cheap.
    """
    soc = min(max(soc_pct, 0.0), 100.0)
    target = min(target_pct, limit_pct)
    need = max(0.0, target - soc) / 100 * capacity_kwh
    extra = max(0.0, limit_pct - max(soc, target)) / 100 * capacity_kwh
    return CarNeed(
        car_id=car_id,
        energy_needed_kwh=need,
        deadline=deadline,
        max_kw=max_kw,
        extra_kwh=extra,
        value_price=value_price,
        min_kw=min_kw,
        efficiency=efficiency,
        phases=phases,
        asap=asap,
    )


def need_from_energy(
    car_id: str,
    energy_kwh: float,
    deadline: datetime | None,
    max_kw: float,
    efficiency: float = 0.9,
    min_kw: float = 0.0,
    phases: int = 3,
    asap: bool = False,
) -> CarNeed:
    """Need for a car that does not report its charge level."""
    return CarNeed(
        car_id=car_id,
        energy_needed_kwh=max(0.0, energy_kwh),
        deadline=deadline,
        max_kw=max_kw,
        min_kw=min_kw,
        efficiency=efficiency,
        phases=phases,
        asap=asap,
    )


def three_phase_kw(amps: float, phases: int, voltage: float = 230.0) -> float:
    """Charging power from current per phase."""
    return amps * phases * voltage / 1000
