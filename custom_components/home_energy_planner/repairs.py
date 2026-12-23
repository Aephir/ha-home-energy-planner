"""Repair flows."""

from __future__ import annotations

from typing import Any

from homeassistant.components.repairs import ConfirmRepairFlow, RepairsFlow, RepairsFlowResult
from homeassistant.core import HomeAssistant
import probatio

from .const import CONF_WATCHDOG_ENABLED


class EnableWatchdogFlow(RepairsFlow):
    """Turn the safety watchdog back on."""

    def __init__(self, entry_id: str) -> None:
        """Remember the entry."""
        self.entry_id = entry_id

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> RepairsFlowResult:
        """Start."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Confirm and enable."""
        if user_input is not None:
            entry = self.hass.config_entries.async_get_entry(self.entry_id)
            if entry is not None:
                self.hass.config_entries.async_update_entry(
                    entry, options={**entry.options, CONF_WATCHDOG_ENABLED: True}
                )
            return self.async_create_entry(data={})
        return self.async_show_form(step_id="confirm", data_schema=probatio.Schema({}))


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create the fix flow for an issue."""
    if issue_id.startswith("watchdog_disabled") and data and data.get("entry_id"):
        return EnableWatchdogFlow(str(data["entry_id"]))
    return ConfirmRepairFlow()
