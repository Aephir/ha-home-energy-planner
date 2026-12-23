"""Replan button."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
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
    """Add the button."""
    async_add_entities([ReplanButton(entry.runtime_data)])


class ReplanButton(HepEntity, ButtonEntity):
    """Plan again now."""

    def __init__(self, coordinator: HepCoordinator) -> None:
        """Create the button."""
        super().__init__(coordinator, "replan")

    async def async_press(self) -> None:
        """Replan."""
        self.coordinator.request_replan()
        await self.coordinator.async_request_refresh()
