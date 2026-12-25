"""Trips in the coordinator: calendars, the question about the return, and settings."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_mock_service

from custom_components.home_energy_planner.coordinator import HepCoordinator
from custom_components.home_energy_planner.diagnostics import async_get_config_entry_diagnostics

from .conftest import ENTRY_DATA

PERSONS = ["person.anna", "person.bo", "person.clara"]
ENTITY = "datetime.energy_expected_home"


def _where(hass: HomeAssistant, state: str, north: float) -> None:
    for person in PERSONS:
        hass.states.async_set(
            person,
            state,
            {
                "friendly_name": person.partition(".")[2].title(),
                "latitude": hass.config.latitude + north,
                "longitude": hass.config.longitude,
            },
        )


async def _setup(
    hass: HomeAssistant, setup_entry: Callable[..., Any], events: list[dict[str, Any]]
) -> HepCoordinator:
    async_mock_service(
        hass,
        "calendar",
        "get_events",
        response={"calendar.trips": {"events": events}},
        supports_response=SupportsResponse.ONLY,
    )
    entry = await setup_entry(
        data={**ENTRY_DATA, "persons": PERSONS},
        options={"leads": PERSONS[:2], "name_groups": ["Kids = Clara"]},
        subentries=[
            ConfigSubentryData(
                data={"calendar": "calendar.trips", "places": True},
                subentry_id="trips",
                subentry_type="away_calendar",
                title="Trips",
                unique_id=None,
            ),
            ConfigSubentryData(
                data={"service": "mobile_app_test", "when": "always", "priority": True},
                subentry_id="phone",
                subentry_type="notify_target",
                title="Phone",
                unique_id=None,
            ),
        ],
    )
    coordinator: HepCoordinator = entry.runtime_data
    return coordinator


async def _tick(hass: HomeAssistant, coordinator: HepCoordinator) -> None:
    await coordinator.async_refresh()
    await hass.async_block_till_done()


def _asked(calls: list[Any]) -> list[dict[str, Any]]:
    return [c.data for c in calls if "return_day" in str(c.data["data"].get("tag"))]


async def _press(hass: HomeAssistant, data: dict[str, Any], label: str, text: str = "") -> None:
    action = next(a for a in data["data"]["actions"] if a["title"] == label)
    hass.bus.async_fire(
        "mobile_app_notification_action", {"action": action["action"], "reply_text": text}
    )
    await hass.async_block_till_done()


async def test_trip_in_calendar(hass: HomeAssistant, setup_entry: Callable[..., Any]) -> None:
    calls = async_mock_service(hass, "notify", "mobile_app_test")
    _where(hass, "not_home", 40)
    today = dt_util.now().date()
    coordinator = await _setup(
        hass,
        setup_entry,
        [
            {
                "start": str(today - timedelta(days=2)),
                "end": str(today + timedelta(days=5)),
                "summary": "Kids Costa Rica med A & B",
            },
            {"start": str(today), "end": str(today + timedelta(days=1)), "summary": "Anna dentist"},
        ],
    )
    (hint,) = coordinator.sources.hints
    assert hint.people == frozenset(PERSONS)
    assert hint.end == dt_util.as_local(
        datetime.combine(today + timedelta(days=4), datetime.min.time(), dt_util.now().tzinfo)
    ) + timedelta(hours=7)
    assert not _asked(calls)
    (trip,) = hass.states.get(ENTITY).attributes["trips"]
    assert trip["place"] == "Costa Rica"
    assert trip["people"] == ["Anna", "Bo", "Clara"]


async def test_asks_for_the_return_once(
    hass: HomeAssistant, setup_entry: Callable[..., Any], freezer: FrozenDateTimeFactory
) -> None:
    calls = async_mock_service(hass, "notify", "mobile_app_test")
    _where(hass, "home", 0)
    coordinator = await _setup(hass, setup_entry, [])
    _where(hass, "not_home", 0.5)
    await _tick(hass, coordinator)
    assert not _asked(calls)  # a normal outing
    _where(hass, "not_home", 40)
    await _tick(hass, coordinator)
    await _tick(hass, coordinator)
    (question,) = _asked(calls)
    reply = next(a for a in question["data"]["actions"] if a["title"] == "Another day…")
    assert reply["behavior"] == "textInput"

    await _press(hass, question, "Another day…", "someday")
    assert "could read" in _asked(calls)[-1]["message"]
    await _press(hass, question, "Another day…", "+9")
    at = coordinator.trips.return_at
    assert at is not None
    assert dt_util.as_local(at).date() == dt_util.now().date() + timedelta(days=9)
    assert dt_util.as_local(at).hour == 7
    assert hass.states.get(ENTITY).state != "unknown"
    assert _asked(calls)[-1]["title"] == "Return noted"

    await _press(hass, _asked(calls)[-1], "Change")
    assert coordinator.trips.return_at is None
    await _press(hass, _asked(calls)[-1], "Today")
    today_at = coordinator.trips.return_at
    assert today_at is not None
    assert today_at > dt_util.utcnow() + timedelta(hours=5)  # not before they can be back
    await _press(hass, _asked(calls)[-1], "Change")
    await _press(hass, _asked(calls)[-1], "Tomorrow")
    assert coordinator.trips.return_at is not None

    _where(hass, "home", 0)
    await _tick(hass, coordinator)
    assert coordinator.trips.return_at is None
    assert calls[-1].data["message"] == "clear_notification"


async def test_ask_again_later(
    hass: HomeAssistant, setup_entry: Callable[..., Any], freezer: FrozenDateTimeFactory
) -> None:
    calls = async_mock_service(hass, "notify", "mobile_app_test")
    _where(hass, "not_home", 40)
    coordinator = await _setup(hass, setup_entry, [])
    (question,) = _asked(calls)
    await _press(hass, question, "Ask again in 3 days")
    count = len(_asked(calls))
    freezer.tick(timedelta(days=2))
    await _tick(hass, coordinator)
    assert len(_asked(calls)) == count
    freezer.tick(timedelta(days=1, minutes=1))
    await _tick(hass, coordinator)
    assert len(_asked(calls)) == count + 1


async def test_return_set_by_hand(
    hass: HomeAssistant, setup_entry: Callable[..., Any], freezer: FrozenDateTimeFactory
) -> None:
    calls = async_mock_service(hass, "notify", "mobile_app_test")
    _where(hass, "not_home", 0.5)
    coordinator = await _setup(hass, setup_entry, [])
    when = dt_util.utcnow().replace(microsecond=0) + timedelta(days=2)
    await hass.services.async_call(
        "datetime", "set_value", {"entity_id": ENTITY, "datetime": when}, blocking=True
    )
    assert coordinator.trips.return_at == when
    _where(hass, "not_home", 40)
    freezer.tick(timedelta(days=2, minutes=1))
    await _tick(hass, coordinator)
    assert coordinator.trips.return_at is None
    assert not _asked(calls)  # they may be on their way


async def test_usage_by_people(
    hass: HomeAssistant, setup_entry: Callable[..., Any], freezer: FrozenDateTimeFactory
) -> None:
    _where(hass, "home", 0)
    coordinator = await _setup(hass, setup_entry, [])
    freezer.tick(timedelta(minutes=16))
    await _tick(hass, coordinator)
    assert any("person.anna+person.bo" in key for key in coordinator.state.usage_by_people)
    shown = await async_get_config_entry_diagnostics(hass, coordinator.entry)
    assert "resident 1+resident 2" in next(iter(shown["usage_by_people"]))
    assert "anna" not in str(shown).lower()


async def test_trip_settings(hass: HomeAssistant, setup_entry: Callable[..., Any]) -> None:
    _where(hass, "home", 0)
    coordinator = await _setup(hass, setup_entry, [])
    entry = coordinator.entry
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "trips"}
    )
    values = {"leads": PERSONS[:2], "return_time": "08:00:00", "ask_return_km": 300}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**values, "name_groups": ["Kids = Zoe"]}
    )
    assert result["errors"] == {"name_groups": "invalid_group"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**values, "name_groups": ["Kids = Clara"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["return_time"] == "08:00:00"
