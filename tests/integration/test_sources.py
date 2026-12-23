"""Calendars, solar inputs and the history seed."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant, State, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_mock_service

from custom_components.home_energy_planner.coordinator import HepCoordinator
from custom_components.home_energy_planner.planner.context import PresenceHistory
from custom_components.home_energy_planner.planner.load_forecast import Occupancy
from custom_components.home_energy_planner.sources import (
    AwayCalendar,
    SourceCache,
    async_history_load,
    async_past_presence,
    async_refresh_sources,
    trip_words,
)

from .conftest import ENTRY_DATA

AWAY = "calendar.trips"
HOLIDAYS = "calendar.holidays"
SOLCAST = ["sensor.solcast_today", "sensor.solcast_tomorrow"]


def _events() -> dict[str, Any]:
    now = dt_util.utcnow()
    today = dt_util.now().date()
    return {
        AWAY: {
            "events": [
                {
                    "summary": "Trip to the coast",
                    "start": (now - timedelta(hours=1)).isoformat(),
                    "end": (now + timedelta(days=2)).isoformat(),
                },
                {"summary": "Dentist", "start": now.isoformat(), "end": now.isoformat()},
                "not an event",
            ]
        },
        HOLIDAYS: {
            "events": [
                {
                    "summary": "Holiday",
                    "start": today.isoformat(),
                    "end": (today + timedelta(days=1)).isoformat(),
                }
            ]
        },
    }


async def test_calendars(hass: HomeAssistant, setup_entry: Callable[..., Any]) -> None:
    async_mock_service(
        hass,
        "calendar",
        "get_events",
        response=_events(),
        supports_response=SupportsResponse.ONLY,
    )
    hass.states.async_set("person.a", "not_home")
    hass.states.async_set("person.b", "home")
    hass.states.async_set("input_boolean.guests", "on")
    data = {
        **ENTRY_DATA,
        "persons": ["person.a", "person.b"],
        "guests_entity": "input_boolean.guests",
        "holiday_calendar": HOLIDAYS,
    }
    subentries = [
        ConfigSubentryData(
            data={"calendar": AWAY, "persons": ["person.a"], "keywords": "trip, travel"},
            subentry_id="trips",
            subentry_type="away_calendar",
            title="Trips",
            unique_id=None,
        ),
    ]
    entry = await setup_entry(data=data, subentries=subentries)
    coordinator: HepCoordinator = entry.runtime_data
    assert len(coordinator.sources.hints) == 1
    assert dt_util.now().date() in coordinator.sources.holidays
    assert coordinator.plan is not None
    assert coordinator.describe()


async def test_solcast_forecast_sensors(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    start = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
    rows = [
        {
            "period_start": start + timedelta(minutes=30 * i),
            "pv_estimate": 2.0,
            "pv_estimate10": 1.0,
            "pv_estimate90": 3.0,
        }
        for i in range(80)
    ]
    hass.states.async_set(SOLCAST[0], "10", {"detailedForecast": rows[:40]})
    hass.states.async_set(SOLCAST[1], "10", {"detailedForecast": rows[40:]})
    hass.states.async_set("sensor.pv_power", "1500", {"unit_of_measurement": "W"})
    data = {
        **ENTRY_DATA,
        "solar_forecast_sensors": SOLCAST,
        "solar_forecast_field": "pv_estimate10",
        "pv_power_sensor": "sensor.pv_power",
    }
    entry = await setup_entry(data=data)
    coordinator: HepCoordinator = entry.runtime_data
    assert coordinator.plan is not None
    assert coordinator.plan.slots[0].pv_kw > 0


async def test_source_errors(hass: HomeAssistant) -> None:
    async_mock_service(
        hass,
        "calendar",
        "get_events",
        raise_exception=HomeAssistantError("down"),
        supports_response=SupportsResponse.ONLY,
    )
    cache = await async_refresh_sources(hass, SourceCache(), [], HOLIDAYS)
    assert cache.holidays == set()
    again = await async_refresh_sources(hass, cache, [], HOLIDAYS)
    assert again is cache


async def test_history_load(hass: HomeAssistant) -> None:
    hour = dt_util.utcnow().replace(minute=0, second=0, microsecond=0).timestamp()
    rows = {
        "sensor.a": [{"start": hour, "mean": 1.0}, {"start": hour + 3600, "mean": None}],
        "sensor.b": [{"start": hour, "mean": 0.5}],
    }
    instance = MagicMock()
    instance.async_add_executor_job = AsyncMock(return_value=rows)
    with patch("homeassistant.helpers.recorder.get_instance", return_value=instance):
        result = await async_history_load(hass, ["sensor.a", "sensor.b"], 7, None)
    assert len(result) == 1
    assert result[0][1] == 1.5
    instance.async_add_executor_job = AsyncMock(side_effect=HomeAssistantError("no db"))
    with patch("homeassistant.helpers.recorder.get_instance", return_value=instance):
        assert await async_history_load(hass, ["sensor.a"], 7, None) == []
    assert await async_history_load(hass, [], 7, None) == []


async def test_bootstrap_seeds_load_model(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    start = dt_util.start_of_local_day() - timedelta(days=3)
    rows = [(start + timedelta(hours=h), 1.2) for h in range(72)] + [(start, 50.0)]
    with patch(
        "custom_components.home_energy_planner.coordinator.async_history_load",
        return_value=rows,
    ):
        entry = await setup_entry(
            options={"bootstrap_sensors": ["sensor.house_power"], "bootstrap_end": "2026-12-01"}
        )
        await hass.async_block_till_done()
    coordinator: HepCoordinator = entry.runtime_data
    assert coordinator.state.bootstrapped
    assert coordinator.load_model.samples > 0


async def test_past_presence(hass: HomeAssistant) -> None:
    start = dt_util.utcnow() - timedelta(days=10)
    seen = start + timedelta(days=8)
    states = {
        "person.a": [
            State("person.a", "home", last_changed=seen),
            State("person.a", "home", last_changed=seen + timedelta(hours=1)),
            State("person.a", "not_home", last_changed=seen + timedelta(hours=2)),
        ],
        "input_boolean.guests": [State("input_boolean.guests", "off", last_changed=seen)],
    }
    async_mock_service(
        hass,
        "calendar",
        "get_events",
        response=_events(),
        supports_response=SupportsResponse.ONLY,
    )
    instance = MagicMock()
    instance.async_add_executor_job = AsyncMock(return_value=states)
    away = AwayCalendar(AWAY, frozenset({"person.a"}), ("trip",))
    with patch("homeassistant.helpers.recorder.get_instance", return_value=instance):
        presence, holidays = await async_past_presence(
            hass, ["person.a"], "input_boolean.guests", [away], HOLIDAYS, start, dt_util.utcnow()
        )
    assert presence.changes["person.a"] == [
        (seen, True),
        (seen + timedelta(hours=2), False),
    ]
    assert presence.occupancy(seen + timedelta(minutes=30)) is Occupancy.HOME
    assert len(presence.hints) == 1
    assert holidays

    instance.async_add_executor_job = AsyncMock(side_effect=HomeAssistantError("no db"))
    with patch("homeassistant.helpers.recorder.get_instance", return_value=instance):
        presence, _ = await async_past_presence(
            hass, ["person.a"], None, [], None, start, dt_util.utcnow()
        )
    assert presence.changes == {"person.a": []}


async def test_bootstrap_labels_known_occupancy(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    start = dt_util.start_of_local_day() - timedelta(days=3)
    rows = [(start + timedelta(hours=h), 1.0) for h in range(72)]
    presence = PresenceHistory(
        changes={"person.a": [(start + timedelta(days=2), True)]},
    )
    with (
        patch(
            "custom_components.home_energy_planner.coordinator.async_history_load",
            return_value=rows,
        ),
        patch(
            "custom_components.home_energy_planner.coordinator.async_past_presence",
            return_value=(presence, set()),
        ),
    ):
        entry = await setup_entry(
            data={**ENTRY_DATA, "persons": ["person.a"]},
            options={"bootstrap_sensors": ["sensor.house_power"]},
        )
        await hass.async_block_till_done()
    coordinator: HepCoordinator = entry.runtime_data
    keys = coordinator.load_model.as_dict()["buckets"]
    assert any("|general|" in key for key in keys)
    assert any("|home|" in key for key in keys)


def test_trip_words_from_tags_or_text() -> None:
    assert trip_words(["Trip", " travel ,#away", ""]) == ["Trip", "travel", "#away"]
    assert trip_words("trip, travel") == ["trip", "travel"]
    assert trip_words(None) == []
