"""Tests for a planner in control that puts the battery in its own mode for a while."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.home_energy_planner.const import (
    CONF_BATTERY_BUSY_STATES,
    CONF_BATTERY_STATUS_SENSOR,
    CONF_BATTERY_STRATEGY,
    CONF_MODE_IDLE,
    DEFAULT_OPTIONS,
    STRATEGY_BATTERY_LEADS,
    STRATEGY_PLANNER,
)
from custom_components.home_energy_planner.planner.models import BatteryIntent

from .conftest import AUTOPILOT, BATTERY_SELECT, BATTERY_SOC, ENTRY_DATA, set_phases
from .test_control import answer, coordinator_of, refresh, tags, turn

STATUS = "sensor.battery_status"
BUSY_DATA = {
    **ENTRY_DATA,
    CONF_BATTERY_STATUS_SENSOR: STATUS,
    CONF_BATTERY_BUSY_STATES: ["Full charge day"],
}


def _state(hass: HomeAssistant, entity_id: str) -> str:
    state = hass.states.get(entity_id)
    assert state is not None
    return state.state


async def _run(
    hass: HomeAssistant, entry: MockConfigEntry, intent: BatteryIntent, minutes: float = 0
) -> None:
    """Execute a plan that asks for one thing in every slot."""
    coordinator = coordinator_of(entry)
    assert coordinator.plan is not None
    for slot in coordinator.plan.slots:
        slot.battery_intent = intent
    await coordinator.controller.async_execute(dt_util.utcnow() + timedelta(minutes=minutes))
    await hass.async_block_till_done()


def test_the_planner_decides_by_default() -> None:
    assert DEFAULT_OPTIONS[CONF_BATTERY_STRATEGY] == STRATEGY_PLANNER


async def test_hold_is_planned_only_where_something_can_hold(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    entry = await setup_entry()
    coordinator = coordinator_of(entry)
    assert BatteryIntent.IDLE in coordinator.battery_spec().intents
    hass.config_entries.async_update_entry(
        entry, options={CONF_BATTERY_STRATEGY: STRATEGY_BATTERY_LEADS}
    )
    await hass.async_block_till_done()
    assert BatteryIntent.IDLE not in coordinator_of(entry).battery_spec().intents


async def test_holding_uses_the_batterys_own_mode(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry()
    await turn(hass, "switch.energy_automatic_control", True)
    await _run(hass, entry, BatteryIntent.GRID_CHARGE, 20)
    assert _state(hass, BATTERY_SELECT) == "Charge now"
    assert _state(hass, AUTOPILOT) == "off"
    notify_calls.clear()

    await _run(hass, entry, BatteryIntent.IDLE, 25)  # too soon after the last switch
    assert _state(hass, BATTERY_SELECT) == "Charge now"
    await _run(hass, entry, BatteryIntent.IDLE, 40)
    assert _state(hass, BATTERY_SELECT) == "Automatic"
    assert _state(hass, AUTOPILOT) == "on"

    await _run(hass, entry, BatteryIntent.SELF_USE, 45)  # too soon: the autopilot stays on
    assert _state(hass, BATTERY_SELECT) == "Automatic"
    assert _state(hass, AUTOPILOT) == "on"
    await _run(hass, entry, BatteryIntent.SELF_USE, 60)
    assert _state(hass, BATTERY_SELECT) == "Use battery now"
    assert _state(hass, AUTOPILOT) == "off"
    assert not any("takeover" in t for t in tags(notify_calls))  # back and forth is not news


async def test_a_real_hold_mode_is_preferred(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    entry = await setup_entry(data={**ENTRY_DATA, CONF_MODE_IDLE: "Sell now"})
    await turn(hass, "switch.energy_automatic_control", True)
    await _run(hass, entry, BatteryIntent.IDLE, 20)
    assert _state(hass, BATTERY_SELECT) == "Sell now"
    assert _state(hass, AUTOPILOT) == "off"


async def test_hand_change_during_a_hold_is_respected(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry()
    await turn(hass, "switch.energy_automatic_control", True)
    await _run(hass, entry, BatteryIntent.IDLE, 20)
    await hass.services.async_call(
        "input_select",
        "select_option",
        {"entity_id": BATTERY_SELECT, "option": "Sell now"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert any("battery_override" in t for t in tags(notify_calls))
    await _run(hass, entry, BatteryIntent.IDLE, 60)
    assert _state(hass, BATTERY_SELECT) == "Sell now"
    await answer(hass, entry, "battery_override", "auto")
    await _run(hass, entry, BatteryIntent.IDLE, 80)
    assert _state(hass, BATTERY_SELECT) == "Automatic"


async def test_watchdog_can_stop_the_battery_during_a_hold(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    entry = await setup_entry()
    controller = coordinator_of(entry).controller
    await turn(hass, "switch.energy_automatic_control", True)
    await _run(hass, entry, BatteryIntent.IDLE, 20)
    assert _state(hass, AUTOPILOT) == "on"
    now = dt_util.utcnow()
    set_phases(hass, 30)
    await controller.async_check_fuse(now)
    await controller.async_check_fuse(now + timedelta(seconds=5))
    await hass.async_block_till_done()
    assert controller.battery_held
    assert _state(hass, BATTERY_SELECT) == "Use battery now"
    assert _state(hass, AUTOPILOT) == "off"
    await _run(hass, entry, BatteryIntent.IDLE, 50)  # still held
    assert _state(hass, BATTERY_SELECT) == "Use battery now"


async def test_turning_control_off_during_a_hold(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry()
    await turn(hass, "switch.energy_automatic_control", True)
    await _run(hass, entry, BatteryIntent.IDLE, 20)
    await turn(hass, "switch.energy_automatic_control", False)
    await refresh(hass, entry)
    assert _state(hass, BATTERY_SELECT) == "Automatic"
    assert _state(hass, AUTOPILOT) == "on"
    notify_calls.clear()
    await turn(hass, "switch.energy_automatic_control", True)
    await _run(hass, entry, BatteryIntent.GRID_CHARGE, 60)
    assert any("takeover" in t for t in tags(notify_calls))


@pytest.mark.parametrize(("level", "gone"), [("60", 250), ("99", 20)])
async def test_the_batterys_own_job_is_not_interrupted(
    hass: HomeAssistant, setup_entry: Callable[..., Any], level: str, gone: int
) -> None:
    entry = await setup_entry(data=BUSY_DATA)
    await turn(hass, "switch.energy_automatic_control", True)
    await _run(hass, entry, BatteryIntent.SELF_USE, 20)
    assert _state(hass, BATTERY_SELECT) == "Use battery now"

    hass.states.async_set(STATUS, "It is a full charge day: charging up. ")
    await _run(hass, entry, BatteryIntent.SELF_USE, 21)  # at once, whatever the switch delay
    assert _state(hass, BATTERY_SELECT) == "Automatic"
    assert _state(hass, AUTOPILOT) == "on"

    # The report goes quiet now and then; the battery is still left alone.
    hass.states.async_set(STATUS, "Idle")
    hass.states.async_set(
        BATTERY_SOC, level, {"device_class": "battery", "unit_of_measurement": "%"}
    )
    coordinator = coordinator_of(entry)
    now = dt_util.utcnow()
    assert coordinator.controller.battery_busy(now + timedelta(minutes=21 + 14))
    assert not coordinator.controller.battery_busy(now + timedelta(minutes=21 + gone))
    assert coordinator.state.battery_busy_seen is None
