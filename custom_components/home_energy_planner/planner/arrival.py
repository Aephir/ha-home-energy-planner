"""When a car that is not plugged in is expected at its charger, and how full.

Planning a car only once it is plugged in comes too late: the battery would
already have used the cheap hours the car needs, and a car coming back empty
from a long trip needs many of them. So a car with a known location is planned
ahead:

- at home but not plugged in: expected now;
- away, while a calendar says the household is away: expected when that ends;
- further away than the "far" distance: not expected until it comes closer;
- otherwise: expected home today, at the usual arrival time or after the drive
  home, whichever is later.

On arrival it has its current level minus the drive home.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
import math

ROAD_FACTOR = 1.3
"""Road distance per straight-line distance."""

DRIVE_KMH = 70.0
EARTH_KM = 6371.0


def straight_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in km."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_KM * math.asin(math.sqrt(min(1.0, a)))


FLIGHT_KMH = 800.0
FLIGHT_EXTRA_HOURS = 3.0
"""Getting to and from airports."""


def fastest_return(km: float) -> timedelta:
    """The least time to get home from ``km`` away in a straight line, by road or by air."""
    drive = km * ROAD_FACTOR / DRIVE_KMH
    return timedelta(hours=min(drive, km / FLIGHT_KMH + FLIGHT_EXTRA_HOURS))


@dataclass(frozen=True, slots=True)
class Arrival:
    """An expected plug-in."""

    at: datetime
    soc: float | None
    home_now: bool
    """The car is at home already, just not plugged in."""


def expected_arrival(
    now: datetime,
    *,
    home: bool | None,
    road_km: float | None,
    soc: float | None,
    capacity_kwh: float,
    consumption_kwh_km: float,
    usual_arrival: time,
    far_km: float,
    away_until: datetime | None = None,
) -> Arrival | None:
    """Expected plug-in of a car that is not plugged in, or ``None``.

    ``now`` is local time. ``road_km`` is the road distance home, ``None`` when
    the car's position is not known. ``away_until`` is when a calendar says the
    household is back, if it says they are away now.
    """
    if home:
        return Arrival(now, soc, home_now=True)
    drive_km = road_km or 0.0
    arrival_soc = soc
    if soc is not None and capacity_kwh > 0:
        arrival_soc = max(0.0, soc - drive_km * consumption_kwh_km / capacity_kwh * 100)
    drive = timedelta(hours=drive_km / DRIVE_KMH)
    if away_until is not None and away_until > now:
        return Arrival(max(away_until, now + drive), arrival_soc, home_now=False)
    if road_km is not None and road_km > far_km:
        return None
    usual = now.replace(
        hour=usual_arrival.hour, minute=usual_arrival.minute, second=0, microsecond=0
    )
    return Arrival(max(usual, now + drive), arrival_soc, home_now=False)
