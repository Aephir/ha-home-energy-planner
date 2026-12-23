"""Home Energy Planner: plans the home battery and EV charging for the lowest cost."""

from __future__ import annotations

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    issue_registry as ir,
)
from homeassistant.helpers.typing import ConfigType

from .const import CONF_BUY_PRICE_SENSOR, CONF_WATCHDOG_ENABLED, DOMAIN, PLATFORMS
from .control import Controller
from .coordinator import HepConfigEntry, HepCoordinator
from .entity import device_info
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions."""
    async_setup_services(hass)
    return True


def update_watchdog_issue(hass: HomeAssistant, entry: HepConfigEntry) -> None:
    """Raise or clear the repair issue for a disabled watchdog."""
    issue_id = f"watchdog_disabled_{entry.entry_id}"
    if entry.options.get(CONF_WATCHDOG_ENABLED, True):
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=True,
        is_persistent=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key="watchdog_disabled",
        data={"entry_id": entry.entry_id},
    )


async def async_setup_entry(hass: HomeAssistant, entry: HepConfigEntry) -> bool:
    """Set up from a config entry."""
    buy_sensor = entry.data[CONF_BUY_PRICE_SENSOR]
    if hass.states.get(buy_sensor) is None:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="price_sensor_missing",
            translation_placeholders={"entity": buy_sensor},
        )
    coordinator = HepCoordinator(hass, entry)
    await coordinator.async_load()
    coordinator.controller = Controller(coordinator)
    entry.runtime_data = coordinator
    await coordinator.async_config_entry_first_refresh()
    coordinator.controller.async_start()
    coordinator.notifier.async_start()
    entry.async_on_unload(coordinator.controller.async_stop)
    entry.async_on_unload(coordinator.notifier.async_stop)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    update_watchdog_issue(hass, entry)
    entry.async_create_background_task(
        hass, coordinator.async_bootstrap(), f"{DOMAIN}_bootstrap", eager_start=False
    )

    async def _async_stop(_event: Event) -> None:
        """Hand the battery back while Home Assistant is down."""
        await coordinator.controller.async_handback(quiet=True)
        await coordinator.store.async_save()

    entry.async_on_unload(hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, _async_stop))
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, **device_info(coordinator)
    )
    coordinator.planner_device_id = device.id
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_reload(hass: HomeAssistant, entry: HepConfigEntry) -> None:
    """Reload after options or subentries change, keeping the battery under control."""
    entry.runtime_data.reloading = True
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: HepConfigEntry) -> bool:
    """Unload a config entry.

    The battery is handed back when the entry is disabled or removed, not when
    it only reloads after a settings change.
    """
    coordinator = entry.runtime_data
    if not coordinator.reloading:
        await coordinator.controller.async_handback()
    await coordinator.store.async_save()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: HepConfigEntry) -> None:
    """Delete stored state when the entry is removed."""
    from .store import StateStore  # noqa: PLC0415

    await StateStore(hass, entry.entry_id).async_remove()
