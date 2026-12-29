"""Tests for load model, context, cars and solar."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest

from custom_components.home_energy_planner.planner.cars import (
    need_from_energy,
    need_from_soc,
    next_departure,
    three_phase_kw,
)
from custom_components.home_energy_planner.planner.context import (
    AwayHint,
    HouseholdState,
    PresenceHistory,
    day_kind,
    expected_home,
    slot_context,
)
from custom_components.home_energy_planner.planner.load_forecast import (
    DEFAULT_LOAD_KW,
    DayKind,
    LoadContext,
    LoadModel,
    Occupancy,
    slot_of_day,
)
from custom_components.home_energy_planner.planner.models import BatterySpec, SiteSpec
from custom_components.home_energy_planner.planner.solar import SolarCorrector, sky_of
from custom_components.home_energy_planner.planner.sun import sun_position

MON = datetime(2026, 12, 7, 8, 0, tzinfo=UTC)
HOME = LoadContext(DayKind.WORKDAY, Occupancy.HOME)


def test_load_model_learns_and_falls_back() -> None:
    model = LoadModel()
    assert model.estimate(MON, HOME) == (DEFAULT_LOAD_KW, DEFAULT_LOAD_KW * 1.5)
    for value in (1.0, 2.0, 1.0, 2.0, 1.5, 1.5):
        model.update(MON, value, HOME)
    model.update(MON, -5, HOME)
    mean, high = model.estimate(MON, HOME)
    assert 1.2 < mean < 1.8
    assert high >= mean
    away_mean, _ = model.estimate(MON, LoadContext(DayKind.WORKDAY, Occupancy.AWAY))
    assert away_mean == pytest.approx(mean * 0.6)
    off_mean, _ = model.estimate(MON, LoadContext(DayKind.OFF, Occupancy.HOME))
    assert off_mean == pytest.approx(mean)
    other_slot = MON + timedelta(hours=3)
    assert model.estimate(other_slot, HOME)[0] == pytest.approx(mean)
    expected, upper = model.forecast([MON, other_slot], [HOME, HOME])
    assert len(expected) == len(upper) == 2
    assert model.samples == 6


def test_load_model_nearby_and_roundtrip() -> None:
    model = LoadModel()
    guests = LoadContext(DayKind.OFF, Occupancy.GUESTS)
    for _ in range(5):
        model.update(MON, 3.0, guests)
    assert model.estimate(MON, HOME)[0] == pytest.approx(3.0)
    restored = LoadModel.from_dict(model.as_dict())
    assert restored.estimate(MON, guests)[0] == pytest.approx(3.0)
    assert LoadModel.from_dict({"version": 99}).samples == 0
    assert LoadModel.from_dict(None).samples == 0
    broken = LoadModel.from_dict({"version": 1, "buckets": {"a": [1, 2], "b": [1, 1, 5]}})
    assert broken.samples == 5


def test_slot_of_day() -> None:
    assert slot_of_day(datetime(2026, 1, 1, 23, 59)) == 95


def test_context_rules() -> None:
    now = MON
    hint = AwayHint(now + timedelta(hours=5), now + timedelta(hours=10), frozenset({"kid"}))
    state = HouseholdState(
        now, {"adult": True, "kid": True}, hints=[hint], holidays={date(2026, 12, 25)}
    )
    assert expected_home(state, now + timedelta(hours=6)) == {"adult"}
    assert expected_home(state, now + timedelta(hours=1)) == {"adult", "kid"}
    assert slot_context(state, now).occupancy is Occupancy.HOME
    away = HouseholdState(now, {"adult": False})
    assert slot_context(away, now).occupancy is Occupancy.AWAY
    vacation = HouseholdState(now, {"adult": True}, vacation=True)
    later = slot_context(vacation, now + timedelta(hours=5))
    assert (later.day, later.occupancy) == (DayKind.OFF, Occupancy.HOME)
    unknown = HouseholdState(now, {}, vacation=True)
    assert slot_context(unknown, now + timedelta(hours=5)).occupancy is Occupancy.AWAY
    guests = HouseholdState(now, {"adult": True}, guests_now=True)
    assert slot_context(guests, now).occupancy is Occupancy.GUESTS
    assert slot_context(guests, now + timedelta(hours=5)).occupancy is Occupancy.HOME
    assert slot_context(HouseholdState(now, {}, guest_mode=True), now).occupancy is Occupancy.GUESTS
    assert day_kind(datetime(2026, 12, 25, 10), state.holidays) is DayKind.OFF
    assert day_kind(datetime(2026, 12, 12, 10), ()) is DayKind.OFF
    assert day_kind(MON, ()) is DayKind.WORKDAY


def test_car_needs() -> None:
    need = need_from_soc("c", 40, 75, 80, 90, None, 11, 1.0)
    assert need.energy_needed_kwh == pytest.approx(30)
    assert need.extra_kwh == pytest.approx(7.5)
    over = need_from_soc("c", 95, 75, 80, 90, None, 11, None)
    assert over.energy_needed_kwh == 0
    assert over.extra_kwh == 0
    assert need_from_energy("m", -3, None, 7).energy_needed_kwh == 0
    assert three_phase_kw(16, 3) == pytest.approx(11.04)


def test_next_departure() -> None:
    now = datetime(2026, 12, 7, 8, 0, tzinfo=UTC)
    assert next_departure(now, time(7, 0)) == datetime(2026, 12, 8, 7, 0, tzinfo=UTC)
    assert next_departure(now, time(9, 0)) == datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
    override = now + timedelta(hours=1)
    assert next_departure(now, time(7, 0), override) == override
    assert next_departure(now, time(9, 0), now - timedelta(hours=1)).hour == 9


def test_specs() -> None:
    assert SiteSpec(phases=3, fuse_a=25, fuse_margin=1).max_import_kw == pytest.approx(17.25)
    battery = BatterySpec(capacity_kwh=32.2, min_soc=0.15, max_soc=0.9)
    assert battery.min_kwh == pytest.approx(4.83)
    assert battery.max_kwh == pytest.approx(28.98)


def test_solar_corrector_learns_per_patch_of_sky() -> None:
    corrector = SolarCorrector()
    low_south = (9.0, 175.0)
    for _ in range(3):
        corrector.update(low_south, "clear", 1.0, 0.2)
    assert corrector.factor(low_south, "clear") == 1.0
    corrector.update(low_south, "clear", 1.0, 0.2)
    corrector.update(low_south, "clear", 0.01, 1.0)  # too little forecast to judge
    corrector.update(low_south, "clear", 1.0, -1)  # sensor glitch
    corrector.update((-2.0, 175.0), "clear", 1.0, 0.0)  # sun below the horizon
    assert corrector.factor(low_south, "clear") == pytest.approx(0.2)
    # Cloudy hours and high sun are learned apart.
    assert corrector.factor(low_south, "cloudy") == 1.0
    assert corrector.factor((40.0, 175.0), "clear") == 1.0
    # A neighbouring patch borrows until it has its own observations.
    assert corrector.factor((11.0, 185.0), "clear") == pytest.approx(0.2)
    # Unknown sky pools clear and cloudy.
    for _ in range(4):
        corrector.update(low_south, "cloudy", 1.0, 1.0)
    assert corrector.factor(low_south, None) == pytest.approx(0.6)
    assert corrector.apply([low_south, (40.0, 175.0)], ["clear", "clear"], [2.0, 2.0]) == [
        pytest.approx(0.4),
        2.0,
    ]
    restored = SolarCorrector.from_dict(corrector.as_dict())
    assert restored.factor(low_south, "clear") == pytest.approx(0.2)
    assert restored.table()[0]["sky"] == "clear"
    assert (
        SolarCorrector.from_dict({"version": 1, "ratios": {"12": [0.5, 9]}}).factor(
            low_south, "clear"
        )
        == 1.0
    )
    assert (
        SolarCorrector.from_dict({"version": 2, "cells": {"x": [1, 1]}}).factor(low_south, None)
        == 1.0
    )


def test_solar_corrector_keeps_adapting() -> None:
    corrector = SolarCorrector()
    sun = (20.0, 180.0)
    for _ in range(100):
        corrector.update(sun, "clear", 1.0, 0.5)
    for _ in range(10):
        corrector.update(sun, "clear", 1.0, 1.0)  # trees trimmed
    assert corrector.factor(sun, "clear") > 0.8


def test_sky_of() -> None:
    assert sky_of(None) is None
    assert sky_of(10) == "clear"
    assert sky_of(80) == "cloudy"


def test_sun_position() -> None:
    # June solstice, noon UTC on the equator at Greenwich: sun high, to the north.
    elevation, azimuth = sun_position(datetime(2026, 6, 21, 12, 0, tzinfo=UTC), 0.0, 0.0)
    assert elevation == pytest.approx(66.5, abs=0.5)
    assert azimuth == pytest.approx(0.0, abs=3) or azimuth == pytest.approx(360.0, abs=3)
    # March equinox at Greenwich: noon height is 90 minus the latitude, due south.
    elevation, azimuth = sun_position(datetime(2026, 3, 20, 12, 7, tzinfo=UTC), 51.5, 0.0)
    assert elevation == pytest.approx(38.5, abs=0.7)
    assert azimuth == pytest.approx(180.0, abs=2)
    # Morning sun is in the east and low; midnight sun is below the horizon.
    elevation, azimuth = sun_position(datetime(2026, 3, 20, 7, 0, tzinfo=UTC), 51.5, 0.0)
    assert 0 < elevation < 15
    assert 90 < azimuth < 120
    assert sun_position(datetime(2026, 12, 21, 0, 0, tzinfo=UTC), 51.5, 0.0)[0] < -40


def test_general_history_is_only_a_fallback() -> None:
    model = LoadModel()
    for _ in range(5):
        model.update_general(MON, 2.0, DayKind.WORKDAY)
    assert model.estimate(MON, HOME) == pytest.approx((2.0, model.estimate(MON, HOME)[1]))
    away = LoadContext(DayKind.WORKDAY, Occupancy.AWAY)
    assert model.estimate(MON, away)[0] == pytest.approx(2.0 * 0.6)
    for _ in range(5):
        model.update(MON, 1.0, HOME)
    assert model.estimate(MON, HOME)[0] == pytest.approx(1.0)
    assert "workday|general|32" in model.as_dict()["buckets"]


def test_presence_history_labels_the_past() -> None:
    day1 = datetime(2026, 11, 1, tzinfo=UTC)
    recorded = day1 + timedelta(days=20)
    presence = PresenceHistory(
        changes={
            "person.a": [(recorded, True), (recorded + timedelta(hours=5), False)],
            "person.b": [(recorded, False)],
        },
        guests=[(recorded + timedelta(hours=1), True), (recorded + timedelta(hours=2), False)],
        hints=[AwayHint(day1, day1 + timedelta(days=2), frozenset({"person.a", "person.b"}))],
    )
    assert presence.known_from == recorded
    assert presence.occupancy(recorded + timedelta(minutes=30)) is Occupancy.HOME
    assert presence.occupancy(recorded + timedelta(hours=1, minutes=30)) is Occupancy.GUESTS
    assert presence.occupancy(recorded + timedelta(hours=6)) is Occupancy.AWAY
    # Before the recorder's history: a trip of everyone means away, else unknown.
    assert presence.occupancy(day1 + timedelta(hours=12)) is Occupancy.AWAY
    assert presence.occupancy(day1 + timedelta(days=5)) is None
    partial = PresenceHistory(
        changes={"person.a": [], "person.b": []},
        hints=[AwayHint(day1, day1 + timedelta(days=2), frozenset({"person.a"}))],
    )
    assert partial.known_from is None
    assert partial.occupancy(day1 + timedelta(hours=12)) is None
    assert PresenceHistory(changes={}).occupancy(day1) is None
