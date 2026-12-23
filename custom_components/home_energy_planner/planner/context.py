"""Work out who is expected home and what kind of day each slot is.

Live presence wins for the near future. Further ahead, household members are
expected home unless a calendar hint says otherwise. Calendar hints are not
taken as fact for the present: someone who is home now is home.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from .load_forecast import DayKind, LoadContext, Occupancy

LIVE_PRESENCE_WINDOW = timedelta(hours=2)


@dataclass(frozen=True, slots=True)
class AwayHint:
    """A calendar event saying some people are probably away."""

    start: datetime
    end: datetime
    people: frozenset[str]


@dataclass(frozen=True, slots=True)
class HouseholdState:
    """Presence and modes right now."""

    now: datetime
    home_now: Mapping[str, bool]
    """Household member id to whether they are home now."""

    guests_now: bool = False
    vacation: bool = False
    guest_mode: bool = False
    hints: Sequence[AwayHint] = field(default_factory=tuple)
    holidays: Collection[date] = field(default_factory=frozenset)


def day_kind(moment: datetime, holidays: Collection[date]) -> DayKind:
    """Weekend or holiday counts as an off day."""
    if moment.weekday() >= 5 or moment.date() in holidays:
        return DayKind.OFF
    return DayKind.WORKDAY


def expected_home(state: HouseholdState, moment: datetime) -> set[str]:
    """Household members expected home at ``moment``."""
    if state.vacation:
        return set()
    if moment - state.now < LIVE_PRESENCE_WINDOW:
        return {person for person, home in state.home_now.items() if home}
    away: set[str] = set()
    for hint in state.hints:
        if hint.start <= moment < hint.end:
            away |= hint.people
    return {person for person in state.home_now if person not in away}


def slot_context(state: HouseholdState, moment: datetime) -> LoadContext:
    """Load context for one slot (``moment`` in local time)."""
    kind = day_kind(moment, state.holidays)
    home = expected_home(state, moment)
    if not home and not state.home_now:
        occupancy = Occupancy.HOME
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
            if people <= away:
                return Occupancy.AWAY
        return None
