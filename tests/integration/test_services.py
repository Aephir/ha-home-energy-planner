"""Actions, diagnostics and repairs."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.home_energy_planner.const import DOMAIN
from custom_components.home_energy_planner.coordinator import HepCoordinator
from custom_components.home_energy_planner.repairs import async_create_fix_flow

from .conftest import CAR_ID, CHARGER_ID, car_device, set_charger


async def call(hass: HomeAssistant, service: str, data: dict[str, Any]) -> None:
    await hass.services.async_call(DOMAIN, service, data, blocking=True)
    await hass.async_block_till_done()


async def test_pause_and_resume(hass: HomeAssistant, setup_entry: Callable[..., Any]) -> None:
    entry = await setup_entry()
    coordinator: HepCoordinator = entry.runtime_data
    await call(hass, "pause", {"config_entry_id": entry.entry_id, "duration": {"hours": 2}})
    assert coordinator.state.all_paused_until
    await call(hass, "resume", {"config_entry_id": entry.entry_id})
    assert coordinator.state.all_paused_until is None
    await call(
        hass,
        "pause",
        {"config_entry_id": entry.entry_id, "part": "battery", "until": "2030-01-01 00:00:00"},
    )
    assert coordinator.state.battery_paused_until
    device = car_device(hass, entry, CAR_ID)
    await call(hass, "pause", {"config_entry_id": entry.entry_id, "device_id": device})
    assert coordinator.state.car(CAR_ID).paused_until
    await call(hass, "replan", {"config_entry_id": entry.entry_id})


async def test_set_departure(hass: HomeAssistant, setup_entry: Callable[..., Any]) -> None:
    entry = await setup_entry()
    coordinator: HepCoordinator = entry.runtime_data
    device = car_device(hass, entry, CAR_ID)
    await call(
        hass,
        "set_departure",
        {
            "config_entry_id": entry.entry_id,
            "device_id": device,
            "departure": "2030-01-01 05:30:00",
            "target": 90,
            "mode": "charge_now",
        },
    )
    state = coordinator.state.car(CAR_ID)
    assert state.departure_override
    assert state.target == 90
    assert state.mode == "charge_now"


async def test_identify_and_override_actions(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    entry = await setup_entry()
    coordinator: HepCoordinator = entry.runtime_data
    set_charger(hass, "connected")
    charger = car_device(hass, entry, CHARGER_ID)
    await call(
        hass,
        "identify_car",
        {"config_entry_id": entry.entry_id, "device_id": charger, "choice": CAR_ID},
    )
    assert coordinator.controller.assignments()[CHARGER_ID] == CAR_ID
    await call(
        hass,
        "set_override",
        {"config_entry_id": entry.entry_id, "device_id": charger, "choice": "2"},
    )
    assert CHARGER_ID in coordinator.controller.overrides
    with pytest.raises(ServiceValidationError):
        await call(
            hass,
            "set_override",
            {"config_entry_id": entry.entry_id, "device_id": charger, "choice": "soon"},
        )
    with pytest.raises(ServiceValidationError):
        await call(
            hass,
            "identify_car",
            {"config_entry_id": entry.entry_id, "device_id": charger, "choice": "nobody"},
        )


async def test_action_errors(hass: HomeAssistant, setup_entry: Callable[..., Any]) -> None:
    entry = await setup_entry()
    car = car_device(hass, entry, CAR_ID)
    with pytest.raises(ServiceValidationError):
        await call(hass, "replan", {"config_entry_id": "missing"})
    with pytest.raises(ServiceValidationError):
        await call(
            hass,
            "identify_car",
            {"config_entry_id": entry.entry_id, "device_id": car, "choice": CAR_ID},
        )
    await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(ServiceValidationError):
        await call(hass, "replan", {"config_entry_id": entry.entry_id})


async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    setup_entry: Callable[..., Any],
) -> None:
    entry = await setup_entry()
    result = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert result["runtime"]["control"] is False
    phone = next(s for s in result["subentries"] if s["type"] == "notify_target")
    assert phone["data"]["service"] == "**REDACTED**"


async def test_watchdog_switch_and_repair(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    entry = await setup_entry(options={"watchdog_enabled": False})
    issue_id = f"watchdog_disabled_{entry.entry_id}"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": "switch.energy_fuse_watchdog"}, blocking=True
        )
    assert await async_setup_component(hass, "repairs", {})
    flow = await async_create_fix_flow(hass, issue_id, {"entry_id": entry.entry_id})
    flow.hass = hass
    flow.issue_id = issue_id
    result = await flow.async_step_init()
    assert result["step_id"] == "confirm"
    result = await flow.async_step_confirm({})
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.options["watchdog_enabled"] is True
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


async def test_switches_and_entities(hass: HomeAssistant, setup_entry: Callable[..., Any]) -> None:
    entry = await setup_entry()
    coordinator: HepCoordinator = entry.runtime_data
    for entity_id, attr in (
        ("switch.energy_allow_selling", "export_allowed"),
        ("switch.energy_battery_automatic_battery_control", "battery_automation"),
    ):
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": entity_id}, blocking=True
        )
        assert getattr(coordinator.state, attr) is False
        await hass.services.async_call("switch", "turn_on", {"entity_id": entity_id}, blocking=True)
        assert getattr(coordinator.state, attr) is True
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.family_car_automatic_charging"}, blocking=True
    )
    assert coordinator.state.car(CAR_ID).automation is False
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.family_car_minimum_level", "value": 70},
        blocking=True,
    )
    assert coordinator.state.car(CAR_ID).target == 70
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.guest_car_energy_to_add", "value": 12},
        blocking=True,
    )
    await hass.services.async_call(
        "time",
        "set_value",
        {"entity_id": "time.family_car_departure", "time": "06:15:00"},
        blocking=True,
    )
    assert coordinator.state.car(CAR_ID).departure == "06:15:00"
    await hass.services.async_call(
        "datetime",
        "set_value",
        {"entity_id": "datetime.energy_paused_until", "datetime": "2030-01-01T00:00:00+00:00"},
        blocking=True,
    )
    assert coordinator.state.all_paused_until
    await hass.services.async_call(
        "button", "press", {"entity_id": "button.energy_plan_again"}, blocking=True
    )
    status = hass.states.get("sensor.energy_status")
    assert status is not None
    assert status.state == "shadow"
