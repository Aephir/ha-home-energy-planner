"""Adapters between the planner and the hardware entities.

Every adapter declares what it can do, so the planner only uses intents and
controls the hardware supports.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import Any

from homeassistant.const import ATTR_ENTITY_ID, SERVICE_TURN_OFF, SERVICE_TURN_ON
from homeassistant.core import Context, HomeAssistant
from homeassistant.util import dt as dt_util

from .const import (
    CAR_MANUAL,
    CONF_BATTERY_BUSY_STATES,
    CONF_BATTERY_CAPACITY_KWH,
    CONF_BATTERY_CONTROLLER_SWITCH,
    CONF_BATTERY_MAX_CHARGE_KW,
    CONF_BATTERY_MAX_DISCHARGE_KW,
    CONF_BATTERY_MAX_SOC,
    CONF_BATTERY_MIN_SOC,
    CONF_BATTERY_SELECT,
    CONF_BATTERY_SOC_SENSOR,
    CONF_BATTERY_STATUS_SENSOR,
    CONF_CAR_AMPS_ENTITY,
    CONF_CAR_CAPACITY_KWH,
    CONF_CAR_CHARGE_SWITCH,
    CONF_CAR_CHARGER,
    CONF_CAR_CONSUMPTION,
    CONF_CAR_DEFAULT_DEPARTURE,
    CONF_CAR_DEFAULT_ENERGY,
    CONF_CAR_DEFAULT_TARGET,
    CONF_CAR_EFFICIENCY,
    CONF_CAR_KIND,
    CONF_CAR_LIMIT_ENTITY,
    CONF_CAR_PLUGGED_SENSOR,
    CONF_CAR_SOC_SENSOR,
    CONF_CAR_TRACKER,
    CONF_CAR_UPDATE_BUTTON,
    CONF_CHARGER_CHARGING_STATES,
    CONF_CHARGER_CONNECTED_STATES,
    CONF_CHARGER_MAX_AMPS,
    CONF_CHARGER_MIN_AMPS,
    CONF_CHARGER_PHASES,
    CONF_CHARGER_PLUGGED_SENSOR,
    CONF_CHARGER_POWER_SENSOR,
    CONF_CHARGER_STATE_SENSOR,
    CONF_CHARGER_SWITCH,
    CONF_MODE_AUTO,
    CONF_MODE_EXPORT,
    CONF_MODE_GRID_CHARGE,
    CONF_MODE_IDLE,
    CONF_MODE_SELF_USE,
    DEFAULT_CAR_CONSUMPTION,
    DEFAULT_CAR_MINIMUM,
)
from .inputs import float_state, is_on, power_kw, state_value
from .planner.cars import three_phase_kw
from .planner.models import BatteryIntent

INTENT_KEYS: dict[BatteryIntent, str] = {
    BatteryIntent.AUTO: CONF_MODE_AUTO,
    BatteryIntent.SELF_USE: CONF_MODE_SELF_USE,
    BatteryIntent.GRID_CHARGE: CONF_MODE_GRID_CHARGE,
    BatteryIntent.EXPORT: CONF_MODE_EXPORT,
    BatteryIntent.IDLE: CONF_MODE_IDLE,
}


def _domain(entity_id: str) -> str:
    """Domain of an entity, used to call its own action (select or input_select, ...)."""
    return entity_id.split(".", 1)[0]


class OwnContexts:
    """Remembers the contexts of service calls this integration made.

    A state change carrying one of these contexts was caused by us; any other
    change of a controlled entity is a manual change.
    """

    def __init__(self) -> None:
        self._ids: dict[str, datetime] = {}

    def new(self) -> Context:
        """Create and remember a context."""
        context = Context()
        now = dt_util.utcnow()
        self._ids[context.id] = now
        cutoff = now - timedelta(minutes=30)
        for key in [k for k, v in self._ids.items() if v < cutoff]:
            del self._ids[key]
        return context

    def is_ours(self, context: Context | None) -> bool:
        """Whether a context (or its parent) came from us."""
        if context is None:
            return False
        return context.id in self._ids or (
            context.parent_id is not None and context.parent_id in self._ids
        )


class ModeSelectBattery:
    """A battery controlled through a select entity with named modes."""

    def __init__(
        self, hass: HomeAssistant, config: Mapping[str, Any], contexts: OwnContexts
    ) -> None:
        self.hass = hass
        self.select: str = config[CONF_BATTERY_SELECT]
        self.soc_sensor: str = config[CONF_BATTERY_SOC_SENSOR]
        self.controller_switch: str | None = config.get(CONF_BATTERY_CONTROLLER_SWITCH) or None
        self.status_sensor: str | None = config.get(CONF_BATTERY_STATUS_SENSOR) or None
        self.busy_states = tuple(
            text.strip().casefold()
            for text in config.get(CONF_BATTERY_BUSY_STATES) or []
            if text.strip()
        )
        self.capacity_kwh = float(config[CONF_BATTERY_CAPACITY_KWH])
        self.min_soc = float(config.get(CONF_BATTERY_MIN_SOC, 15)) / 100
        self.max_soc = float(config.get(CONF_BATTERY_MAX_SOC, 90)) / 100
        self.max_charge_kw = float(config.get(CONF_BATTERY_MAX_CHARGE_KW, 3.0))
        self.max_discharge_kw = float(config.get(CONF_BATTERY_MAX_DISCHARGE_KW, 3.0))
        self.options: dict[BatteryIntent, str] = {
            intent: str(config[key]) for intent, key in INTENT_KEYS.items() if config.get(key)
        }
        self.contexts = contexts

    @property
    def intents(self) -> frozenset[BatteryIntent]:
        """Intents the planner may use (AUTO is only for handback)."""
        return frozenset(i for i in self.options if i is not BatteryIntent.AUTO)

    @property
    def own_mode_holds(self) -> bool:
        """Whether the battery's own mode has to stand in for a missing hold mode."""
        return BatteryIntent.IDLE not in self.options and BatteryIntent.AUTO in self.options

    def busy(self) -> bool:
        """Whether the battery reports a job of its own that must not be interrupted."""
        if self.status_sensor is None or not self.busy_states:
            return False
        status = (state_value(self.hass, self.status_sensor) or "").casefold()
        return any(text in status for text in self.busy_states)

    @property
    def available(self) -> bool:
        """Whether the battery reports a mode and a level."""
        return state_value(self.hass, self.select) is not None and self.soc() is not None

    def soc(self) -> float | None:
        """Charge level in percent."""
        return float_state(self.hass, self.soc_sensor)

    def stored_kwh(self) -> float | None:
        """Stored energy."""
        soc = self.soc()
        return None if soc is None else soc / 100 * self.capacity_kwh

    def current_intent(self) -> BatteryIntent | None:
        """Intent matching the select's current option."""
        current = state_value(self.hass, self.select)
        for intent, option in self.options.items():
            if option == current:
                return intent
        return None

    def current_option(self) -> str | None:
        """The select's current option."""
        return state_value(self.hass, self.select)

    async def async_apply(self, intent: BatteryIntent) -> bool:
        """Select the option for an intent. Returns whether a call was made."""
        option = self.options.get(intent)
        if option is None or self.current_option() == option:
            return False
        await self.hass.services.async_call(
            _domain(self.select),
            "select_option",
            {ATTR_ENTITY_ID: self.select, "option": option},
            blocking=True,
            context=self.contexts.new(),
        )
        return True

    def controller_on(self) -> bool | None:
        """Whether the battery's own controller is on."""
        return is_on(self.hass, self.controller_switch)

    async def async_set_controller(self, on: bool) -> None:
        """Switch the battery's own controller on or off."""
        if not self.controller_switch:
            return
        await self.hass.services.async_call(
            _domain(self.controller_switch),
            SERVICE_TURN_ON if on else SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: self.controller_switch},
            blocking=True,
            context=self.contexts.new(),
        )


