"""Base entity and device helpers."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import HepCoordinator

BATTERY_DEVICE = "battery"


def device_info(coordinator: HepCoordinator, part: str | None = None) -> DeviceInfo:
    """Device for the planner itself, the battery, or a subentry."""
    entry = coordinator.entry
    if part is None:
        return DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Home Energy Planner",
            model="Planner",
            entry_type=DeviceEntryType.SERVICE,
        )
    if part == BATTERY_DEVICE:
        return DeviceInfo(
            identifiers={(DOMAIN, f"{entry.entry_id}_{BATTERY_DEVICE}")},
            name=f"{entry.title} battery",
            manufacturer="Home Energy Planner",
            model="Battery control",
            entry_type=DeviceEntryType.SERVICE,
            **_via(coordinator),
        )
    return DeviceInfo(
        identifiers={(DOMAIN, f"{entry.entry_id}_{part}")},
        name=coordinator.subentry_name(part),
        manufacturer="Home Energy Planner",
        model="Car" if part in coordinator.cars else "Charger",
        entry_type=DeviceEntryType.SERVICE,
        **_via(coordinator),
    )


def _via(coordinator: HepCoordinator) -> DeviceInfo:
    """Link to the planner device, registered during setup."""
    if coordinator.planner_device_id is None:
        return DeviceInfo()
    return DeviceInfo(via_device_id=coordinator.planner_device_id)


class HepEntity(CoordinatorEntity[HepCoordinator]):
    """Base for all entities of the integration."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: HepCoordinator, key: str, part: str | None = None) -> None:
        """Initialise with a translation key and an optional part (battery or subentry)."""
        super().__init__(coordinator)
        self.part = part
        suffix = f"{part}_{key}" if part else key
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{suffix}"
        self._attr_translation_key = key
        self._attr_device_info = device_info(coordinator, part)

    @property
    def available(self) -> bool:
        """Entities follow the coordinator."""
        return super().available
