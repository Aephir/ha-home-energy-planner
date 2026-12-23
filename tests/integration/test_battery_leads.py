"""Tests for the default: the battery's own mode leads, the planner steps in."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.util import dt as dt_util

from custom_components.home_energy_planner.const import (
    CONF_BATTERY_STRATEGY,
    STRATEGY_BATTERY_LEADS,
)
from custom_components.home_energy_planner.planner.models import BatteryIntent
from custom_components.home_energy_planner.planner.overrides import OverrideDecision
from custom_components.home_energy_planner.planner.series import floor_slot

from .conftest import AUTOPILOT, BATTERY_SELECT
from .test_control import answer, coordinator_of, refresh, tags, turn

LEADS = {CONF_BATTERY_STRATEGY: STRATEGY_BATTERY_LEADS}
CONTROL = "sensor.energy_battery_control"


def _state(hass: HomeAssistant, entity_id: str) -> str:
    state = hass.states.get(entity_id)
    assert state is not None
    return state.state


async def test_battery_keeps_its_own_mode(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry(options=LEADS)
    await turn(hass, "switch.energy_automatic_control", True)
    await refresh(hass, entry)
    assert _state(hass, AUTOPILOT) == "on"
    assert _state(hass, BATTERY_SELECT) == "Automatic"
    assert _state(hass, CONTROL) == "battery"
    assert not [t for t in tags(notify_calls) if "takeover" in t]


async def test_override_is_announced_and_can_be_declined(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry(options=LEADS)
    await turn(hass, "switch.energy_automatic_control", True)
    await refresh(hass, entry)
    coordinator = coordinator_of(entry)
    now = dt_util.utcnow()
    coordinator.overrides = OverrideDecision(
        gain=12.0, intents={floor_slot(now): BatteryIntent.GRID_CHARGE}
    )
    coordinator.override_reasons = ["planned car charging"]
    await coordinator.controller.async_execute(now)
    await hass.async_block_till_done()
    assert _state(hass, BATTERY_SELECT) == "Charge now"
    assert _state(hass, AUTOPILOT) == "off"
    coordinator.async_update_listeners()
    await hass.async_block_till_done()
    assert _state(hass, CONTROL) == "override"
    sent = [c for c in notify_calls if "battery_plan" in str(c.data["data"]["tag"])]
    assert len(sent) == 1
    assert "planned car charging" in sent[0].data["message"]
    assert sent[0].data["data"]["actions"][0]["title"] == "Let the battery decide"
    assert not [t for t in tags(notify_calls) if "takeover" in t]

    # Applying the same override again sends nothing new.
    await coordinator.controller.async_execute(now)
    await hass.async_block_till_done()
    assert len([c for c in notify_calls if "battery_plan" in str(c.data["data"]["tag"])]) == 1

    await answer(hass, entry, "battery_plan", "battery")
    assert _state(hass, BATTERY_SELECT) == "Automatic"
    assert _state(hass, AUTOPILOT) == "on"
    assert notify_calls[-1].data["message"] == "clear_notification"
    await coordinator.controller.async_execute(now)
    await hass.async_block_till_done()
    assert _state(hass, BATTERY_SELECT) == "Automatic"


async def test_hand_change_while_the_battery_leads_is_respected(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry(options=LEADS)
    await turn(hass, "switch.energy_automatic_control", True)
    await refresh(hass, entry)
    await hass.services.async_call(
        "input_select",
        "select_option",
        {"entity_id": BATTERY_SELECT, "option": "Sell now"},
        blocking=True,
    )
    await hass.async_block_till_done()
    coordinator = coordinator_of(entry)
    now = dt_util.utcnow()
    coordinator.overrides = OverrideDecision(
        gain=12.0, intents={floor_slot(now): BatteryIntent.GRID_CHARGE}
    )
    await coordinator.controller.async_execute(now)
    await hass.async_block_till_done()
    assert _state(hass, BATTERY_SELECT) == "Sell now"
    assert any("battery_override" in t for t in tags(notify_calls))