@dataclass(slots=True)
class ChargerStatus:
    """Normalised charger state.

    ``connected`` is ``None`` when the charger cannot tell right now (its
    sensors are unavailable). Callers treat that as "no change".
    """

    available: bool
    connected: bool | None
    charging: bool
    switch_on: bool | None
    power_kw: float | None


CHARGING_POWER_KW = 0.5
"""Charger power above which a car counts as charging when no state says so."""


class SwitchCharger:
    """A charger started and stopped by a switch."""

    def __init__(
        self,
        hass: HomeAssistant,
        charger_id: str,
        name: str,
        config: Mapping[str, Any],
        contexts: OwnContexts,
    ) -> None:
        self.hass = hass
        self.charger_id = charger_id
        self.name = name
        self.switch: str = config[CONF_CHARGER_SWITCH]
        self.state_sensor: str | None = config.get(CONF_CHARGER_STATE_SENSOR) or None
        self.plugged_sensor: str | None = config.get(CONF_CHARGER_PLUGGED_SENSOR) or None
        self.connected_states = set(config.get(CONF_CHARGER_CONNECTED_STATES, []))
        self.charging_states = set(config.get(CONF_CHARGER_CHARGING_STATES, []))
        self.power_sensor: str | None = config.get(CONF_CHARGER_POWER_SENSOR) or None
        self.phases = int(config.get(CONF_CHARGER_PHASES, 3))
        self.max_amps = int(config.get(CONF_CHARGER_MAX_AMPS, 16))
        self.min_amps = int(config.get(CONF_CHARGER_MIN_AMPS, 6))
        self.contexts = contexts
        self.last_switch: datetime | None = None
        self.requested: bool | None = None
        """The switch state this integration last asked for."""

    @property
    def max_kw(self) -> float:
        """Highest charging power."""
        return three_phase_kw(self.max_amps, self.phases)

    @property
    def min_kw(self) -> float:
        """Lowest charging power the charger can run at."""
        return three_phase_kw(self.min_amps, self.phases)

    def entities(self) -> list[str]:
        """Entities the charger is read from."""
        return [e for e in (self.switch, self.plugged_sensor, self.state_sensor) if e]

    def status(self) -> ChargerStatus:
        """Read the charger.

        "Connected" comes from the plug sensor when there is one, otherwise
        from the state sensor. "Charging" comes from the state sensor, then the
        power sensor, then the switch. An unavailable sensor gives "unknown",
        never "unplugged".
        """
        switch_on = is_on(self.hass, self.switch)
        raw = state_value(self.hass, self.state_sensor) if self.state_sensor else None
        power = power_kw(self.hass, self.power_sensor)
        plugged = is_on(self.hass, self.plugged_sensor) if self.plugged_sensor else None
        connected: bool | None
        if plugged is not None:
            connected = plugged
        elif raw is not None:
            connected = raw in self.connected_states or raw in self.charging_states
        else:
            connected = None
        if raw is not None:
            charging = raw in self.charging_states
        elif power is not None:
            charging = power > CHARGING_POWER_KW
        else:
            charging = bool(switch_on) and connected is not False
        if connected is False:
            charging = False
        elif charging and connected is None:
            connected = True
        return ChargerStatus(
            available=connected is not None and switch_on is not None,
            connected=connected,
            charging=charging,
            switch_on=switch_on,
            power_kw=power,
        )

    async def async_set(self, on: bool) -> bool:
        """Turn charging on or off. Returns whether a call was made."""
        if is_on(self.hass, self.switch) == on:
            return False
        self.requested = on
        await self.hass.services.async_call(
            _domain(self.switch),
            SERVICE_TURN_ON if on else SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: self.switch},
            blocking=True,
            context=self.contexts.new(),
        )
        self.last_switch = dt_util.utcnow()
        return True


