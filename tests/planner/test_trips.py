"""Reading trips from calendar titles, and what they mean for who is home."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from custom_components.home_energy_planner.planner.arrival import fastest_return
from custom_components.home_energy_planner.planner.context import (
    AwayHint,
    HouseholdState,
    PresenceHistory,
    current_context,
    expected_home,
    house_back,
)
from custom_components.home_energy_planner.planner.load_forecast import Occupancy
from custom_components.home_energy_planner.planner.trips import (
    Places,
    Residents,
    parse_day,
    parse_groups,
    trip_end,
)

TZ = ZoneInfo("Europe/Copenhagen")
NAMES = {"a": "Anna", "b": "Bo Berg", "c": "Clara", "d": "Dan"}
GROUPS = parse_groups(["Kids = Clara, dan", ""], NAMES)
FILE = Path(__file__).parents[2] / "custom_components/home_energy_planner/places.json"
PLACES = Places(json.loads(FILE.read_text(encoding="utf-8")), "DK", 55.68, 12.57)
ALL = frozenset("abcd")


def at(day: int, hour: int = 0, month: int = 1) -> datetime:
    return datetime(2027, month, day, hour, tzinfo=TZ)


@pytest.mark.parametrize(
    ("title", "several_days", "people", "place"),
    [
        ("Anna in Lyon", False, "a", "Lyon"),
        ("Bo at BIO Lyon", False, "b", "Lyon"),
        ("Kids Costa Rica med A & B", True, "abcd", "Costa Rica"),
        ("B+A Paris", False, "ab", "Paris"),
        ("A/B i Rom", False, "ab", "Rom"),
        ("Anna&Bo Barcelona", False, "ab", "Barcelona"),
        ("Anna og Bo til Nice", False, "ab", "Nice"),
        ("Annas tur til Venedig", False, "a", "Venedig"),
        ("Tyskland", False, "", "Tyskland"),
        ("New York", False, "", "New York"),
        ("Nice middag", False, "", None),
        ("Nice", True, "", "Nice"),
        ("Essen hos mor", False, "", None),
        ("Kids hos Anna & Bo", True, "abcd", None),
        ("Anna til København", False, "a", None),
        ("Ferie i Danmark", True, "", None),
        ("Brunch & Bowl", False, "", None),
        ("Møde", False, "", None),
        ("KIDS COSTA RICA MED a & b", True, "abcd", "Costa Rica"),
        ("anna i new york", False, "a", "New York"),
        ("a OG b til rom", False, "ab", "Rom"),
        ("husk at male stuen", False, "", None),
        ("lille møde om tema", False, "", None),
        ("anna til lille", False, "a", "Lille"),
    ],
)
def test_titles(title: str, several_days: bool, people: str, place: str | None) -> None:
    found, rest = Residents(NAMES, GROUPS).split(title)
    assert found == frozenset(people)
    assert PLACES.find(rest, several_days) == place


def test_initials_must_be_clear() -> None:
    names = {"a": "Anna", "b": "Bo", "x": "Bente"}
    assert Residents(names).split("A & B Paris")[0] == frozenset()


@pytest.mark.parametrize("line", ["Kids", "Kids =", "= Anna", "Kids = Zoe"])
def test_bad_groups(line: str) -> None:
    with pytest.raises(ValueError, match=line):
        parse_groups([line], NAMES)


def test_trip_end() -> None:
    seven = time(7)
    assert trip_end(at(1), at(15), True, seven) == at(14, 7)
    assert trip_end(at(1), at(2), True, seven) == at(2)  # one day: away all of it
    assert trip_end(at(1, 9), at(3, 18), False, seven) == at(3, 18)


@pytest.mark.parametrize(
    ("text", "day"),
    [
        ("14", date(2027, 1, 14)),
        ("3", date(2027, 2, 3)),
        ("14/1", date(2027, 1, 14)),
        ("14.1.", date(2027, 1, 14)),
        ("2/1", date(2028, 1, 2)),
        ("14. jan", date(2027, 1, 14)),
        ("1 maj", date(2027, 5, 1)),
        ("+9", date(2027, 1, 14)),
        ("9 dage", date(2027, 1, 14)),
        ("2027-01-20", date(2027, 1, 20)),
        ("31/2", None),
        ("5 xyz", None),
        ("later", None),
        ("", None),
        ("99", None),
    ],
)
def test_parse_day(text: str, day: date | None) -> None:
    assert parse_day(text, date(2027, 1, 5)) == day


def test_fastest_return() -> None:
    assert fastest_return(0) == timedelta(0)
    assert 3.5 < fastest_return(1030) / timedelta(hours=1) < 5
    assert 13 < fastest_return(9500) / timedelta(hours=1) < 17


def household(now: datetime, home: str = "", **kwargs: object) -> HouseholdState:
    return HouseholdState(
        now=now,
        home_now={p: p in home for p in "abcd"},
        leads=frozenset("ab"),
        **kwargs,  # type: ignore[arg-type]
    )


def test_whole_family_trip() -> None:
    trip = [AwayHint(at(1), at(14, 7), ALL)]
    state = household(at(5, 12), hints=trip)
    assert not expected_home(state, at(6, 18))
    assert expected_home(state, at(14, 8)) == set(ALL)
    assert house_back(state) == at(14, 7)


def test_one_away_is_no_empty_house() -> None:
    state = household(at(5, 12), "bcd", hints=[AwayHint(at(4), at(8), frozenset("a"))])
    assert expected_home(state, at(6)) == set("bcd")
    assert house_back(state) is None


def test_the_others_follow_the_leads() -> None:
    both = [AwayHint(at(4), at(8), frozenset("a")), AwayHint(at(5), at(7), frozenset("b"))]
    assert not expected_home(household(at(5, 12), hints=both), at(6))
    # Clara stayed at home.
    assert expected_home(household(at(5, 12), "c", hints=both), at(6)) == {"c"}
    # A trip that has not started says nothing about who stays.
    assert not expected_home(household(at(3, 12), "cd", hints=both), at(6))


def test_home_overrides_the_calendar() -> None:
    trip = [AwayHint(at(4), at(8), ALL)]
    # First day: the calendar decides, also right now and just before midnight.
    first = household(at(4, 9), "abcd", hints=trip)
    assert not expected_home(first, at(4, 9))
    assert not expected_home(first, at(4, 18))
    evening = household(at(3, 23), "abcd", hints=trip)
    assert expected_home(evening, at(3, 23)) == set(ALL)
    assert not expected_home(evening, at(4))
    # What is measured is filed under who really is home.
    assert current_context(first).occupancy is Occupancy.HOME
    assert current_context(household(at(4, 9), hints=trip)).occupancy is Occupancy.AWAY
    # Clara stays: only the others leave.
    some = [AwayHint(at(4), at(8), frozenset("a"))]
    assert expected_home(household(at(4, 9), "abc", hints=some), at(4, 9)) == set("bc")
    # Second day: those at home did not go.
    assert expected_home(household(at(5, 9), "bc", hints=trip), at(6)) == set("bc")


def test_distance_without_a_calendar() -> None:
    now = at(5, 12)
    state = household(now, travel=dict.fromkeys("abcd", fastest_return(9500)))
    assert not expected_home(state, now + timedelta(hours=12))
    assert expected_home(state, now + timedelta(hours=18)) == set(ALL)
    back = house_back(state)
    assert back is not None
    assert back > now + timedelta(hours=13)
    # At work, not far: a normal day.
    near = household(now, travel=dict.fromkeys("abcd", fastest_return(20)))
    assert expected_home(near, now + timedelta(hours=3)) == set(ALL)
    assert house_back(near) is None


def test_answered_return_replaces_the_running_trip() -> None:
    trips = [AwayHint(at(1), at(8), ALL), AwayHint(at(20), at(22), ALL)]
    state = household(at(5, 12), hints=trips, return_at=at(10, 7))
    assert not expected_home(state, at(9))
    assert expected_home(state, at(10, 8))
    assert not expected_home(state, at(21))
    assert house_back(state) == at(10, 7)
    assert expected_home(household(at(5, 12), "a", return_at=at(10, 7)), at(6)) == set(ALL)


def test_leads_in_history() -> None:
    hints = [AwayHint(at(1), at(3), frozenset("ab"))]
    empty = {p: [] for p in "abcd"}
    assert PresenceHistory(empty, hints=hints).occupancy(at(2)) is None
    history = PresenceHistory(empty, hints=hints, leads=frozenset("ab"))
    assert history.occupancy(at(2)) is Occupancy.AWAY
