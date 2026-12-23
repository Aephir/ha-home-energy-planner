"""Binary sensors: fuse overload, battery command mismatch, car and charger state."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.components.binary_sensor.const import BinarySensorDeviceClass
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import HepConfigEntry, HepCoordinator
from .entity import BATTERY_DEVICE, HepEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HepConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the binary sensors."""
    coordinator = entry.runtime_data
    entities: list[BinarySensorEntity] = [FuseOverloadSensor(coordinator)]
    if coordinator.battery is not None:
        entities.append(BatteryMismatchSensor(coordinator))
    async_add_entities(entities)
    for car_id in coordinator.cars:
        async_add_entities([CarAtChargerSensor(coordinator, car_id)], config_subentry_id=car_id)
    for charger_id in coordinator.chargers:
        async_add_entities(
            [ManualOverrideSensor(coordinator, charger_id)], config_subentry_id=charger_id
        )


class FuseOverloadSensor(HepEntity, BinarySensorEntity):
    """On while a phase is above the watchdog limit."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator: HepCoordinator) -> None:
        """Create the sensor."""
        super().__init__(coordinator, "fuse_overload")

    @property
    def is_on(self) -> bool:
        """Overload now."""
        return self.coordinator.data.fuse_overload


class BatteryMismatchSensor(HepEntity, BinarySensorEntity):
    """On when the battery did not take the requested mode."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: HepCoordinator) -> None:
        """Create the sensor."""
        super().__init__(coordinator, "battery_mismatch", BATTERY_DEVICE)

    @property
    def is_on(self) -> bool:
        """Mismatch now."""
        return self.coordinator.data.battery_mismatch


class CarAtChargerSensor(HepEntity, BinarySensorEntity):
    """On when the car is known to be at a charger."""

    _attr_device_class = BinarySensorDeviceClass.PLUG

    def __init__(self, coordinator: HepCoordinator, car_id: str) -> None:
        """Create the sensor."""
        super().__init__(coordinator, "at_charger", car_id)
        self.car_id = car_id

    @property
    def is_on(self) -> bool:
        """At a charger."""
        view = self.coordinator.data.cars.get(self.car_id)
        return bool(view and view.at_charger)


class ManualOverrideSensor(HepEntity, BinarySensorEntity):
    """On while someone has taken manual control of the charger."""

    def __init__(self, coordinator: HepCoordinator, charger_id: str) -> None:
        """Create the sensor."""
        super().__init__(coordinator, "manual_override", charger_id)
        self.charger_id = charger_id

    @property
    def is_on(self) -> bool:
        """Override active."""
        view = self.coordinator.data.chargers.get(self.charger_id)
        return bool(view and view["override"])
