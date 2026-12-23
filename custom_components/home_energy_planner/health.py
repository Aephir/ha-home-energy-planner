"""Watch the inputs, so nothing fails silently.

When an input stays unavailable for a while, the planner says so: one alert
notification and one repair issue list every missing input together with what
the planner assumes instead. Both are cleared when the inputs are back. The
fuse watchdog's phase sensors have their own, faster alert in the controller.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from homeassistant.helpers import issue_registry as ir

from .const import (
    CONF_BUY_PRICE_SENSOR,
    CONF_LOAD_POWER_SENSOR,
    CONF_SOLAR_FORECAST_SENSORS,
    CONF_SPOT_PRICE_SENSOR,
    DOMAIN,
)
from .inputs import usable

if TYPE_CHECKING:
    from .coordinator import HepCoordinator

UNAVAILABLE_GRACE = timedelta(minutes=10)
"""How long an input may be unavailable before the planner says so."""


class HealthMonitor:
    """Tracks unavailable inputs and reports them."""

    def __init__(self, coordinator: HepCoordinator) -> None:
        self.coordinator = coordinator
        self.hass = coordinator.hass
        self._since: dict[str, datetime] = {}
        self._reported: tuple[str, ...] = ()
        self.problems: list[str] = []
        """What is unavailable and what the planner does instead, for entities."""

    def _missing(self, entity_id: str | None) -> bool:
        return bool(entity_id) and not usable(self.hass.states.get(str(entity_id)))

    def _checks(self) -> dict[str, str]:
        """Each unavailable input with what the planner assumes instead."""
        coordinator = self.coordinator
        config = coordinator.config
        found: dict[str, str] = {}
        buy = config.get(CONF_BUY_PRICE_SENSOR)
        if self._missing(buy):
            found[str(buy)] = (
                f"Buy price ({buy}): the last plan is used while it lasts; after that the "
                "battery goes back to its own automatic mode and cars charge right away."
            )
        spot = config.get(CONF_SPOT_PRICE_SENSOR)
        if self._missing(spot):
            found[str(spot)] = f"Spot price ({spot}): exported power is valued at nothing."
        load = config.get(CONF_LOAD_POWER_SENSOR)
        if self._missing(load):
            found[str(load)] = (
                f"House consumption ({load}): learning is paused; the forecast is used instead."
            )
        solar = [s for s in config.get(CONF_SOLAR_FORECAST_SENSORS) or [] if self._missing(s)]
        if solar:
            found["solar"] = f"Solar forecast ({', '.join(solar)}): planning with no solar."
        forecaster = coordinator.forecaster
        if forecaster is not None and forecaster.problem:
            found["price_forecast"] = (
                f"Price forecast ({forecaster.problem}): prices that are not published yet "
                "are estimated from the same time on recent days."
            )
        battery = coordinator.battery
        if battery is not None:
            gone = [e for e in (battery.select, battery.soc_sensor) if self._missing(e)]
            if gone:
                found["battery"] = (
                    f"Battery ({', '.join(gone)}): planning without the battery; its mode is "
                    "left as it is."
                )
        for charger in coordinator.chargers.values():
            gone = [e for e in charger.entities() if self._missing(e)]
            if gone:
                found[f"charger_{charger.charger_id}"] = (
                    f"Charger {charger.name} ({', '.join(gone)}): the car at it is kept as "
                    "it was, and the charger is not switched until it is back."
                )
        assignments = coordinator.controller.assignments()
        for car_id, car in coordinator.cars.items():
            if car.manual or car_id not in assignments.values():
                continue
            if self._missing(car.soc_sensor):
                found[f"car_{car_id}"] = (
                    f"{car.name} charge level ({car.soc_sensor}): planning with the car's "
                    "default energy."
                )
        return found

    async def async_check(self, now: datetime) -> None:
        """Report inputs that have been unavailable for a while."""
        coordinator = self.coordinator
        found = self._checks()
        for key in list(self._since):
            if key not in found:
                del self._since[key]
        for key in found:
            self._since.setdefault(key, now)
        due = sorted(k for k in found if now - self._since[k] >= UNAVAILABLE_GRACE)
        self.problems = [found[k] for k in due]
        if tuple(due) == self._reported:
            return
        self._reported = tuple(due)
        issue_id = f"inputs_unavailable_{coordinator.entry.entry_id}"
        if not due:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            await coordinator.notifier.async_clear("health", alert=True)
            return
        text = "\n".join(f"• {p}" for p in self.problems)
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="inputs_unavailable",
            translation_placeholders={"problems": text},
        )
        await coordinator.notifier.async_send(
            "health",
            "Energy planner is missing inputs",
            text,
            alert=True,
        )
