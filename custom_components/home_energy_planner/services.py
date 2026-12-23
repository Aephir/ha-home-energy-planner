"""Actions of Home Energy Planner."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.util import dt as dt_util
import probatio

from .const import CAR_MODES, DOMAIN, PART_ALL, PART_BATTERY
from .coordinator import HepConfigEntry, HepCoordinator

ATTR_ENTRY = "config_entry_id"
ATTR_DEVICE = "device_id"
ATTR_PART = "part"
ATTR_UNTIL = "until"
ATTR_DURATION = "duration"
ATTR_DEPARTURE = "departure"
ATTR_TARGET = "target"
ATTR_ENERGY = "energy"
ATTR_MODE = "mode"
ATTR_CHOICE = "choice"

SERVICE_PAUSE = "pause"
SERVICE_RESUME = "resume"
SERVICE_REPLAN = "replan"
SERVICE_SET_DEPARTURE = "set_departure"
SERVICE_IDENTIFY_CAR = "identify_car"
SERVICE_SET_OVERRIDE = "set_override"

BASE = {probatio.Required(ATTR_ENTRY): cv.string}

PAUSE_SCHEMA = probatio.Schema(
    {
        **BASE,
        probatio.Optional(ATTR_PART, default=PART_ALL): cv.string,
        probatio.Optional(ATTR_DEVICE): cv.string,
        probatio.Exclusive(ATTR_UNTIL, "end"): cv.datetime,
        probatio.Exclusive(ATTR_DURATION, "end"): cv.time_period,
    }
)
RESUME_SCHEMA = probatio.Schema(
    {
        **BASE,
        probatio.Optional(ATTR_PART, default=PART_ALL): cv.string,
        probatio.Optional(ATTR_DEVICE): cv.string,
    }
)
REPLAN_SCHEMA = probatio.Schema(BASE)
DEPARTURE_SCHEMA = probatio.Schema(
    {
        **BASE,
        probatio.Required(ATTR_DEVICE): cv.string,
        probatio.Optional(ATTR_DEPARTURE): cv.datetime,
        probatio.Optional(ATTR_TARGET): probatio.All(
            probatio.Coerce(float), probatio.Range(min=0, max=100)
        ),
        probatio.Optional(ATTR_ENERGY): probatio.All(
            probatio.Coerce(float), probatio.Range(min=0, max=200)
        ),
        probatio.Optional(ATTR_MODE): probatio.In(CAR_MODES),
    }
)
IDENTIFY_SCHEMA = probatio.Schema(
    {
        **BASE,
        probatio.Required(ATTR_DEVICE): cv.string,
        probatio.Required(ATTR_CHOICE): cv.string,
    }
)
OVERRIDE_SCHEMA = probatio.Schema(
    {
        **BASE,
        probatio.Required(ATTR_DEVICE): cv.string,
        probatio.Required(ATTR_CHOICE): cv.string,
    }
)


def _coordinator(hass: HomeAssistant, call: ServiceCall) -> HepCoordinator:
    entry_id = call.data[ATTR_ENTRY]
    entry: HepConfigEntry | None = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="entry_not_found",
            translation_placeholders={"entry": str(entry_id)},
        )
    if entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="entry_not_loaded",
        )
    return entry.runtime_data


def _subentry_for_device(
    hass: HomeAssistant, coordinator: HepCoordinator, device_id: str, kind: str
) -> str:
    """Car or charger subentry id behind a device."""
    device = dr.async_get(hass).async_get(device_id)
    prefix = f"{coordinator.entry.entry_id}_"
    if device is not None:
        for domain, identifier in device.identifiers:
            if domain != DOMAIN or not identifier.startswith(prefix):
                continue
            part = identifier.removeprefix(prefix)
            if kind == "car" and part in coordinator.cars:
                return part
            if kind == "charger" and part in coordinator.chargers:
                return part
    raise ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=f"not_a_{kind}",
        translation_placeholders={"device": device_id},
    )


async def _refresh(coordinator: HepCoordinator) -> None:
    await coordinator.store.async_save()
    coordinator.request_replan()
    await coordinator.async_request_refresh()


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions."""

    async def pause(call: ServiceCall) -> None:
        coordinator = _coordinator(hass, call)
        until: datetime | None = call.data.get(ATTR_UNTIL)
        duration: timedelta | None = call.data.get(ATTR_DURATION)
        if until is None:
            until = dt_util.utcnow() + (duration or timedelta(hours=1))
        elif until.tzinfo is None:
            until = dt_util.as_utc(until.replace(tzinfo=dt_util.get_default_time_zone()))
        _set_pause(hass, coordinator, call.data, until.isoformat())
        await _refresh(coordinator)

    async def resume(call: ServiceCall) -> None:
        coordinator = _coordinator(hass, call)
        _set_pause(hass, coordinator, call.data, None)
        await _refresh(coordinator)

    async def replan(call: ServiceCall) -> None:
        coordinator = _coordinator(hass, call)
        coordinator.request_replan()
        await coordinator.async_request_refresh()

    async def set_departure(call: ServiceCall) -> None:
        coordinator = _coordinator(hass, call)
        car_id = _subentry_for_device(hass, coordinator, call.data[ATTR_DEVICE], "car")
        state = coordinator.state.car(car_id)
        departure: datetime | None = call.data.get(ATTR_DEPARTURE)
        if departure is not None:
            if departure.tzinfo is None:
                departure = departure.replace(tzinfo=dt_util.get_default_time_zone())
            state.departure_override = departure.isoformat()
        if ATTR_TARGET in call.data:
            state.target = call.data[ATTR_TARGET]
        if ATTR_ENERGY in call.data:
            state.energy_kwh = call.data[ATTR_ENERGY]
        if ATTR_MODE in call.data:
            state.mode = call.data[ATTR_MODE]
        await _refresh(coordinator)

    async def identify_car(call: ServiceCall) -> None:
        coordinator = _coordinator(hass, call)
        charger_id = _subentry_for_device(hass, coordinator, call.data[ATTR_DEVICE], "charger")
        choice = call.data[ATTR_CHOICE]
        if choice not in coordinator.cars and choice not in ("charge_now", "off", "smart"):
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="bad_choice")
        await coordinator.controller.async_identify(charger_id, choice)

    async def set_override(call: ServiceCall) -> None:
        coordinator = _coordinator(hass, call)
        charger_id = _subentry_for_device(hass, coordinator, call.data[ATTR_DEVICE], "charger")
        choice = call.data[ATTR_CHOICE]
        if choice not in ("auto", "keep"):
            try:
                float(choice)
            except ValueError as err:
                raise ServiceValidationError(
                    translation_domain=DOMAIN, translation_key="bad_choice"
                ) from err
        await coordinator.controller.async_set_override(charger_id, choice)

    hass.services.async_register(DOMAIN, SERVICE_PAUSE, pause, schema=PAUSE_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_RESUME, resume, schema=RESUME_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_REPLAN, replan, schema=REPLAN_SCHEMA)
    hass.services.async_register(
        DOMAIN, SERVICE_SET_DEPARTURE, set_departure, schema=DEPARTURE_SCHEMA
    )
    hass.services.async_register(DOMAIN, SERVICE_IDENTIFY_CAR, identify_car, schema=IDENTIFY_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_SET_OVERRIDE, set_override, schema=OVERRIDE_SCHEMA)


def _set_pause(
    hass: HomeAssistant,
    coordinator: HepCoordinator,
    data: dict[str, Any],
    value: str | None,
) -> None:
    state = coordinator.state
    if ATTR_DEVICE in data:
        car_id = _subentry_for_device(hass, coordinator, data[ATTR_DEVICE], "car")
        state.car(car_id).paused_until = value
    elif data.get(ATTR_PART) == PART_BATTERY:
        state.battery_paused_until = value
    else:
        state.all_paused_until = value
