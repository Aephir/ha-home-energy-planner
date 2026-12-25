"""Diagnostics download."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import CONF_NOTIFY_SERVICE
from .coordinator import HepConfigEntry

TO_REDACT = {
    CONF_NOTIFY_SERVICE,
    "tracker",
    "device_id",
    "persons",
    "leads",
    "name_groups",
    "latitude",
    "longitude",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: HepConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    state = coordinator.state
    plan = coordinator.plan
    people = {p: f"resident {i}" for i, p in enumerate(coordinator.trips.persons, 1)}

    def anonymous(key: str) -> str:
        day, home, hour = key.split("|")
        return f"{day}|{'+'.join(people.get(p, p) for p in home.split('+'))}|{hour}"

    return {
        "data": async_redact_data(dict(entry.data), TO_REDACT),
        "options": async_redact_data(dict(entry.options), TO_REDACT),
        "subentries": [
            {
                "type": sub.subentry_type,
                "data": async_redact_data(dict(sub.data), TO_REDACT),
            }
            for sub in entry.subentries.values()
        ],
        "summary": dict(coordinator.describe()),
        "runtime": {
            "control": state.control,
            "battery_automation": state.battery_automation,
            "export_allowed": state.export_allowed,
            "controller_was_on": state.controller_was_on,
            "cars": {k: v.mode for k, v in state.cars.items()},
            "bootstrapped": state.bootstrapped,
        },
        "plan": {
            "cost": plan.cost if plan else None,
            "baseline_cost": plan.baseline_cost if plan else None,
            "slots": coordinator.plan_attributes()[:16],
        },
        "would_do": coordinator.data.would_do,
        "price_forecast": (
            coordinator.forecaster.status(dt_util.utcnow()) if coordinator.forecaster else None
        ),
        "battery_control": {
            "battery_leads": coordinator.battery_leads,
            "expected_gain": coordinator.overrides.gain,
            "override_until": (
                coordinator.overrides.until.isoformat() if coordinator.overrides.until else None
            ),
            "reasons": coordinator.override_reasons,
        },
        "usage_by_people": {anonymous(k): v for k, v in state.usage_by_people.items()},
        "shadow": coordinator.shadow_summary(),
        "solar_correction": coordinator.solar_model.table(),
        "chargers": coordinator.data.chargers,
    }
