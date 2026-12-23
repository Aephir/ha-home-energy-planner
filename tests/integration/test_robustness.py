"""Unavailable inputs, late echoes, restarts and other things that go wrong."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any
from unittest.mock import patch

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.home_energy_planner.const import DOMAIN, MODE_NOW, MODE_SMART
from custom_components.home_energy_planner.control import Controller

from .conftest import (
    AUTOPILOT,
    BATTERY_SELECT,
    CAR_AMPS,
    CAR_CHARGE_SWITCH,
    CAR_PLUGGED,
    CHARGER_STATE,
    CHARGER_SWITCH,
    PHASES,
    PRICE,
    set_charger,
    set_phases,
)
from .test_control import answer, coordinator_of, plug_in_family_car, refresh, tags, turn


async def test_unavailable_charger_keeps_the_car(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    entry = await setup_entry()
    controller = coordinator_of(entry).controller
    await plug_in_family_car(hass, entry)
    assert controller.assignments() == {"charger1": "car1"}
    hass.states.async_set(CHARGER_STATE, "unavailable")
    await refresh(hass, entry)
    assert controller.assignments() == {"charger1": "car1"}
    set_charger(hass, "disconnected")
    await refresh(hass, entry)
    assert controller.assignments() == {}


async def test_session_end_is_not_manual(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    entry = await setup_entry()
    controller = coordinator_of(entry).controller
    await plug_in_family_car(hass, entry)
    await turn(hass, CHARGER_SWITCH, True)
    await answer(hass, entry, "override_charger1", "auto")
    # The car is full: the charger stops charging, then its switch goes off.
    set_charger(hass, "connected")
    await turn(hass, CHARGER_SWITCH, False)
    assert not controller.override_active("charger1", dt_util.utcnow())


async def test_late_echo_of_our_command_is_not_manual(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    entry = await setup_entry()
    coordinator = coordinator_of(entry)
    await plug_in_family_car(hass, entry)
    charger = coordinator.chargers["charger1"]
    charger.requested = True
    charger.last_switch = dt_util.utcnow()
    # The switch reports "on" without our context, as a cloud charger does.
    await turn(hass, CHARGER_SWITCH, True)
    assert not coordinator.controller.override_active("charger1", dt_util.utcnow())


async def test_late_battery_echo_is_not_manual(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry()
    coordinator = coordinator_of(entry)
    await turn(hass, "switch.energy_automatic_control", True)
    controller = coordinator.controller
    battery = coordinator.battery
    assert battery is not None
    current = battery.current_intent()
    asked = next(i for i in battery.intents if i is not current)
    controller._battery_desired = asked
    controller._battery_switch = dt_util.utcnow()
    notify_calls.clear()
    # The battery reports the mode we asked for, without our context.
    hass.states.async_set(BATTERY_SELECT, battery.options[asked])
    await hass.async_block_till_done()
    assert coordinator.state.battery_manual_until is None
    assert not any("battery_override" in t for t in tags(notify_calls))


async def test_override_survives_restart(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    entry = await setup_entry()
    coordinator = coordinator_of(entry)
    await plug_in_family_car(hass, entry)
    await turn(hass, CHARGER_SWITCH, True)
    assert coordinator.state.car("car1").manual_until == ""
    # A new controller, as after a restart: the stored override comes back.
    coordinator.controller = Controller(coordinator)
    await refresh(hass, entry)
    assert coordinator.controller.override_active("charger1", dt_util.utcnow())
    assert hass.states.get(CHARGER_SWITCH).state == "on"  # type: ignore[union-attr]


async def test_stale_override_is_forgotten(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    entry = await setup_entry()
    coordinator = coordinator_of(entry)
    coordinator.state.car("car1").manual_until = ""
    await refresh(hass, entry)  # the car is not plugged in
    assert coordinator.state.car("car1").manual_until is None


async def test_charge_now_ends_with_the_session(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    entry = await setup_entry()
    coordinator = coordinator_of(entry)
    await turn(hass, "switch.energy_automatic_control", True)
    await plug_in_family_car(hass, entry)
    coordinator.state.car("car1").mode = MODE_NOW
    coordinator.request_replan()
    await refresh(hass, entry)
    assert hass.states.get(CHARGER_SWITCH).state == "on"  # type: ignore[union-attr]
    plan = coordinator.plan
    assert plan is not None
    first = plan.slot_at(dt_util.utcnow())
    assert first is not None
    assert first.car_kw.get("car1")  # planned in the earliest slots, not the cheapest
    set_charger(hass, "disconnected")
    hass.states.async_set(CAR_PLUGGED, "off")
    await refresh(hass, entry)
    assert coordinator.state.car("car1").mode == MODE_SMART


async def test_unknown_car_choices(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry(options={"identify_minutes": 0})
    coordinator = coordinator_of(entry)
    await turn(hass, "switch.energy_automatic_control", True)
    set_charger(hass, "connected")
    await refresh(hass, entry)
    await refresh(hass, entry)
    asked = [c for c in notify_calls if "identify_charger1" in str(c.data["data"]["tag"])]
    assert asked
    titles = [a["title"] for a in asked[-1].data["data"]["actions"]]
    assert "Cheapest 2 h" in titles
    assert "Cheapest 5 h" in titles

    await answer(hass, entry, "identify_charger1", "hours_2")
    needs, _ = coordinator._car_needs(dt_util.utcnow())
    need = next(n for n in needs if n.car_id == "unknown:charger1")
    assert round(need.energy_needed_kwh / need.efficiency, 1) == round(2 * 11.04, 1)

    await answer(hass, entry, "identify_charger1", "charge_now")
    await refresh(hass, entry)
    assert hass.states.get(CHARGER_SWITCH).state == "on"  # type: ignore[union-attr]


async def test_watchdog_estimates_without_sensors(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry()
    controller = coordinator_of(entry).controller
    for sensor in PHASES:
        hass.states.async_set(sensor, "unavailable")
    now = dt_util.utcnow()
    await controller.async_check_fuse(now)
    assert controller.peak_phase_a is not None  # estimated from the house load
    assert not any("fuse_sensors" in t for t in tags(notify_calls))
    await controller.async_check_fuse(now + timedelta(minutes=3))
    await hass.async_block_till_done()
    assert any("alert_fuse_sensors" in t for t in tags(notify_calls))
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, f"fuse_sensors_{entry.entry_id}") is not None

    set_phases(hass, 5)
    await controller.async_check_fuse(now)
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, f"fuse_sensors_{entry.entry_id}") is None


async def test_failed_throttle_stops_at_the_charger(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry()
    coordinator = coordinator_of(entry)
    await plug_in_family_car(hass, entry)
    await turn(hass, CHARGER_SWITCH, True)
    set_charger(hass, "charging")
    car = coordinator.cars["car1"]
    controller = coordinator.controller
    now = dt_util.utcnow()
    set_phases(hass, 30)
    with patch.object(car, "async_set_amps", side_effect=HomeAssistantError("cloud")):
        await controller.async_check_fuse(now)
        await controller.async_check_fuse(now + timedelta(seconds=5))
    await hass.async_block_till_done()
    assert hass.states.get(CHARGER_SWITCH).state == "off"  # type: ignore[union-attr]
    assert controller.guard.stopped


async def _stop_then_room(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: Any, house_a: float
) -> Any:
    """Charging is stopped by the watchdog, then the house drops to house_a."""
    coordinator = coordinator_of(entry)
    await plug_in_family_car(hass, entry)
    await turn(hass, CHARGER_SWITCH, True)
    set_charger(hass, "charging")
    controller = coordinator.controller
    set_phases(hass, 40)
    await controller.async_check_fuse(dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get(CHARGER_SWITCH).state == "off"  # type: ignore[union-attr]
    set_charger(hass, "connected")
    for minutes in (1, 6):
        freezer.tick(timedelta(minutes=minutes))
        set_phases(hass, house_a)
        await controller.async_check_fuse(dt_util.utcnow())
    await hass.async_block_till_done()
    return controller


async def test_resume_at_full_current_is_automatic(
    hass: HomeAssistant, setup_entry: Callable[..., Any], freezer: Any
) -> None:
    entry = await setup_entry()
    controller = await _stop_then_room(hass, entry, freezer, 5)
    assert hass.states.get(CHARGER_SWITCH).state == "on"  # type: ignore[union-attr]
    assert controller.guard.throttled_amps is None


async def test_resume_at_lower_current_asks_first(
    hass: HomeAssistant,
    setup_entry: Callable[..., Any],
    freezer: Any,
    notify_calls: list[ServiceCall],
) -> None:
    entry = await setup_entry()
    controller = await _stop_then_room(hass, entry, freezer, 10)
    # 25 A limit - 1 A margin - 10 A house: room for 14 A, not the car's 16 A.
    assert hass.states.get(CHARGER_SWITCH).state == "off"  # type: ignore[union-attr]
    offers = [c for c in notify_calls if "fuse_resume" in str(c.data["data"]["tag"])]
    assert len(offers) == 1
    assert "14 A" in offers[0].data["message"]
    await controller.async_check_fuse(dt_util.utcnow())  # asked only once
    assert len([c for c in notify_calls if "fuse_resume" in str(c.data["data"]["tag"])]) == 1

    await answer(hass, entry, "fuse_resume", "start")
    assert hass.states.get(CHARGER_SWITCH).state == "on"  # type: ignore[union-attr]
    assert float(hass.states.get(CAR_AMPS).state) == 14  # type: ignore[union-attr]
    assert controller.guard.throttled_amps == 14


async def test_resume_offer_wait_keeps_charging_off(
    hass: HomeAssistant, setup_entry: Callable[..., Any], freezer: Any
) -> None:
    entry = await setup_entry()
    controller = await _stop_then_room(hass, entry, freezer, 10)
    await answer(hass, entry, "fuse_resume", "wait")
    freezer.tick(timedelta(minutes=20))
    set_phases(hass, 10)
    await refresh(hass, entry)
    assert hass.states.get(CHARGER_SWITCH).state == "off"  # type: ignore[union-attr]
    # Full room later: resumes on its own.
    set_phases(hass, 5)
    await controller.async_check_fuse(dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get(CHARGER_SWITCH).state == "on"  # type: ignore[union-attr]


async def test_unanswered_resume_offer_starts_lower(
    hass: HomeAssistant, setup_entry: Callable[..., Any], freezer: Any
) -> None:
    entry = await setup_entry()
    controller = await _stop_then_room(hass, entry, freezer, 10)
    freezer.tick(timedelta(minutes=16))
    set_phases(hass, 10)
    await controller.async_execute(dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get(CHARGER_SWITCH).state == "on"  # type: ignore[union-attr]
    assert float(hass.states.get(CAR_AMPS).state) == 14  # type: ignore[union-attr]


async def test_failed_charger_stop_stops_from_the_car(
    hass: HomeAssistant,
    setup_entry: Callable[..., Any],
    freezer: Any,
    notify_calls: list[ServiceCall],
) -> None:
    entry = await setup_entry()
    coordinator = coordinator_of(entry)
    await plug_in_family_car(hass, entry)
    await turn(hass, CHARGER_SWITCH, True)
    set_charger(hass, "charging")
    controller = coordinator.controller
    charger = coordinator.chargers["charger1"]
    set_phases(hass, 40)
    with patch.object(charger, "async_set", side_effect=HomeAssistantError("offline")):
        await controller.async_check_fuse(dt_util.utcnow())
        await hass.async_block_till_done()
    assert hass.states.get(CAR_CHARGE_SWITCH).state == "off"  # type: ignore[union-attr]
    titles = [c.data.get("title") for c in notify_calls]
    assert "Car charging stopped" in titles
    assert "Could not stop car charging" not in titles

    set_charger(hass, "connected")
    for minutes in (1, 6):
        freezer.tick(timedelta(minutes=minutes))
        set_phases(hass, 5)
        await controller.async_check_fuse(dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get(CAR_CHARGE_SWITCH).state == "on"  # type: ignore[union-attr]


async def test_reload_keeps_the_battery(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry()
    await turn(hass, "switch.energy_automatic_control", True)
    assert hass.states.get(AUTOPILOT).state == "off"  # type: ignore[union-attr]
    notify_calls.clear()
    hass.config_entries.async_update_entry(entry, options={**entry.options, "sell_fee": 0.02})
    await hass.async_block_till_done()
    assert hass.states.get(AUTOPILOT).state == "off"  # type: ignore[union-attr]
    assert not any("takeover" in t for t in tags(notify_calls))


async def test_shutdown_hands_back_quietly(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry()
    coordinator = coordinator_of(entry)
    await turn(hass, "switch.energy_automatic_control", True)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert hass.states.get(BATTERY_SELECT).state == "Automatic"  # type: ignore[union-attr]
    assert hass.states.get(AUTOPILOT).state == "on"  # type: ignore[union-attr]
    assert coordinator.state.quiet_takeover
    notify_calls.clear()
    await refresh(hass, entry)  # running again: take over without a notification
    assert hass.states.get(AUTOPILOT).state == "off"  # type: ignore[union-attr]
    assert not any("takeover" in t for t in tags(notify_calls))


async def test_no_prices_hands_back_and_charges(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    entry = await setup_entry()
    coordinator = coordinator_of(entry)
    await turn(hass, "switch.energy_automatic_control", True)
    await plug_in_family_car(hass, entry)
    coordinator.plan = None
    hass.states.async_set(PRICE, "unavailable")
    coordinator.request_replan()
    await refresh(hass, entry)
    assert coordinator.plan is None
    assert hass.states.get(BATTERY_SELECT).state == "Automatic"  # type: ignore[union-attr]
    assert hass.states.get(AUTOPILOT).state == "on"  # type: ignore[union-attr]
    assert hass.states.get(CHARGER_SWITCH).state == "on"  # type: ignore[union-attr]


async def test_health_reports_missing_inputs(
    hass: HomeAssistant,
    setup_entry: Callable[..., Any],
    notify_calls: list[ServiceCall],
    freezer: Any,
) -> None:
    entry = await setup_entry()
    hass.states.async_set("sensor.battery_level", "unavailable")
    await refresh(hass, entry)
    assert not any("alert_health" in t for t in tags(notify_calls))
    freezer.tick(timedelta(minutes=11))
    hass.states.async_set("sensor.battery_level", "unavailable")
    set_phases(hass, 5)
    await refresh(hass, entry)
    sent = [c for c in notify_calls if "alert_health" in str(c.data["data"]["tag"])]
    assert sent
    assert "planning without the battery" in sent[-1].data["message"]
    assert sent[-1].data["data"]["push"] == {"interruption-level": "time-sensitive"}
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"inputs_unavailable_{entry.entry_id}")
    assert issue is not None

    hass.states.async_set("sensor.battery_level", "50")
    await refresh(hass, entry)
    assert (
        ir.async_get(hass).async_get_issue(DOMAIN, f"inputs_unavailable_{entry.entry_id}") is None
    )
    assert notify_calls[-1].data["message"] == "clear_notification"


async def test_charger_switch_failure_is_logged(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    entry = await setup_entry()
    coordinator = coordinator_of(entry)
    await turn(hass, "switch.energy_automatic_control", True)
    await plug_in_family_car(hass, entry)
    coordinator.state.car("car1").mode = MODE_NOW
    charger = coordinator.chargers["charger1"]
    with patch.object(charger, "async_set", side_effect=HomeAssistantError("cloud")):
        await refresh(hass, entry)
    assert hass.states.get(CHARGER_SWITCH).state == "off"  # type: ignore[union-attr]
