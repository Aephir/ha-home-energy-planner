"""Fixtures for integration tests.

Real ``input_*`` helpers play the battery, the charger and the car, so actions
the planner takes change real states.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigSubentryData
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_mock_service,
)

from custom_components.home_energy_planner.const import (
    BATTERY_MODE_SELECT,
    CAR_INTEGRATED,
    CAR_MANUAL,
    CONF_BATTERY_CAPACITY_KWH,
    CONF_BATTERY_CONTROLLER_SWITCH,
    CONF_BATTERY_MAX_CHARGE_KW,
    CONF_BATTERY_MAX_DISCHARGE_KW,
    CONF_BATTERY_MAX_SOC,
    CONF_BATTERY_MIN_SOC,
    CONF_BATTERY_SELECT,
    CONF_BATTERY_SOC_SENSOR,
    CONF_BATTERY_STRATEGY,
    CONF_BATTERY_TYPE,
    CONF_BUY_PRICE_SENSOR,
    CONF_CAR_AMPS_ENTITY,
    CONF_CAR_CAPACITY_KWH,
    CONF_CAR_CHARGE_SWITCH,
    CONF_CAR_CHARGER,
    CONF_CAR_DEFAULT_DEPARTURE,
    CONF_CAR_DEFAULT_ENERGY,
    CONF_CAR_DEFAULT_TARGET,
    CONF_CAR_EFFICIENCY,
    CONF_CAR_KIND,
    CONF_CAR_PLUGGED_SENSOR,
    CONF_CAR_SOC_SENSOR,
    CONF_CAR_UPDATE_BUTTON,
    CONF_CHARGER_CHARGING_STATES,
    CONF_CHARGER_CONNECTED_STATES,
    CONF_CHARGER_MAX_AMPS,
    CONF_CHARGER_MIN_AMPS,
    CONF_CHARGER_PHASES,
    CONF_CHARGER_STATE_SENSOR,
    CONF_CHARGER_SWITCH,
    CONF_FUSE_A,
    CONF_LOAD_INCLUDES_CARS,
    CONF_LOAD_POWER_SENSOR,
    CONF_MODE_AUTO,
    CONF_MODE_EXPORT,
    CONF_MODE_GRID_CHARGE,
    CONF_MODE_SELF_USE,
    CONF_NOTIFY_DEVICE,
    CONF_NOTIFY_SERVICE,
    CONF_NOTIFY_WHEN,
    CONF_PHASE_CURRENT_SENSORS,
    CONF_PHASES,
    CONF_SPOT_PRICE_SENSOR,
    CONF_VOLTAGE,
    DOMAIN,
    NOTIFY_ALWAYS,
    STRATEGY_PLANNER,
    SUBENTRY_CAR,
    SUBENTRY_CHARGER,
    SUBENTRY_NOTIFY,
)

PRICE = "sensor.price"
SPOT = "sensor.spot"
PHASES = ["sensor.current_l1", "sensor.current_l2", "sensor.current_l3"]
LOAD = "sensor.house_power"
BATTERY_SELECT = "input_select.battery_mode"
BATTERY_SOC = "sensor.battery_level"
AUTOPILOT = "input_boolean.battery_autopilot"
CHARGER_SWITCH = "input_boolean.charger"
CHARGER_STATE = "sensor.charger_status"
CAR_SOC = "sensor.car_level"
CAR_PLUGGED = "binary_sensor.car_plugged"
CAR_AMPS = "input_number.car_amps"
CAR_UPDATE = "input_button.car_update"
CAR_CHARGE_SWITCH = "input_boolean.car_charging"
NOTIFY = "mobile_app_phone"

MODES = ["Automatic", "Charge now", "Use battery now", "Sell now"]
CHARGER_STATES = ["disconnected", "connected", "charging"]

CHARGER_ID = "charger1"
CAR_ID = "car1"
GUEST_ID = "car2"
NOTIFY_ID = "phone1"

ENTRY_DATA: dict[str, Any] = {
    CONF_NAME: "Energy",
    CONF_PHASES: "3",
    CONF_FUSE_A: 25,
    CONF_VOLTAGE: 230,
    CONF_PHASE_CURRENT_SENSORS: PHASES,
    CONF_BUY_PRICE_SENSOR: PRICE,
    CONF_SPOT_PRICE_SENSOR: SPOT,
    CONF_LOAD_POWER_SENSOR: LOAD,
    CONF_LOAD_INCLUDES_CARS: True,
    CONF_BATTERY_TYPE: BATTERY_MODE_SELECT,
    CONF_BATTERY_SELECT: BATTERY_SELECT,
    CONF_BATTERY_SOC_SENSOR: BATTERY_SOC,
    CONF_BATTERY_CONTROLLER_SWITCH: AUTOPILOT,
    CONF_BATTERY_CAPACITY_KWH: 20,
    CONF_BATTERY_MIN_SOC: 15,
    CONF_BATTERY_MAX_SOC: 90,
    CONF_BATTERY_MAX_CHARGE_KW: 5,
    CONF_BATTERY_MAX_DISCHARGE_KW: 5,
    CONF_MODE_AUTO: "Automatic",
    CONF_MODE_GRID_CHARGE: "Charge now",
    CONF_MODE_SELF_USE: "Use battery now",
    CONF_MODE_EXPORT: "Sell now",
}

CHARGER_DATA: dict[str, Any] = {
    CONF_CHARGER_SWITCH: CHARGER_SWITCH,
    CONF_CHARGER_STATE_SENSOR: CHARGER_STATE,
    CONF_CHARGER_CONNECTED_STATES: ["connected"],
    CONF_CHARGER_CHARGING_STATES: ["charging"],
    CONF_CHARGER_PHASES: "3",
    CONF_CHARGER_MAX_AMPS: 16,
    CONF_CHARGER_MIN_AMPS: 6,
}

CAR_DATA: dict[str, Any] = {
    CONF_CAR_KIND: CAR_INTEGRATED,
    CONF_CAR_SOC_SENSOR: CAR_SOC,
    CONF_CAR_PLUGGED_SENSOR: CAR_PLUGGED,
    CONF_CAR_AMPS_ENTITY: CAR_AMPS,
    CONF_CAR_UPDATE_BUTTON: CAR_UPDATE,
    CONF_CAR_CHARGE_SWITCH: CAR_CHARGE_SWITCH,
    CONF_CAR_DEFAULT_TARGET: 80,
    CONF_CAR_CAPACITY_KWH: 75,
    CONF_CAR_EFFICIENCY: 90,
    CONF_CAR_DEFAULT_DEPARTURE: "07:00:00",
    CONF_CAR_CHARGER: CHARGER_ID,
}

GUEST_DATA: dict[str, Any] = {
    CONF_CAR_KIND: CAR_MANUAL,
    CONF_CAR_DEFAULT_ENERGY: 15,
    CONF_CAR_CAPACITY_KWH: 50,
    CONF_CAR_EFFICIENCY: 90,
    CONF_CAR_DEFAULT_DEPARTURE: "08:00:00",
}


def price_forecast(now: datetime, cheap_from: int = 2, cheap_to: int = 6) -> list[dict[str, Any]]:
    """Hourly prices from two hours ago to 36 hours ahead; cheap at night."""
    first = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)
    rows = []
    for hour in range(38):
        start = first + timedelta(hours=hour)
        local_hour = dt_util.as_local(start).hour
        value = 0.5 if cheap_from <= local_hour < cheap_to else 2.5
        if 17 <= local_hour < 20:
            value = 4.0
        rows.append(
            {
                "start": start.isoformat(),
                "end": (start + timedelta(hours=1)).isoformat(),
                "value": value,
            }
        )
    return rows


def set_prices(hass: HomeAssistant, rows: list[dict[str, Any]] | None = None) -> None:
    """Publish the price sensors."""
    rows = rows if rows is not None else price_forecast(dt_util.utcnow())
    hass.states.async_set(PRICE, "2.5", {"forecast": rows, "unit_of_measurement": "DKK/kWh"})
    spot = [{**r, "value": r["value"] / 2} for r in rows]
    hass.states.async_set(SPOT, "1.0", {"forecast": spot})


def set_phases(hass: HomeAssistant, amps: float) -> None:
    """Set all phase currents."""
    for entity_id in PHASES:
        hass.states.async_set(
            entity_id, str(amps), {"device_class": "current", "unit_of_measurement": "A"}
        )


def set_charger(hass: HomeAssistant, state: str) -> None:
    """Set the charger status sensor."""
    hass.states.async_set(CHARGER_STATE, state, {"device_class": "enum", "options": CHARGER_STATES})


@pytest.fixture
async def devices(hass: HomeAssistant) -> None:
    """Create the entities the planner works with."""
    assert await async_setup_component(
        hass,
        "input_select",
        {"input_select": {"battery_mode": {"options": MODES, "initial": "Automatic"}}},
    )
    assert await async_setup_component(
        hass,
        "input_boolean",
        {
            "input_boolean": {
                "battery_autopilot": {"initial": True},
                "charger": {"initial": False},
                "car_charging": {"initial": True},
            }
        },
    )
    assert await async_setup_component(
        hass,
        "input_number",
        {"input_number": {"car_amps": {"min": 0, "max": 32, "initial": 16}}},
    )
    assert await async_setup_component(hass, "input_button", {"input_button": {"car_update": {}}})
    set_prices(hass)
    set_phases(hass, 5)
    hass.states.async_set(LOAD, "800", {"device_class": "power", "unit_of_measurement": "W"})
    hass.states.async_set(
        BATTERY_SOC, "50", {"device_class": "battery", "unit_of_measurement": "%"}
    )
    set_charger(hass, "disconnected")
    hass.states.async_set(CAR_SOC, "40", {"device_class": "battery", "unit_of_measurement": "%"})
    hass.states.async_set(CAR_PLUGGED, "off")
    await hass.async_block_till_done()


@pytest.fixture
def notify_calls(hass: HomeAssistant) -> list[ServiceCall]:
    """Calls to the phone's notify action."""
    return async_mock_service(hass, "notify", NOTIFY)


