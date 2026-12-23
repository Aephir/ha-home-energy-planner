"""Read values and series from Home Assistant states."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any

from homeassistant.const import STATE_HOME, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfPower
from homeassistant.core import HomeAssistant, State

from .planner.series import Interval, parse_series

BAD_STATES = {STATE_UNAVAILABLE, STATE_UNKNOWN, "", None}


def usable(state: State | None) -> bool:
    """Whether a state holds a real value."""
    return state is not None and state.state not in BAD_STATES


def float_state(hass: HomeAssistant, entity_id: str | None) -> float | None:
    """Numeric state, or ``None``."""
    if not entity_id:
        return None
    state = hass.states.get(entity_id)
    if not usable(state):
        return None
    assert state is not None
    try:
        return float(state.state)
    except ValueError:
        return None


def power_kw(hass: HomeAssistant, entity_id: str | None) -> float | None:
    """Power sensor value in kW, whatever its unit."""
    value = float_state(hass, entity_id)
    if value is None or entity_id is None:
        return None
    state = hass.states.get(entity_id)
    assert state is not None
    unit = state.attributes.get("unit_of_measurement")
    if unit == UnitOfPower.WATT:
        return value / 1000
    if unit == UnitOfPower.MEGA_WATT:
        return value * 1000
    return value


def is_on(hass: HomeAssistant, entity_id: str | None) -> bool | None:
    """On/off (or home/away) state, ``None`` when unknown."""
    if not entity_id:
        return None
    state = hass.states.get(entity_id)
    if not usable(state):
        return None
    assert state is not None
    return state.state in (STATE_ON, STATE_HOME, "true", "True")


def state_value(hass: HomeAssistant, entity_id: str | None) -> str | None:
    """Raw state string, ``None`` when unavailable."""
    if not entity_id:
        return None
    state = hass.states.get(entity_id)
    if not usable(state):
        return None
    assert state is not None
    return state.state


def series_from_state(state: State | None, value_key: str | None = None) -> list[Interval]:
    """Collect every time series found in a state's attributes.

    Overlapping intervals from different attributes (for example ``today`` and
    ``tomorrow`` lists that share a day) are merged, keeping the first one.
    """
    if state is None:
        return []
    found: dict[datetime, Interval] = {}
    for key, value in state.attributes.items():
        if key in ("friendly_name", "unit_of_measurement", "icon", "device_class"):
            continue
        if not isinstance(value, list | tuple | dict):
            continue
        for interval in parse_series(value, value_key):
            found.setdefault(interval.start, interval)
    return sorted(found.values(), key=lambda i: i.start)


def series_from_entities(
    hass: HomeAssistant, entity_ids: Iterable[str], value_key: str | None = None
) -> list[Interval]:
    """Merge series from several entities (e.g. today's and tomorrow's)."""
    found: dict[datetime, Interval] = {}
    for entity_id in entity_ids:
        for interval in series_from_state(hass.states.get(entity_id), value_key):
            found.setdefault(interval.start, interval)
    return sorted(found.values(), key=lambda i: i.start)


def attribute(hass: HomeAssistant, entity_id: str | None, name: str) -> Any:
    """One attribute of an entity."""
    if not entity_id:
        return None
    state = hass.states.get(entity_id)
    return None if state is None else state.attributes.get(name)
