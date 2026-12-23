"""Sensors: plan status, costs, forecasts, and per car and charger."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfEnergy,
    UnitOfPower,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import HepConfigEntry, HepCoordinator
from .entity import BATTERY_DEVICE, HepEntity
from .planner.models import BatteryIntent

PARALLEL_UPDATES = 0

STATUS_OPTIONS = ["starting", "shadow", "paused", "no_prices", "active"]
CHARGER_OPTIONS = ["unavailable", "disconnected", "connected", "charging"]
PRICE_FORECAST_OPTIONS = ["weather", "recent_days"]
BATTERY_CONTROL_OPTIONS = ["battery", "override", "planner"]

type ValueFn = Callable[[HepCoordinator], Any]


@dataclass(frozen=True, kw_only=True)
class HepSensorDescription(SensorEntityDescription):
    """Sensor with a value function."""

    value_fn: ValueFn
    currency_unit: str | None = None
    """``"total"`` for a money amount, ``"per_kwh"`` for a price."""


def _round(value: float | None, digits: int = 3) -> float | None:
    return None if value is None else round(value, digits)


MAIN_SENSORS: tuple[HepSensorDescription, ...] = (
    HepSensorDescription(
        key="status",
        device_class=SensorDeviceClass.ENUM,
        options=STATUS_OPTIONS,
        value_fn=lambda c: c.data.status,
    ),
    HepSensorDescription(key="next_action", value_fn=lambda c: c.data.next_action[:255]),
    HepSensorDescription(
        key="planned_cost",
        device_class=SensorDeviceClass.MONETARY,
        currency_unit="total",
        suggested_display_precision=2,
        value_fn=lambda c: _round(c.plan.cost, 2) if c.plan else None,
    ),
    HepSensorDescription(
        key="planned_savings",
        device_class=SensorDeviceClass.MONETARY,
        currency_unit="total",
        suggested_display_precision=2,
        value_fn=lambda c: _round(c.plan.savings, 2) if c.plan else None,
    ),
    HepSensorDescription(
        key="sell_price",
        currency_unit="per_kwh",
        suggested_display_precision=3,
        value_fn=lambda c: _round(c.data.sell_now, 4),
    ),
    HepSensorDescription(
        key="load_forecast",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda c: _round(c.data.load_forecast_kw),
    ),
    HepSensorDescription(
        key="price_forecast",
        device_class=SensorDeviceClass.ENUM,
        options=PRICE_FORECAST_OPTIONS,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda c: (
            "weather" if c.forecaster is not None and c.forecaster.in_use else "recent_days"
        ),
    ),
    HepSensorDescription(
        key="peak_phase_current",
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda c: _round(c.data.peak_phase_a, 1),
    ),
)


def _battery_control(coordinator: HepCoordinator) -> str:
    """Who decides the battery mode right now."""
    if coordinator.controller.battery_busy(dt_util.utcnow()):
        return "battery"
    if not coordinator.battery_leads:
        return "planner"
    if coordinator.overrides.intent_at(dt_util.utcnow()) is not None:
        return "override"
    return "battery"


BATTERY_SENSORS: tuple[HepSensorDescription, ...] = (
    HepSensorDescription(
        key="battery_planned_mode",
        device_class=SensorDeviceClass.ENUM,
        options=[i.value for i in BatteryIntent],
        value_fn=lambda c: c.data.battery_planned,
    ),
    HepSensorDescription(
        key="battery_target_level",
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
        value_fn=lambda c: c.data.battery_target_soc,
    ),
    HepSensorDescription(
        key="battery_control",
        device_class=SensorDeviceClass.ENUM,
        options=BATTERY_CONTROL_OPTIONS,
        value_fn=_battery_control,
    ),
    HepSensorDescription(
        key="planner_advantage",
        device_class=SensorDeviceClass.MONETARY,
        currency_unit="total",
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=2,
        value_fn=lambda c: (
            c.shadow_summary()["planner_advantage"] if c.shadow.state.slots else None
        ),
    ),
    HepSensorDescription(
        key="wear_cost",
        currency_unit="per_kwh",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        suggested_display_precision=3,
        value_fn=lambda c: _round(c.wear_cost(), 4),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HepConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors."""
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = [PlanSensor(coordinator, d) for d in MAIN_SENSORS]
    if coordinator.battery is not None:
        entities += [PlanSensor(coordinator, d, BATTERY_DEVICE) for d in BATTERY_SENSORS]
    async_add_entities(entities)
    for car_id in coordinator.cars:
        async_add_entities(
            [CarSensor(coordinator, car_id, key) for key in CAR_KEYS],
            config_subentry_id=car_id,
        )
    for charger_id in coordinator.chargers:
        async_add_entities(
            [
                ChargerStateSensor(coordinator, charger_id),
                ChargerCarSensor(coordinator, charger_id),
            ],
            config_subentry_id=charger_id,
        )


