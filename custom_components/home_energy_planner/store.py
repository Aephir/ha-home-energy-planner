"""Persistent runtime state and learned data.

Learned data is keyed to the site, not to any device, so swapping the inverter
or battery through the reconfigure flow keeps it.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN, MODE_SMART, STORAGE_VERSION


@dataclass(slots=True)
class CarState:
    """User-controlled state of one car."""

    automation: bool = True
    mode: str = MODE_SMART
    target: float | None = None
    """Target charge level in percent (cars with a level sensor)."""

    energy_kwh: float | None = None
    """Energy to add (cars without a level sensor)."""

    departure: str | None = None
    """Daily departure time as HH:MM:SS."""

    departure_override: str | None = None
    """One-off departure as ISO datetime."""

    paused_until: str | None = None
    manual_until: str | None = None
    """Manual override; an empty string means until unplugged."""


@dataclass(slots=True)
class RuntimeState:
    """Everything that must survive a restart."""

    control: bool = False
    battery_automation: bool = True
    export_allowed: bool = True
    battery_paused_until: str | None = None
    battery_manual_until: str | None = None
    """Manual battery override; an empty string means until handed back."""

    all_paused_until: str | None = None
    cars: dict[str, CarState] = field(default_factory=dict)
    controller_was_on: bool | None = None
    """Whether the battery's own controller was on before takeover."""

    quiet_takeover: bool = False
    """The last handback was automatic (shutdown, no prices): take over again silently."""

    battery_busy_seen: str | None = None
    """When the battery last reported a job of its own (a full charge, for example)."""

    load_model: dict[str, Any] = field(default_factory=dict)
    solar_model: dict[str, Any] = field(default_factory=dict)
    bootstrapped: bool = False
    price_history: dict[str, float] = field(default_factory=dict)
    last_force_update: dict[str, str] = field(default_factory=dict)
    notification_tags: list[str] = field(default_factory=list)
    """Notification tags shown on phones, so they can be cleared after a restart."""

    price_model: dict[str, Any] | None = None
    """The fitted price forecast model."""

    return_at: str | None = None
    """When the household is back, as answered by someone."""

    return_ask_after: str | None = None
    """Do not ask for the day of return before this; empty string once asked."""

    usage_by_people: dict[str, list[float]] = field(default_factory=dict)
    """House load by day kind, who is home and hour: average kW and number of quarters."""

    shadow: dict[str, Any] | None = None
    """Running totals of the actual cost and the full planner's cost."""

    def car(self, car_id: str) -> CarState:
        """Return (and create) the state of one car."""
        if car_id not in self.cars:
            self.cars[car_id] = CarState()
        return self.cars[car_id]


def parse_dt(value: str | None) -> datetime | None:
    """Parse a stored datetime."""
    if not value:
        return None
    return dt_util.parse_datetime(value)


def is_paused(value: str | None, now: datetime) -> bool:
    """Whether a pause-until value lies ahead."""
    until = parse_dt(value)
    return until is not None and until > now


class StateStore:
    """Loads and saves :class:`RuntimeState`."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}")
        self.state = RuntimeState()

    async def async_load(self) -> RuntimeState:
        """Load the state from disk."""
        data = await self._store.async_load()
        if data:
            cars = {
                car_id: CarState(**{k: v for k, v in value.items() if k in CarState.__slots__})
                for car_id, value in data.get("cars", {}).items()
                if isinstance(value, dict)
            }
            fields = {k: v for k, v in data.items() if k in RuntimeState.__slots__ and k != "cars"}
            self.state = RuntimeState(**fields, cars=cars)
        return self.state

    def async_schedule_save(self) -> None:
        """Save soon, batching rapid changes."""
        self._store.async_delay_save(lambda: asdict(self.state), 10)

    async def async_save(self) -> None:
        """Save now."""
        await self._store.async_save(asdict(self.state))

    async def async_remove(self) -> None:
        """Delete the file (when the entry is removed)."""
        await self._store.async_remove()
