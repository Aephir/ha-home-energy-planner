"""Work out who is expected home and what kind of day each slot is.

Live presence wins for the near future. Further ahead, household members are
expected home unless a calendar hint says otherwise, they are too far away to be
back by then, or someone said when the household returns.

On the first day of a trip the calendar decides, whoever is still home: they
can leave at any time that day. From the second day, someone who is home is
taken not to be on that trip.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta

from .load_forecast import DayKind, LoadContext, Occupancy

LIVE_PRESENCE_WINDOW = timedelta(hours=2)


@dataclass(frozen=True, slots=True)
class AwayHint:
    """A calendar event saying some people are probably away."""

    start: datetime
    end: datetime
    people: frozenset[str]
    place: str | None = None
    """What in the title made it a trip."""


@dataclass(frozen=True, slots=True)
class HouseholdState:
    """Presence and modes right now."""

    now: datetime
    home_now: Mapping[str, bool]
    """Household member id to whether they are home now."""

    guests_now: bool = False
    vacation: bool = False
    """Days off. Without known members it also means that the house is empty."""

    guest_mode: bool = False
    hints: Sequence[AwayHint] = field(default_factory=tuple)
    holidays: Collection[date] = field(default_factory=frozenset)
    leads: frozenset[str] = frozenset()
    """When all of these are away, the others are taken to be away too."""

    travel: Mapping[str, timedelta] = field(default_factory=dict)
    """The least time each member needs to get home from where they are."""

    return_at: datetime | None = None
    """When the household is back, as answered by someone. Counts while nobody is home."""


def day_kind(moment: datetime, holidays: Collection[date]) -> DayKind:
    """Weekend or holiday counts as an off day."""
    if moment.weekday() >= 5 or moment.date() in holidays:
        return DayKind.OFF
    return DayKind.WORKDAY


def _all_away(away: set[str], leads: frozenset[str], everyone: Collection[str]) -> set[str]:
    """Add the members who follow the leads."""
    return away | set(everyone) if leads and leads <= away else away


def _is_first_day(hint: AwayHint, now: datetime) -> bool:
    """Whether the trip starts today or later."""
    return now.date() <= hint.start.astimezone(now.tzinfo).date()


def expected_home(state: HouseholdState, moment: datetime) -> set[str]:
    """Household members expected home at ``moment``."""
    home_now = {person for person, home in state.home_now.items() if home}
    live = moment - state.now < LIVE_PRESENCE_WINDOW
    if live and not any(
        hint.start <= moment < hint.end and _is_first_day(hint, state.now) for hint in state.hints
    ):
        return home_now
    answered = state.return_at if not home_now else None
    if answered is not None and moment < answered:
        return set()
    away: set[str] = set()
    on_trip = False
    for hint in state.hints:
        if not hint.start <= moment < hint.end:
            continue
        people = set(hint.people)
        if hint.start <= state.now:
            if answered is not None:
                continue  # the answer replaces the calendar for the trip they are on
            on_trip = True
            if not _is_first_day(hint, state.now):
                people -= home_now
        away |= people
    named = set(away)
    away = _all_away(away, state.leads, state.home_now)
    if on_trip and not home_now & state.leads:
        away -= home_now - named  # the leads have left, and this member stayed
    away |= {
        person
        for person, travel in state.travel.items()
        if person not in home_now and moment < state.now + travel
    }
    return {p for p in (home_now if live else state.home_now) if p not in away}


def house_back(state: HouseholdState) -> datetime | None:
    """When someone is home again, if the house is empty for longer than a normal outing."""
    if not state.home_now or any(state.home_now.values()):
        return None
    soon = state.now + LIVE_PRESENCE_WINDOW
    if expected_home(state, soon):
        return None
    moments = [hint.end for hint in state.hints]
    moments += [state.now + travel for travel in state.travel.values()]
    if state.return_at is not None:
        moments.append(state.return_at)
    return next((m for m in sorted(moments) if m > soon and expected_home(state, m)), None)


def current_context(state: HouseholdState) -> LoadContext:
    """Load context right now by who really is home, to label measured consumption."""
    return slot_context(replace(state, hints=()), state.now)


def slot_context(state: HouseholdState, moment: datetime) -> LoadContext:
    """Load context for one slot (``moment`` in local time)."""
    kind = DayKind.OFF if state.vacation else day_kind(moment, state.holidays)
    home = expected_home(state, moment)
    if not state.home_now:
        occupancy = Occupancy.AWAY if state.vacation else Occupancy.HOME
    elif not home:
        occupancy = Occupancy.AWAY
    else:
        occupancy = Occupancy.HOME
    if occupancy is Occupancy.HOME and (
        state.guest_mode or (state.guests_now and moment - state.now < LIVE_PRESENCE_WINDOW)
    ):
        occupancy = Occupancy.GUESTS
    return LoadContext(kind, occupancy)


@dataclass(frozen=True, slots=True)
class PresenceHistory:
    """Who was home in the past, to label the history seed.

    ``changes`` maps each household member to their state changes, oldest
    first, as ``(time, home)``. Before the first recorded change of every
    member, only calendar hints say anything: a hint that covers every member
    means the house was empty; otherwise the occupancy is unknown.
    """

    changes: Mapping[str, Sequence[tuple[datetime, bool]]]
    guests: Sequence[tuple[datetime, bool]] = ()
    hints: Sequence[AwayHint] = ()
    leads: frozenset[str] = frozenset()

    @property
    def known_from(self) -> datetime | None:
        """Start of the period in which every member's presence is recorded."""
        if not self.changes or any(not rows for rows in self.changes.values()):
            return None
        return max(rows[0][0] for rows in self.changes.values())

    @staticmethod
    def _state_at(rows: Sequence[tuple[datetime, bool]], moment: datetime) -> bool | None:
        index = bisect_right([row[0] for row in rows], moment)
        return rows[index - 1][1] if index else None

    def occupancy(self, moment: datetime) -> Occupancy | None:
        """Occupancy at a past moment, or ``None`` when it is not known."""
        known = self.known_from
        if known is not None and moment >= known:
            home = any(self._state_at(rows, moment) for rows in self.changes.values())
            if not home:
                return Occupancy.AWAY
            if self.guests and self._state_at(self.guests, moment):
                return Occupancy.GUESTS
            return Occupancy.HOME
        people = set(self.changes)
        if people:
            away: set[str] = set()
            for hint in self.hints:
                if hint.start <= moment < hint.end:
                    away |= hint.people
            if people <= _all_away(away, self.leads, people):
                return Occupancy.AWAY
        return None