class PlanSensor(HepEntity, SensorEntity):
    """A sensor computed from the coordinator."""

    entity_description: HepSensorDescription
    _unrecorded_attributes = frozenset({"plan", "would_do", "markup", "tariffs_now", "days"})

    def __init__(
        self,
        coordinator: HepCoordinator,
        description: HepSensorDescription,
        part: str | None = None,
    ) -> None:
        """Create the sensor."""
        super().__init__(coordinator, description.key, part)
        self.entity_description = description
        currency = coordinator.hass.config.currency
        if description.currency_unit == "total":
            self._attr_native_unit_of_measurement = currency
        elif description.currency_unit == "per_kwh":
            self._attr_native_unit_of_measurement = f"{currency}/{UnitOfEnergy.KILO_WATT_HOUR}"

    @property
    def native_value(self) -> Any:
        """Value from the description."""
        return self.entity_description.value_fn(self.coordinator)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """The whole plan on the cost sensor; what would be done on next action."""
        key = self.entity_description.key
        if key == "planned_cost":
            return {"plan": self.coordinator.plan_attributes()}
        if key == "next_action":
            return {"would_do": self.coordinator.data.would_do}
        if key == "battery_control":
            decision = self.coordinator.overrides
            return {
                "expected_gain": round(decision.gain, 2),
                "override_until": decision.until.isoformat() if decision.until else None,
                "overridden_slots": len(decision.intents),
                "reasons": self.coordinator.override_reasons,
                "battery_busy": self.coordinator.controller.battery_busy(dt_util.utcnow()),
            }
        if key == "planner_advantage":
            return self.coordinator.shadow_summary()
        if key == "price_forecast" and self.coordinator.forecaster is not None:
            return self.coordinator.forecaster.status(dt_util.utcnow())
        return None


CAR_KEYS = ("planned_start", "planned_energy", "expected_level", "charge_cost")


class CarSensor(HepEntity, SensorEntity):
    """Plan details for one car."""

    def __init__(self, coordinator: HepCoordinator, car_id: str, key: str) -> None:
        """Create the sensor."""
        super().__init__(coordinator, key, car_id)
        self.car_id = car_id
        self.key = key
        if key == "planned_start":
            self._attr_device_class = SensorDeviceClass.TIMESTAMP
        elif key == "planned_energy":
            self._attr_device_class = SensorDeviceClass.ENERGY
            self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
            self._attr_suggested_display_precision = 1
        elif key == "expected_level":
            self._attr_native_unit_of_measurement = PERCENTAGE
            self._attr_suggested_display_precision = 0
        else:
            self._attr_device_class = SensorDeviceClass.MONETARY
            self._attr_native_unit_of_measurement = coordinator.hass.config.currency
            self._attr_suggested_display_precision = 2

    @property
    def native_value(self) -> datetime | float | None:
        """Value from the car's plan."""
        view = self.coordinator.data.cars.get(self.car_id)
        if view is None:
            return None
        if self.key == "planned_start":
            return view.planned_start
        if self.key == "planned_energy":
            return round(view.planned_kwh, 2)
        if self.key == "expected_level":
            return None if view.expected_soc is None else round(view.expected_soc, 1)
        return round(view.planned_cost, 2)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Need, departure and shortfall on the energy sensor."""
        if self.key != "planned_energy":
            return None
        view = self.coordinator.data.cars.get(self.car_id)
        if view is None:
            return None
        return {
            "at_charger": view.at_charger,
            "need_kwh": round(view.need_kwh, 2),
            "shortfall_kwh": round(view.shortfall_kwh, 2),
            "departure": view.departure.isoformat() if view.departure else None,
        }


class ChargerStateSensor(HepEntity, SensorEntity):
    """Normalised charger state."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = CHARGER_OPTIONS

    def __init__(self, coordinator: HepCoordinator, charger_id: str) -> None:
        """Create the sensor."""
        super().__init__(coordinator, "charger_state", charger_id)
        self.charger_id = charger_id

    @property
    def native_value(self) -> str | None:
        """State."""
        view = self.coordinator.data.chargers.get(self.charger_id)
        return None if view is None else str(view["state"])


class ChargerCarSensor(HepEntity, SensorEntity):
    """Which car is at the charger."""

    def __init__(self, coordinator: HepCoordinator, charger_id: str) -> None:
        """Create the sensor."""
        super().__init__(coordinator, "charger_car", charger_id)
        self.charger_id = charger_id

    @property
    def native_value(self) -> str | None:
        """Car name, ``unknown``, or nothing."""
        view = self.coordinator.data.chargers.get(self.charger_id)
        if view is None or view["car"] is None:
            return None
        return str(view["car"])
