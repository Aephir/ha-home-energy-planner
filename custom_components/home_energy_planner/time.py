"""Daily departure time per car."""

from __future__ import annotations

from datetime import time

from homeassistant.components.time import TimeEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .adapters import parse_time_of_day
from .coordinator import HepConfigEntry, HepCoordinator
from .entity import HepEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HepConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add one departure time per car."""
    coordinator = entry.runtime_data
    for car_id in coordinator.cars:
        async_add_entities([DepartureTime(coordinator, car_id)], config_subentry_id=car_id)


class DepartureTime(HepEntity, TimeEntity):
    """When the car must be charged by, every day."""

    def __init__(self, coordinator: HepCoordinator, car_id: str) -> None:
        """Create the entity."""
        super().__init__(coordinator, "departure", car_id)
        self.car_id = car_id

    @property
    def native_value(self) -> time:
        """Departure time."""
        stored = parse_time_of_day(self.coordinator.state.car(self.car_id).departure)
        return stored or self.coordinator.cars[self.car_id].default_departure

    async def async_set_value(self, value: time) -> None:
        """Set and replan."""
        self.coordinator.state.car(self.car_id).departure = value.isoformat()
        await self.coordinator.store.async_save()
        self.coordinator.request_replan()
        await self.coordinator.async_request_refresh()
        self.async_write_ha_state()
