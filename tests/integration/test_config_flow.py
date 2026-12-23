"""Config, options, reconfigure and subentry flows."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any
from unittest.mock import patch

from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.home_energy_planner.const import DOMAIN

from .conftest import (
    BATTERY_SELECT,
    BATTERY_SOC,
    CAR_PLUGGED,
    CAR_SOC,
    CHARGER_ID,
    CHARGER_STATE,
    CHARGER_SWITCH,
    LOAD,
    NOTIFY,
    PHASES,
    PRICE,
    SPOT,
    make_entry,
    set_prices,
)

SITE = {
    CONF_NAME: "Energy",
    "phases": "3",
    "fuse_a": 25,
    "voltage": 230,
    "phase_current_sensors": PHASES,
}
PRICES = {"buy_price_sensor": PRICE, "spot_price_sensor": SPOT}
POWER = {"load_power_sensor": LOAD, "load_includes_cars": True}
BATTERY = {
    "battery_select": BATTERY_SELECT,
    "battery_soc_sensor": BATTERY_SOC,
    "battery_capacity_kwh": 20,
    "battery_min_soc": 15,
    "battery_max_soc": 90,
    "battery_max_charge_kw": 5,
    "battery_max_discharge_kw": 5,
}
MODES = {
    "mode_auto": "Automatic",
    "mode_self_use": "Use battery now",
    "mode_grid_charge": "Charge now",
}


PLUG = "binary_sensor.charger_plugged"


@pytest.fixture
def no_setup() -> Generator[None]:
    """Do not set the entry up after the flow."""
    with patch("custom_components.home_energy_planner.async_setup_entry", return_value=True):
        yield


async def _configure(hass: HomeAssistant, flow_id: str, data: dict[str, Any]) -> Any:
    return await hass.config_entries.flow.async_configure(flow_id, data)


@pytest.mark.usefixtures("devices", "no_setup")
async def test_user_flow_with_errors(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["step_id"] == "site"
    result = await _configure(
        hass, result["flow_id"], {**SITE, "phase_current_sensors": PHASES[:2]}
    )
    assert result["errors"] == {"phase_current_sensors": "phase_count"}
    result = await _configure(hass, result["flow_id"], {**SITE, "import_limit_kw": 15})
    assert result["step_id"] == "prices"

    result = await _configure(hass, result["flow_id"], {"buy_price_sensor": "sensor.missing"})
    assert result["errors"] == {"buy_price_sensor": "entity_not_found"}
    hass.states.async_set("sensor.flat", "1")
    result = await _configure(hass, result["flow_id"], {"buy_price_sensor": "sensor.flat"})
    assert result["errors"] == {"buy_price_sensor": "no_price_forecast"}
    result = await _configure(
        hass, result["flow_id"], {"buy_price_sensor": PRICE, "spot_price_sensor": "sensor.flat"}
    )
    assert result["errors"] == {"spot_price_sensor": "no_price_forecast"}
    result = await _configure(hass, result["flow_id"], PRICES)
    assert result["step_id"] == "power"
    result = await _configure(hass, result["flow_id"], POWER)
    assert result["step_id"] == "battery_type"
    result = await _configure(hass, result["flow_id"], {"battery_type": "mode_select"})
    assert result["step_id"] == "battery"

    result = await _configure(hass, result["flow_id"], {**BATTERY, "battery_min_soc": 95})
    assert result["errors"] == {"battery_max_soc": "soc_range"}
    hass.states.async_set("select.empty", "x")
    result = await _configure(
        hass, result["flow_id"], {**BATTERY, "battery_select": "select.empty"}
    )
    assert result["errors"] == {"battery_select": "no_options"}
    result = await _configure(hass, result["flow_id"], BATTERY)
    assert result["step_id"] == "battery_modes"
    result = await _configure(hass, result["flow_id"], {"mode_auto": "Automatic"})
    assert result["errors"] == {"base": "need_modes"}
    result = await _configure(hass, result["flow_id"], MODES)
    assert result["step_id"] == "solar"
    result = await _configure(hass, result["flow_id"], {"solar_forecast_field": "pv_estimate"})
    assert result["step_id"] == "household"
    result = await _configure(hass, result["flow_id"], {"persons": []})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Energy"
    data = result["data"]
    assert data["mode_self_use"] == "Use battery now"
    assert data["import_limit_kw"] == 15
    assert "persons" not in data


@pytest.mark.usefixtures("devices", "no_setup")
async def test_flow_without_battery_and_single_instance(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    for data in (SITE, PRICES, POWER, {"battery_type": "none"}, {}, {}):
        result = await _configure(hass, result["flow_id"], data)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert "battery_select" not in result["data"]
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.ABORT


@pytest.mark.usefixtures("devices", "no_setup")
async def test_reconfigure_removes_battery(hass: HomeAssistant) -> None:
    entry = make_entry(subentries=[])
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "site"
    for data in (SITE, PRICES, POWER, {"battery_type": "none"}, {}, {}):
        result = await _configure(hass, result["flow_id"], data)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert "battery_select" not in entry.data
    assert "mode_auto" not in entry.data


@pytest.mark.usefixtures("devices", "no_setup")
async def test_options_flow(hass: HomeAssistant) -> None:
    entry = make_entry(subentries=[])
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options={**entry.options, "price_area": "DK2"})

    async def step(step_id: str, data: dict[str, Any]) -> Any:
        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert result["type"] is FlowResultType.MENU
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": step_id}
        )
        assert result["step_id"] == step_id
        return await hass.config_entries.options.async_configure(result["flow_id"], data)

    result = await step(
        "costs",
        {
            "sell_fee": 0.02,
            "battery_price": 62500,
            "battery_cycles": 8000,
            "battery_end_of_life": 70,
            "battery_charge_efficiency": 95,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["battery_price"] == 62500
    result = await step(
        "cars",
        {
            "value_cheap_start": 30,
            "value_cheap_end": 5,
            "value_days": 14,
            "car_poll_minutes": 30,
            "unknown_car_action": "off",
            "unknown_car_energy_kwh": 10,
            "unknown_car_departure": "07:00:00",
            "identify_minutes": 2,
        },
    )
    assert entry.options["unknown_car_action"] == "off"
    assert entry.options["price_area"] == "dk2"
    assert entry.options["battery_price"] == 62500
    await step("control", {"min_switch_minutes": 10, "horizon_hours": 24})
    assert entry.options["horizon_hours"] == 24
    await step("history", {"bootstrap_days": 30, "bootstrap_max_kw": 5})
    assert entry.options["bootstrap_days"] == 30

    watchdog = {
        "watchdog_enabled": False,
        "watchdog_readings": 2,
        "watchdog_hard_factor": 1.4,
        "watchdog_resume_minutes": 5,
        "watchdog_throttle": True,
    }
    result = await step("watchdog", watchdog)
    assert result["errors"] == {"confirm": "confirm_required"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**watchdog, "confirm": True}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["watchdog_enabled"] is False
    assert "confirm" not in entry.options


async def _subentry(
    hass: HomeAssistant, entry: MockConfigEntry, kind: str, *steps: dict[str, Any]
) -> Any:
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, kind), context={"source": SOURCE_USER}
    )
    for data in steps:
        result = await hass.config_entries.subentries.async_configure(result["flow_id"], data)
    return result


@pytest.mark.usefixtures("devices", "no_setup")
async def test_charger_subentry(hass: HomeAssistant) -> None:
    entry = make_entry(subentries=[])
    entry.add_to_hass(hass)
    charger = {
        CONF_NAME: "Driveway",
        "switch": CHARGER_SWITCH,
        "state_sensor": CHARGER_STATE,
        "phases": "3",
        "max_amps": 16,
        "min_amps": 6,
    }
    result = await _subentry(hass, entry, "charger", charger)
    assert result["step_id"] == "states"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"connected_states": [], "charging_states": []}
    )
    assert result["errors"] == {"base": "need_states"}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"connected_states": ["connected"], "charging_states": ["charging"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    sub = next(iter(entry.subentries.values()))
    assert sub.title == "Driveway"
    assert sub.data["charging_states"] == ["charging"]

    result = await entry.start_subentry_reconfigure_flow(hass, sub.subentry_id)
    assert result["step_id"] == "reconfigure"
    no_sensors = {k: v for k, v in charger.items() if k != "state_sensor"}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {**no_sensors, CONF_NAME: "Garage"}
    )
    assert result["errors"] == {"base": "need_plug_or_state"}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {**no_sensors, "plugged_sensor": PLUG, CONF_NAME: "Garage"}
    )
    assert result["type"] is FlowResultType.ABORT
    sub = entry.subentries[sub.subentry_id]
    assert sub.title == "Garage"
    assert "state_sensor" not in sub.data
    assert sub.data["plugged_sensor"] == PLUG
    assert sub.data["charging_states"] == ["charging"]

    simple = {**no_sensors, "plugged_sensor": PLUG}
    result = await _subentry(hass, entry, "charger", {**simple, CONF_NAME: "Carport"})
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("devices", "no_setup")
async def test_car_subentries(hass: HomeAssistant) -> None:
    entry = make_entry(subentries=[])
    entry.add_to_hass(hass)
    await _subentry(
        hass,
        entry,
        "charger",
        {
            CONF_NAME: "Driveway",
            "switch": CHARGER_SWITCH,
            "plugged_sensor": PLUG,
            "phases": "3",
            "max_amps": 16,
            "min_amps": 6,
        },
    )
    charger_id = next(iter(entry.subentries))
    result = await _subentry(
        hass,
        entry,
        "car",
        {"kind": "integrated"},
        {
            CONF_NAME: "Family car",
            "soc_sensor": CAR_SOC,
            "plugged_sensor": CAR_PLUGGED,
            "default_target": 80,
            "capacity_kwh": 75,
            "efficiency": 90,
            "default_departure": "07:00:00",
            "charger": charger_id,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    result = await _subentry(
        hass,
        entry,
        "car",
        {"kind": "manual"},
        {
            CONF_NAME: "Guest",
            "default_energy_kwh": 15,
            "capacity_kwh": 50,
            "efficiency": 90,
            "default_departure": "08:00:00",
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    cars = [s for s in entry.subentries.values() if s.subentry_type == "car"]
    guest = next(s for s in cars if s.title == "Guest")
    assert guest.data["kind"] == "manual"

    result = await entry.start_subentry_reconfigure_flow(hass, guest.subentry_id)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Visitor",
            "default_energy_kwh": 20,
            "capacity_kwh": 50,
            "efficiency": 90,
            "default_departure": "08:00:00",
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert entry.subentries[guest.subentry_id].title == "Visitor"
    assert entry.subentries[guest.subentry_id].data["kind"] == "manual"


@pytest.mark.usefixtures("devices", "no_setup", "notify_calls")
async def test_notify_and_calendar_subentries(hass: HomeAssistant) -> None:
    entry = make_entry(subentries=[])
    entry.add_to_hass(hass)
    phone_entry = MockConfigEntry(domain="mobile_app")
    phone_entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=phone_entry.entry_id, identifiers={("mobile_app", "x")}, name="Phone"
    )
    er.async_get(hass).async_get_or_create(
        "device_tracker",
        "mobile_app",
        "tracker",
        device_id=device.id,
        config_entry=phone_entry,
    )
    other = dr.async_get(hass).async_get_or_create(
        config_entry_id=phone_entry.entry_id, identifiers={("mobile_app", "y")}, name="Tablet"
    )
    result = await _subentry(
        hass, entry, "notify_target", {"device_id": other.id, "when": "always"}
    )
    assert result["errors"] == {"device_id": "no_notify_service"}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"device_id": device.id, "when": "home"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    phone = next(iter(entry.subentries.values()))
    assert phone.title == "Phone"
    assert phone.data["service"] == NOTIFY
    assert phone.data["tracker"].startswith("device_tracker.")

    hass.states.async_set("calendar.family", "off")
    hass.states.async_set("person.a", "home")
    result = await _subentry(
        hass,
        entry,
        "away_calendar",
        {
            CONF_NAME: "Trips",
            "calendar": "calendar.family",
            "persons": ["person.a"],
            "keywords": ["Trip", " travel, #away "],
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    trips = next(s for s in entry.subentries.values() if s.title == "Trips")
    assert trips.data["keywords"] == ["Trip", "travel", "#away"]


async def test_reconfigure_source_constant() -> None:
    assert SOURCE_RECONFIGURE == "reconfigure"
    assert CHARGER_ID
    set_prices  # noqa: B018
