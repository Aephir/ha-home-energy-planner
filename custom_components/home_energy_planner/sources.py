"""Slow-changing inputs fetched through actions: calendars and history."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
import logging
from typing import Any

from homeassistant.const import STATE_HOME, STATE_ON
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .planner.context import AwayHint, PresenceHistory
from .planner.models import SLOT
from .planner.series import floor_slot, parse_time
from .planner.trips import Places, Residents, trip_end

_LOGGER = logging.getLogger(__name__)
REFRESH = timedelta(hours=1)
CALENDAR_DAYS = 3


@dataclass(slots=True)
class AwayCalendar:
    """A calendar whose events mean some people are probably away."""

    entity_id: str
    people: frozenset[str]
    keywords: tuple[str, ...]
    places: bool = False
    """Also count events that name a country or a city far from home."""


@dataclass(frozen=True, slots=True)
class TripReader:
    """Turns calendar events into away hints."""

    places: Places | None = None
    residents: Residents | None = None
    home_at: time = time(7)
    """When people are expected back on the last day of a trip entered in whole days."""

    def read(self, calendar: AwayCalendar, event: dict[str, Any]) -> AwayHint | None:
        """The hint in an event, or ``None`` when it is no trip."""
        start, end = _event_time(event.get("start")), _event_time(event.get("end"))
        if not start or not end or end <= start:
            return None
        title = str(event.get("summary", ""))
        people, rest = self.residents.split(title) if self.residents else (frozenset(), title)
        reason = next((k for k in calendar.keywords if k in title.lower()), None)
        if reason is None and calendar.places and self.places is not None:
            reason = self.places.find(rest, several_days=end - start >= timedelta(hours=36))
        if reason is None and (calendar.keywords or calendar.places):
            return None
        if not people:
            people = calendar.people
        if not people and self.residents:
            people = frozenset(self.residents.names)
        if not people:
            return None
        whole_days = len(str(event.get("start"))) == 10
        back = trip_end(start, end, whole_days, self.home_at)
        return AwayHint(start, back, people, reason)


def trip_words(value: Any) -> list[str]:
    """Words from a list of tags; commas also separate words."""
    parts = value if isinstance(value, list) else [value or ""]
    return [word.strip() for part in parts for word in str(part).split(",") if word.strip()]


@dataclass(slots=True)
class SourceCache:
    """Cached results, refreshed at most once an hour."""

    hints: list[AwayHint] = field(default_factory=list)
    holidays: set[date] = field(default_factory=set)
    fetched: datetime | None = None


def _event_time(value: Any) -> datetime | None:
    if isinstance(value, date) and not isinstance(value, datetime):
        return dt_util.start_of_local_day(value)
    if isinstance(value, str) and len(value) == 10:
        parsed = dt_util.parse_date(value)
        return dt_util.start_of_local_day(parsed) if parsed else None
    return parse_time(value)


async def _get_events(
    hass: HomeAssistant, entity_ids: Sequence[str], start: datetime, end: datetime
) -> dict[str, list[dict[str, Any]]]:
    if not entity_ids:
        return {}
    try:
        response = await hass.services.async_call(
            "calendar",
            "get_events",
            {
                "entity_id": list(entity_ids),
                "start_date_time": start.isoformat(),
                "end_date_time": end.isoformat(),
            },
            blocking=True,
            return_response=True,
        )
    except HomeAssistantError as err:
        _LOGGER.debug("Calendar read failed: %s", err)
        return {}
    result: dict[str, list[dict[str, Any]]] = {}
    if isinstance(response, dict):
        for entity_id, value in response.items():
            events = value.get("events") if isinstance(value, dict) else None
            if isinstance(events, list):
                result[entity_id] = [e for e in events if isinstance(e, dict)]
    return result


async def _away_hints(
    hass: HomeAssistant,
    away_calendars: Sequence[AwayCalendar],
    start: datetime,
    end: datetime,
    trips: TripReader | None = None,
) -> list[AwayHint]:
    trips = trips or TripReader()
    hints: list[AwayHint] = []
    calendars = list({c.entity_id: None for c in away_calendars})
    events = await _get_events(hass, calendars, start, end)
    for calendar in away_calendars:
        for event in events.get(calendar.entity_id, []):
            if hint := trips.read(calendar, event):
                hints.append(hint)
    return hints


async def _holidays(
    hass: HomeAssistant, holiday_calendar: str | None, start: datetime, end: datetime
) -> set[date]:
    holidays: set[date] = set()
    if holiday_calendar:
        found = await _get_events(hass, [holiday_calendar], start, end)
        for event in found.get(holiday_calendar, []):
            event_start = _event_time(event.get("start"))
            if event_start:
                holidays.add(dt_util.as_local(event_start).date())
    return holidays


async def async_refresh_sources(
    hass: HomeAssistant,
    cache: SourceCache,
    away_calendars: Sequence[AwayCalendar],
    holiday_calendar: str | None,
    force: bool = False,
    trips: TripReader | None = None,
) -> SourceCache:
    """Refresh calendars if the cache is old."""
    now = dt_util.utcnow()
    if not force and cache.fetched is not None and now - cache.fetched < REFRESH:
        return cache
    start = now - timedelta(hours=12)
    end = now + timedelta(days=CALENDAR_DAYS)
    hints = await _away_hints(hass, away_calendars, start, end, trips)
    holidays = await _holidays(hass, holiday_calendar, start, end)
    cache.hints = hints
    cache.holidays = holidays
    cache.fetched = now
    return cache


async def async_history_load(
    hass: HomeAssistant,
    sensors: Sequence[str],
    days: int,
    end: datetime | None,
) -> list[tuple[datetime, float]]:
    """Hourly mean of the sum of power sensors from long-term statistics.

    Returns ``(local hour start, kW)``.
    """
    if not sensors:
        return []
    try:
        from homeassistant.components.recorder.statistics import (  # noqa: PLC0415
            statistics_during_period,
        )
        from homeassistant.helpers.recorder import get_instance  # noqa: PLC0415
    except ImportError:  # pragma: no cover - recorder is part of core
        return []
    stop = end or dt_util.utcnow()
    start = stop - timedelta(days=days)
    try:
        rows = await get_instance(hass).async_add_executor_job(
            statistics_during_period,
            hass,
            start,
            stop,
            set(sensors),
            "hour",
            {"power": "kW"},
            {"mean"},
        )
    except (HomeAssistantError, KeyError) as err:
        _LOGGER.warning("Could not read load history: %s", err)
        return []
    totals: dict[float, list[float]] = {}
    for sensor in sensors:
        for row in rows.get(sensor, []):
            mean = row.get("mean")
            begin = row.get("start")
            if mean is None or begin is None:
                continue
            totals.setdefault(float(begin), []).append(float(mean))
    result = []
    for begin, values in sorted(totals.items()):
        if len(values) != len(sensors):
            continue
        moment = dt_util.as_local(dt_util.utc_from_timestamp(begin))
        result.append((moment, sum(values)))
    return result


def _changes(states: Sequence[State], on_state: str) -> list[tuple[datetime, bool]]:
    rows: list[tuple[datetime, bool]] = []
    for state in states:
        value = state.state == on_state
        if not rows or rows[-1][1] != value:
            rows.append((state.last_changed, value))
    return rows


async def async_past_presence(
    hass: HomeAssistant,
    persons: Sequence[str],
    guests_entity: str | None,
    away_calendars: Sequence[AwayCalendar],
    holiday_calendar: str | None,
    start: datetime,
    end: datetime,
    trips: TripReader | None = None,
    leads: frozenset[str] = frozenset(),
) -> tuple[PresenceHistory, set[date]]:
    """Who was home between ``start`` and ``end``, and which days were holidays.

    Presence comes from the recorder's state history (which usually only goes
    back a few days) and, before that, from past events in the away calendars.
    """
    entity_ids = [*persons, *([guests_entity] if guests_entity else [])]
    states: dict[str, list[State]] = {}
    if entity_ids:
        try:
            from homeassistant.components.recorder.history import (  # noqa: PLC0415
                get_significant_states,
            )
            from homeassistant.helpers.recorder import get_instance  # noqa: PLC0415

            result = await get_instance(hass).async_add_executor_job(
                lambda: get_significant_states(
                    hass,
                    start,
                    end,
                    entity_ids,
                    significant_changes_only=False,
                    minimal_response=False,
                    no_attributes=True,
                )
            )
            states = {k: [v for v in rows if isinstance(v, State)] for k, rows in result.items()}
        except (HomeAssistantError, KeyError, ImportError) as err:
            _LOGGER.warning("Could not read presence history: %s", err)
    changes = {person: _changes(states.get(person, []), STATE_HOME) for person in persons}
    guests = _changes(states.get(guests_entity, []), STATE_ON) if guests_entity else []
    hints = await _away_hints(hass, away_calendars, start, end, trips)
    holidays = await _holidays(hass, holiday_calendar, start, end)
    return PresenceHistory(changes, guests, hints, leads), holidays


async def async_price_history(
    hass: HomeAssistant, entity_id: str, start: datetime, end: datetime
) -> dict[datetime, float]:
    """Past buy prices per 15 minute slot, from the recorded states of the price sensor.

    Used once, so that prices beyond the known horizon can be estimated right
    after installation instead of after a week of running.
    """
    try:
        from homeassistant.components.recorder.history import (  # noqa: PLC0415
            get_significant_states,
        )
        from homeassistant.helpers.recorder import get_instance  # noqa: PLC0415

        result = await get_instance(hass).async_add_executor_job(
            lambda: get_significant_states(
                hass,
                start,
                end,
                [entity_id],
                significant_changes_only=False,
                minimal_response=False,
                no_attributes=True,
            )
        )
    except (HomeAssistantError, KeyError, ImportError) as err:
        _LOGGER.warning("Could not read price history: %s", err)
        return {}
    changes: list[tuple[datetime, float]] = []
    for row in result.get(entity_id, []):
        if not isinstance(row, State):
            continue
        try:
            changes.append((row.last_changed, float(row.state)))
        except ValueError:
            continue
    prices: dict[datetime, float] = {}
    for index, (moment, value) in enumerate(changes):
        until = changes[index + 1][0] if index + 1 < len(changes) else end
        slot = floor_slot(moment)
        while slot < until:
            if slot >= start:
                prices[slot] = value
            slot += SLOT
    return prices