def make_entry(
    data: dict[str, Any] | None = None,
    options: dict[str, Any] | None = None,
    subentries: list[ConfigSubentryData] | None = None,
) -> MockConfigEntry:
    """Config entry with a charger, an integrated car, a guest car and a phone."""
    if subentries is None:
        subentries = [
            ConfigSubentryData(
                data=CHARGER_DATA,
                subentry_id=CHARGER_ID,
                subentry_type=SUBENTRY_CHARGER,
                title="Driveway",
                unique_id=None,
            ),
            ConfigSubentryData(
                data=CAR_DATA,
                subentry_id=CAR_ID,
                subentry_type=SUBENTRY_CAR,
                title="Family car",
                unique_id=None,
            ),
            ConfigSubentryData(
                data=GUEST_DATA,
                subentry_id=GUEST_ID,
                subentry_type=SUBENTRY_CAR,
                title="Guest car",
                unique_id=None,
            ),
            ConfigSubentryData(
                data={
                    CONF_NOTIFY_DEVICE: "device",
                    CONF_NOTIFY_SERVICE: NOTIFY,
                    CONF_NOTIFY_WHEN: NOTIFY_ALWAYS,
                },
                subentry_id=NOTIFY_ID,
                subentry_type=SUBENTRY_NOTIFY,
                title="Phone",
                unique_id=None,
            ),
        ]
    return MockConfigEntry(
        domain=DOMAIN,
        title="Energy",
        unique_id=DOMAIN,
        data=data if data is not None else dict(ENTRY_DATA),
        # The older tests drive the battery with the full planner; battery-leads tests ask for it.
        options={CONF_BATTERY_STRATEGY: STRATEGY_PLANNER, **(options or {})},
        subentries_data=subentries,
    )


@pytest.fixture
def setup_entry(
    hass: HomeAssistant, devices: None, notify_calls: list[ServiceCall]
) -> Callable[..., Any]:
    """Return a function that adds and sets up an entry."""

    async def _setup(**kwargs: Any) -> MockConfigEntry:
        entry = make_entry(**kwargs)
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        return entry

    return _setup


def car_device(hass: HomeAssistant, entry: MockConfigEntry, part: str) -> str:
    """Device id of a part."""
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, f"{entry.entry_id}_{part}"), entry.entry_id
    )
    assert device is not None
    return device.id


FROZEN_NOW = "2026-12-07T02:00:00+00:00"
"""Evening peak in the test time zone, so the planner waits for the cheap night."""


@pytest.fixture(autouse=True)
def frozen_time(freezer: Any) -> None:
    """Run every integration test at the same moment, so results don't depend on the clock."""
    freezer.move_to(FROZEN_NOW)
