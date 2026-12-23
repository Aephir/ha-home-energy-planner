"""Tests for when a car is expected home."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.home_energy_planner.planner.arrival import expected_arrival, straight_km

TZ = ZoneInfo("Europe/Copenhagen")
NOON = datetime(2026, 12, 7, 12, 0, tzinfo=TZ)
COMMON = {
    "soc": 60.0,
    "capacity_kwh": 75.0,
    "consumption_kwh_km": 0.18,
    "usual_arrival": time(17),
    "far_km": 150.0,
}


def test_home_but_not_plugged_in_is_expected_now() -> None:
    arrival = expected_arrival(NOON, home=True, road_km=0.0, **COMMON)
    assert arrival is not None
    assert arrival.at == NOON
    assert arrival.home_now
    assert arrival.soc == 60.0


def test_nearby_car_comes_home_at_the_usual_time() -> None:
    arrival = expected_arrival(NOON, home=False, road_km=25.0, **COMMON)
    assert arrival is not None
    assert arrival.at == NOON.replace(hour=17)
    assert arrival.soc == pytest.approx(60 - 25 * 0.18 / 75 * 100)


def test_late_car_comes_home_after_the_drive() -> None:
    evening = NOON.replace(hour=20)
    arrival = expected_arrival(evening, home=False, road_km=70.0, **COMMON)
    assert arrival is not None
    assert arrival.at == evening + timedelta(hours=1)


def test_unknown_position_still_expected_today() -> None:
    arrival = expected_arrival(NOON, home=None, road_km=None, **COMMON)
    assert arrival is not None
    assert arrival.at == NOON.replace(hour=17)
    assert arrival.soc == 60.0


def test_far_away_car_is_not_expected() -> None:
    assert expected_arrival(NOON, home=False, road_km=400.0, **COMMON) is None


def test_calendar_says_when_the_household_is_back() -> None:
    back = NOON + timedelta(days=2)
    arrival = expected_arrival(NOON, home=False, road_km=200.0, away_until=back, **COMMON)
    assert arrival is not None
    assert arrival.at == back
    assert arrival.soc == pytest.approx(60 - 200 * 0.18 / 75 * 100)


def test_arrival_level_never_below_zero() -> None:
    arrival = expected_arrival(
        NOON,
        home=False,
        road_km=400.0,
        away_until=NOON + timedelta(hours=8),
        **{**COMMON, "soc": 10.0},
    )
    assert arrival is not None
    assert arrival.soc == 0.0


def test_straight_km() -> None:
    # One degree of latitude is about 111 km.
    assert straight_km(55.0, 12.0, 56.0, 12.0) == pytest.approx(111.2, abs=0.5)
