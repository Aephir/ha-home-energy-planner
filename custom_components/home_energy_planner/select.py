"""Charge mode per car."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CAR_MODES
from .coordinator import HepConfigEntry, HepCoordinator
from .entity import HepEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HepConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add one mode select per car."""
    coordinator = entry.runtime_data
    for car_id in coordinator.cars:
        async_add_entities([CarModeSelect(coordinator, car_id)], config_subentry_id=car_id)


class CarModeSelect(HepEntity, SelectEntity):
    """Smart, charge now, off, or manual."""

    _attr_options = CAR_MODES

    def __init__(self, coordinator: HepCoordinator, car_id: str) -> None:
        """Create the select."""
        super().__init__(coordinator, "charge_mode", car_id)
        self.car_id = car_id

    @property
    def current_option(self) -> str:
        """Current mode."""
        return self.coordinator.state.car(self.car_id).mode

    async def async_select_option(self, option: str) -> None:
        """Change mode and replan."""
        self.coordinator.state.car(self.car_id).mode = option
        await self.coordinator.store.async_save()
        self.coordinator.request_replan()
        await self.coordinator.async_request_refresh()
        self.async_write_ha_state()