@dataclass(slots=True)
class CarStatus:
    """What we know about a car right now."""

    soc: float | None
    plugged: bool | None
    home: bool | None
    limit: float | None
    amps: float | None
    data_age: timedelta | None = None
    notes: list[str] = field(default_factory=list)


class Car:
    """A car, with or without its own integration."""

    def __init__(
        self,
        hass: HomeAssistant,
        car_id: str,
        name: str,
        config: Mapping[str, Any],
        contexts: OwnContexts,
    ) -> None:
        self.hass = hass
        self.car_id = car_id
        self.name = name
        self.manual = config.get(CONF_CAR_KIND) == CAR_MANUAL
        self.soc_sensor: str | None = config.get(CONF_CAR_SOC_SENSOR) or None
        self.plugged_sensor: str | None = config.get(CONF_CAR_PLUGGED_SENSOR) or None
        self.tracker: str | None = config.get(CONF_CAR_TRACKER) or None
        self.limit_entity: str | None = config.get(CONF_CAR_LIMIT_ENTITY) or None
        self.amps_entity: str | None = config.get(CONF_CAR_AMPS_ENTITY) or None
        self.update_button: str | None = config.get(CONF_CAR_UPDATE_BUTTON) or None
        self.charge_switch: str | None = config.get(CONF_CAR_CHARGE_SWITCH) or None
        self.capacity_kwh = float(config.get(CONF_CAR_CAPACITY_KWH, 60))
        self.efficiency = float(config.get(CONF_CAR_EFFICIENCY, 90)) / 100
        self.default_target = float(config.get(CONF_CAR_DEFAULT_TARGET, DEFAULT_CAR_MINIMUM))
        self.consumption_kwh_km = (
            float(config.get(CONF_CAR_CONSUMPTION, DEFAULT_CAR_CONSUMPTION)) / 100
        )
        self.default_energy = float(config.get(CONF_CAR_DEFAULT_ENERGY, 20))
        self.default_departure = _parse_time(config.get(CONF_CAR_DEFAULT_DEPARTURE)) or time(7, 0)
        self.charger_id: str | None = config.get(CONF_CAR_CHARGER) or None
        self.contexts = contexts

    @property
    def can_throttle(self) -> bool:
        """Whether the car's charging current can be set."""
        return self.amps_entity is not None

    def status(self) -> CarStatus:
        """Read the car's entities."""
        return CarStatus(
            soc=float_state(self.hass, self.soc_sensor),
            plugged=is_on(self.hass, self.plugged_sensor),
            home=is_on(self.hass, self.tracker),
            limit=float_state(self.hass, self.limit_entity),
            amps=float_state(self.hass, self.amps_entity),
        )

    def at_charger(self) -> bool:
        """Whether this car is known to be plugged in at home."""
        status = self.status()
        if not status.plugged:
            return False
        return status.home is not False

    async def async_set_amps(self, amps: int) -> None:
        """Set the car's charging current."""
        if not self.amps_entity:
            return
        await self.hass.services.async_call(
            _domain(self.amps_entity),
            "set_value",
            {ATTR_ENTITY_ID: self.amps_entity, "value": amps},
            blocking=True,
            context=self.contexts.new(),
        )

    async def async_set_charging(self, on: bool) -> bool:
        """Start or stop charging from the car's side. Returns whether a call was made."""
        if not self.charge_switch:
            return False
        await self.hass.services.async_call(
            _domain(self.charge_switch),
            SERVICE_TURN_ON if on else SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: self.charge_switch},
            blocking=True,
            context=self.contexts.new(),
        )
        return True

    async def async_force_update(self) -> bool:
        """Press the car's update button. Returns whether it was pressed."""
        if not self.update_button:
            return False
        await self.hass.services.async_call(
            _domain(self.update_button),
            "press",
            {ATTR_ENTITY_ID: self.update_button},
            blocking=True,
            context=self.contexts.new(),
        )
        return True


def _parse_time(value: Any) -> time | None:
    if isinstance(value, time):
        return value
    if isinstance(value, str):
        try:
            return time.fromisoformat(value)
        except ValueError:
            return None
    return None


parse_time_of_day = _parse_time
