"""Switches: master control, export, watchdog, and automation per part."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_WATCHDOG_ENABLED, DOMAIN
from .coordinator import HepConfigEntry, HepCoordinator
from .entity import BATTERY_DEVICE, HepEntity
from .store import RuntimeState

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HepConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the switches."""
    coordinator = entry.runtime_data

    def set_control(state: RuntimeState, value: bool) -> None:
        state.control = value

    def set_export(state: RuntimeState, value: bool) -> None:
        state.export_allowed = value

    def set_battery(state: RuntimeState, value: bool) -> None:
        state.battery_automation = value

    entities: list[SwitchEntity] = [
        StateSwitch(coordinator, "control", lambda s: s.control, set_control),
        StateSwitch(coordinator, "export_allowed", lambda s: s.export_allowed, set_export),
        WatchdogSwitch(coordinator),
    ]
    if coordinator.battery is not None:
        entities.append(
            StateSwitch(
                coordinator,
                "battery_automation",
                lambda s: s.battery_automation,
                set_battery,
                BATTERY_DEVICE,
            )
        )
    async_add_entities(entities)
    for car_id in coordinator.cars:
        async_add_entities([CarAutomationSwitch(coordinator, car_id)], config_subentry_id=car_id)


class StateSwitch(HepEntity, SwitchEntity):
    """A switch stored in the runtime state."""

    def __init__(
        self,
        coordinator: HepCoordinator,
        key: str,
        getter: Callable[[RuntimeState], bool],
        setter: Callable[[RuntimeState, bool], None],
        part: str | None = None,
    ) -> None:
        """Create the switch."""
        super().__init__(coordinator, key, part)
        self._getter = getter
        self._setter = setter

    @property
    def is_on(self) -> bool:
        """Current value."""
        return self._getter(self.coordinator.state)

    async def _async_set(self, value: bool) -> None:
        self._setter(self.coordinator.state, value)
        await self.coordinator.store.async_save()
        self.coordinator.request_replan()
        await self.coordinator.async_request_refresh()
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on."""
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off."""
        await self._async_set(False)


class CarAutomationSwitch(HepEntity, SwitchEntity):
    """Automatic charging of one car."""

    def __init__(self, coordinator: HepCoordinator, car_id: str) -> None:
        """Create the switch."""
        super().__init__(coordinator, "car_automation", car_id)
        self.car_id = car_id

    @property
    def is_on(self) -> bool:
        """Current value."""
        return self.coordinator.state.car(self.car_id).automation

    async def _async_set(self, value: bool) -> None:
        self.coordinator.state.car(self.car_id).automation = value
        await self.coordinator.store.async_save()
        self.coordinator.request_replan()
        await self.coordinator.async_request_refresh()
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on."""
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off."""
        await self._async_set(False)


class WatchdogSwitch(HepEntity, SwitchEntity):
    """Shows the safety watchdog. Turning it off needs the options flow."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: HepCoordinator) -> None:
        """Create the switch."""
        super().__init__(coordinator, "safety_watchdog")

    @property
    def is_on(self) -> bool:
        """Whether the watchdog is enabled."""
        return bool(self.coordinator.option(CONF_WATCHDOG_ENABLED))

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the watchdog."""
        entry = self.coordinator.entry
        self.hass.config_entries.async_update_entry(
            entry, options={**entry.options, CONF_WATCHDOG_ENABLED: True}
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Refuse: disabling needs a confirmation in the options."""
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="watchdog_needs_confirmation",
        )
