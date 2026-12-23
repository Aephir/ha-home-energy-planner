"""Charging target per car: a minimum level for cars that report one, else energy to add."""

from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import PERCENTAGE, UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import HepConfigEntry, HepCoordinator
from .entity import HepEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HepConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add one target number per car."""
    coordinator = entry.runtime_data
    for car_id, car in coordinator.cars.items():
        entity: NumberEntity = (
            CarEnergyNumber(coordinator, car_id)
            if car.manual
            else CarTargetNumber(coordinator, car_id)
        )
        async_add_entities([entity], config_subentry_id=car_id)


class CarTargetNumber(HepEntity, NumberEntity):
    """Minimum charge level the car must have by departure, whatever the price.

    Above it, up to the car's own charge limit, the car only charges when cheap.
    """

    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_mode = NumberMode.SLIDER

    def __init__(self, coordinator: HepCoordinator, car_id: str) -> None:
        """Create the number."""
        super().__init__(coordinator, "minimum_level", car_id)
        self.car_id = car_id

    @property
    def native_value(self) -> float:
        """Current target."""
        target = self.coordinator.state.car(self.car_id).target
        return target if target is not None else self.coordinator.cars[self.car_id].default_target

    async def async_set_native_value(self, value: float) -> None:
        """Set the target and replan."""
        self.coordinator.state.car(self.car_id).target = value
        await self.coordinator.store.async_save()
        self.coordinator.request_replan()
        await self.coordinator.async_request_refresh()
        self.async_write_ha_state()


class CarEnergyNumber(HepEntity, NumberEntity):
    """Energy to add before departure, for cars without a level sensor."""

    _attr_native_min_value = 0
    _attr_native_max_value = 150
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_device_class = NumberDeviceClass.ENERGY
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: HepCoordinator, car_id: str) -> None:
        """Create the number."""
        super().__init__(coordinator, "energy_to_add", car_id)
        self.car_id = car_id

    @property
    def native_value(self) -> float:
        """Energy to add."""
        energy = self.coordinator.state.car(self.car_id).energy_kwh
        return energy if energy is not None else self.coordinator.cars[self.car_id].default_energy

    async def async_set_native_value(self, value: float) -> None:
        """Set and replan."""
        self.coordinator.state.car(self.car_id).energy_kwh = value
        await self.coordinator.store.async_save()
        self.coordinator.request_replan()
        await self.coordinator.async_request_refresh()
        self.async_write_ha_state()
