"""Setup, unload and entities."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from unittest.mock import patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, issue_registry as ir

from custom_components.home_energy_planner.const import DOMAIN

from .conftest import PRICE, make_entry, set_prices


async def test_setup_and_unload(hass: HomeAssistant, setup_entry: Callable[..., Any]) -> None:
    entry = await setup_entry()
    assert entry.state is ConfigEntryState.LOADED
    registry = er.async_get(hass)
    entities = er.async_entries_for_config_entry(registry, entry.entry_id)
    keys = {e.translation_key for e in entities}
    for key in (
        "control",
        "status",
        "planned_cost",
        "battery_planned_mode",
        "charge_mode",
        "departure",
        "minimum_level",
        "next_departure",
        "energy_to_add",
        "charger_state",
        "fuse_overload",
        "replan",
        "paused_until",
    ):
        assert key in keys, key
    status = hass.states.get("sensor.energy_status")
    assert status is not None
    assert status.state == "shadow"
    cost = hass.states.get("sensor.energy_planned_cost")
    assert cost is not None
    assert cost.attributes["plan"]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_not_ready_without_price_sensor(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    hass.states.async_remove(PRICE)
    entry = make_entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_no_prices_issue(hass: HomeAssistant, setup_entry: Callable[..., Any]) -> None:
    set_prices(hass, [])
    entry = await setup_entry()
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"no_prices_{entry.entry_id}")
    assert issue is not None
    state = hass.states.get("sensor.energy_status")
    assert state is not None
    assert state.state == "shadow"


async def test_remove_entry(hass: HomeAssistant, setup_entry: Callable[..., Any]) -> None:
    entry = await setup_entry()
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()


async def test_unchanged_inputs_reuse_the_plan(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    entry = await setup_entry()
    coordinator = entry.runtime_data
    first = coordinator.plan
    assert first is not None
    with patch("custom_components.home_energy_planner.coordinator.make_plan") as planner:
        coordinator.request_replan()
        await coordinator.async_refresh()
    planner.assert_not_called()
    assert coordinator.plan is first
