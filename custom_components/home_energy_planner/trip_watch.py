"""Trips: who is away, and asking for the day of return when no calendar says it."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from homeassistant.util import dt as dt_util

from .const import (
    CONF_ASK_RETURN_KM,
    CONF_NAME_GROUPS,
    CONF_PERSONS,
    CONF_RETURN_TIME,
)
from .notifications import REPLY
from .planner.arrival import fastest_return, straight_km
from .planner.trips import Places, Residents, parse_day, parse_groups
from .sources import TripReader
from .store import parse_dt

if TYPE_CHECKING:
    from .coordinator import HepCoordinator

_LOGGER = logging.getLogger(__name__)
TOPIC = "return_day"
AFTER_TRIP = timedelta(hours=24)
"""Do not ask this long after a trip should have ended: people may be on their way."""

_CHOICES = [
    ("today", "Today"),
    ("tomorrow", "Tomorrow"),
    (REPLY, "Another day…"),
    ("ask3", "Ask again in 3 days"),
    ("ask7", "Ask again in a week"),
]


def _load_places() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(
        Path(__file__).with_name("places.json").read_text(encoding="utf-8")
    )
    return data


class TripWatch:
    """Reads trips and keeps the answered day of return."""

    def __init__(self, coordinator: HepCoordinator) -> None:
        """Set up; :meth:`async_setup` loads the place names."""
        self.coordinator = coordinator
        self.hass = coordinator.hass
        self.reader = TripReader()
        self._was_home = True
        coordinator.notifier.register(TOPIC, self._answer)

    @property
    def persons(self) -> list[str]:
        """The residents."""
        return list(self.coordinator.config.get(CONF_PERSONS) or [])

    @property
    def return_time(self) -> time:
        """When people are expected on the day of return."""
        return dt_util.parse_time(str(self.coordinator.option(CONF_RETURN_TIME))) or time(7)

    async def async_setup(self) -> None:
        """Load the place names if a calendar needs them."""
        names = {p: self._name(p) for p in self.persons}
        lines = self.coordinator.options.get(CONF_NAME_GROUPS) or []
        try:
            groups = parse_groups(lines, names)
        except ValueError as err:
            _LOGGER.warning("Could not read a group of names: %s", err)
            groups = {}
        places = None
        if any(calendar.places for calendar in self.coordinator.away_calendars):
            data = await self.hass.async_add_executor_job(_load_places)
            config = self.hass.config
            places = Places(data, config.country, config.latitude, config.longitude)
        self.reader = TripReader(places, Residents(names, groups), self.return_time)

    def _name(self, person: str) -> str:
        state = self.hass.states.get(person)
        return state.name if state else person.partition(".")[2].replace("_", " ")

    # ------------------------------------------------------------- positions

    def distances(self) -> dict[str, float]:
        """Straight distance from home in km of each resident with a known position."""
        config = self.hass.config
        result: dict[str, float] = {}
        for person in self.persons:
            state = self.hass.states.get(person)
            lat = state.attributes.get("latitude") if state else None
            lon = state.attributes.get("longitude") if state else None
            if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
                result[person] = straight_km(lat, lon, config.latitude, config.longitude)
        return result

    def travel(self) -> dict[str, timedelta]:
        """The least time each resident needs to get home."""
        return {person: fastest_return(km) for person, km in self.distances().items()}

    # ------------------------------------------------------------- return day

    @property
    def return_at(self) -> datetime | None:
        """The answered return, if it lies ahead."""
        value = parse_dt(self.coordinator.state.return_at)
        return value if value is not None and value > dt_util.utcnow() else None

    async def async_check(self, now: datetime) -> None:
        """Forget old answers, and ask for the day of return when nothing else says it."""
        persons = self.persons
        if not persons:
            return
        state = self.coordinator.state
        presence = [self.hass.states.get(p) for p in persons]
        if any(s is not None and s.state == "home" for s in presence):
            if not self._was_home or state.return_ask_after is not None:
                self._was_home = True
                if state.return_at or state.return_ask_after is not None:
                    state.return_at = state.return_ask_after = None
                    self._changed()
                await self.coordinator.notifier.async_clear(TOPIC)
            return
        self._was_home = False
        if any(s is None or s.state in ("unknown", "unavailable") for s in presence):
            return
        if state.return_at:
            if self.return_at is None:
                state.return_at = None
                state.return_ask_after = (now + AFTER_TRIP).isoformat()
                self._changed()
            return
        trip = [h for h in self.coordinator.sources.hints if h.start <= now < h.end]
        if trip:
            until = (max(h.end for h in trip) + AFTER_TRIP).isoformat()
            if self.coordinator.house_empty_by_calendar(now) and state.return_ask_after != until:
                state.return_ask_after = until
                self._changed()
        if state.return_ask_after == "":
            return  # asked already
        after = parse_dt(state.return_ask_after)
        if after is not None and after > now:
            return
        limit = float(self.coordinator.option(CONF_ASK_RETURN_KM))
        distances = self.distances()
        if limit <= 0 or len(distances) < len(persons) or min(distances.values()) < limit:
            return
        state.return_ask_after = ""
        self._changed()
        await self._ask()

    async def _ask(self, problem: str = "") -> None:
        await self.coordinator.notifier.async_send(
            TOPIC,
            "When are you home again?",
            f"{problem}Everyone is far away and no calendar says when you are back. "
            "For another day, type for example 14, 14/1 or +9 for days from now.",
            _CHOICES,
        )

    async def async_set_return(self, value: datetime | None) -> None:
        """Store the return, and plan with it."""
        state = self.coordinator.state
        state.return_at = value.isoformat() if value and value > dt_util.utcnow() else None
        self._changed()
        await self.coordinator.async_request_refresh()

    async def _answer(self, topic: str, choice: str) -> None:
        now = dt_util.now()
        state = self.coordinator.state
        day: date | None = None
        if choice in ("ask3", "ask7"):
            state.return_ask_after = (now + timedelta(days=int(choice[3:]))).isoformat()
            self._changed()
            return
        if choice == "again":
            state.return_ask_after = ""
            await self.async_set_return(None)
            await self._ask()
            return
        if choice == "today":
            day = now.date()
        elif choice == "tomorrow":
            day = now.date() + timedelta(days=1)
        elif choice.startswith(f"{REPLY}:"):
            day = parse_day(choice.partition(":")[2], now.date())
        if day is None:
            await self._ask("That was not a day I could read. ")
            return
        soonest = max(self.travel().values(), default=timedelta())
        at = max(
            datetime.combine(day, self.return_time, tzinfo=now.tzinfo),
            now + max(soonest, timedelta(minutes=1)),
        )
        await self.async_set_return(at)
        await self.coordinator.notifier.async_send(
            TOPIC,
            "Return noted",
            f"The planner expects you home on {at.day}/{at.month} at {at:%H:%M}.",
            [("again", "Change")],
        )

    def _changed(self) -> None:
        self.coordinator.store.async_schedule_save()
        self.coordinator.request_replan()

    # ------------------------------------------------------------- shown

    def attributes(self) -> dict[str, Any]:
        """The trips read from the calendars, for the entity."""
        return {
            "trips": [
                {
                    "start": dt_util.as_local(h.start).isoformat(),
                    "back": dt_util.as_local(h.end).isoformat(),
                    "people": sorted(self._name(p) for p in h.people),
                    "place": h.place,
                }
                for h in sorted(self.coordinator.sources.hints, key=lambda h: h.start)
            ]
        }
