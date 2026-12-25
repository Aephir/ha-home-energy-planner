"""Read trips from calendar titles: is it a trip, and who is away.

A title counts as a trip when it names a country, a region or a larger city
that is not close to home. Everything happens locally with the list in
``places.json``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
import re
from typing import Any

from .arrival import straight_km

NEAR_KM = 100.0
"""A place closer than this is no trip: people come home at night."""

MAX_WORDS = 5
_WORD = re.compile(r"\w+(?:['’]\w+)?")
_BEFORE_PLACE = frozenset({"i", "til", "fra", "in", "to", "from", "via"})
_JOINERS = r"(?:\s*(?:&|\+|/|,|og|and|u\.)\s*)"
_INITIALS = re.compile(rf"(?<!\w)[^\W\d_](?:{_JOINERS}[^\W\d_])+(?!\w)", re.IGNORECASE)


def _words(text: str) -> list[str]:
    return _WORD.findall(text)


class Places:
    """Place names, and which of them are far enough from home to be a trip."""

    def __init__(
        self,
        data: Mapping[str, Any],
        country: str | None = None,
        latitude: float | None = None,
        longitude: float | None = None,
    ) -> None:
        """``country`` and the position are those of the home."""
        self._names: dict[tuple[str, ...], str] = {}
        unsure = set(data.get("ambiguous", ()))
        self._unsure: set[str] = set()
        for name, (code, lat, lon) in data.get("places", {}).items():
            if lat is None:
                if code == country:
                    continue
            elif (
                latitude is not None
                and longitude is not None
                and straight_km(latitude, longitude, lat, lon) < NEAR_KM
            ):
                continue
            key = tuple(_words(name.lower()))
            if key and len(key) <= MAX_WORDS:
                self._names.setdefault(key, name)
                if name in unsure:
                    self._unsure.add(name)

    def __len__(self) -> int:
        """Number of names."""
        return len(self._names)

    def find(self, title: str, several_days: bool = False) -> str | None:
        """The first place in a title.

        Names are matched as whole words in upper or lower case. A name
        that is also an ordinary word or a first name needs a word such as "i",
        "til" or "in" before it, unless the event lasts several days.
        """
        words = _words(title.lower())
        for start in range(len(words)):
            for length in range(min(MAX_WORDS, len(words) - start), 0, -1):
                name = self._names.get(tuple(words[start : start + length]))
                if name is None:
                    continue
                before = words[start - 1] if start else ""
                if name in self._unsure and not several_days and before not in _BEFORE_PLACE:
                    continue
                return name
        return None


@dataclass(frozen=True, slots=True)
class Residents:
    """How calendar titles refer to the residents."""

    names: Mapping[str, str]
    """Resident id to name."""

    groups: Mapping[str, frozenset[str]] = field(default_factory=dict)
    """Other names in lower case, such as a word for all the children, to resident ids."""

    def split(self, title: str) -> tuple[frozenset[str], str]:
        """Residents named in a title, and the title without their names.

        Finds full and first names, group names, and joined initials that each
        fit exactly one resident, such as "A & B" or "B+A".
        """
        found: set[str] = set()
        rest = title
        labels: dict[str, set[str]] = {}
        for person, name in self.names.items():
            if words := _words(name):
                labels.setdefault(words[0].lower(), set()).add(person)
                labels.setdefault(name.strip().lower(), set()).add(person)
        for label, people in self.groups.items():
            labels.setdefault(label.lower(), set()).update(people)
        for label in sorted(labels, key=len, reverse=True):
            # A name may carry a genitive s: "Annas tur".
            pattern = re.compile(rf"(?<!\w){re.escape(label)}(?:['’]?s)?(?!\w)", re.IGNORECASE)
            rest, count = pattern.subn(" · ", rest)
            if count:
                found |= labels[label]
        for match in list(_INITIALS.finditer(rest)):
            letters = [w.lower() for w in _words(match.group()) if len(w) == 1]
            fits = [
                [p for p, name in self.names.items() if name.strip().lower().startswith(letter)]
                for letter in letters
            ]
            if all(len(options) == 1 for options in fits):
                found |= {options[0] for options in fits}
                rest = rest.replace(match.group(), " · ")
        return frozenset(found), rest


def parse_groups(lines: Iterable[str], names: Mapping[str, str]) -> dict[str, frozenset[str]]:
    """Read lines such as ``Kids = Anna, Bo`` with the residents' names.

    Raises ``ValueError`` for a line that cannot be read.
    """
    by_name: dict[str, str] = {}
    for person, name in names.items():
        by_name[name.strip().lower()] = person
        if words := _words(name):
            by_name.setdefault(words[0].lower(), person)
    groups: dict[str, frozenset[str]] = {}
    for line in lines:
        if not line.strip():
            continue
        label, separator, members = line.partition("=")
        people = [m.strip().lower() for m in members.split(",") if m.strip()]
        if (
            not separator
            or not label.strip()
            or not people
            or any(p not in by_name for p in people)
        ):
            raise ValueError(line)
        groups[label.strip().lower()] = frozenset(by_name[p] for p in people)
    return groups


def trip_end(start: datetime, end: datetime, all_day: bool, home_at: time) -> datetime:
    """When people are back. A trip in whole days ends on its last day at ``home_at``."""
    if not all_day or end - start < timedelta(hours=36):
        return end
    last = (end - timedelta(hours=12)).date()
    return datetime.combine(last, home_at, tzinfo=end.tzinfo)


_MONTHS = (
    ("jan",), ("feb",), ("mar",), ("apr",), ("maj", "may"), ("jun",),
    ("jul",), ("aug",), ("sep",), ("okt", "oct"), ("nov",), ("dec",),
)  # fmt: skip


def parse_day(text: str, today: date) -> date | None:
    """Read a typed day: "14", "14/1", "14. jan", "2027-01-14", or "+9" for days from today."""
    text = text.strip().lower()
    if match := re.fullmatch(r"\+\s*(\d{1,3})(?:\s*\w+)?|(\d{1,3})\s*(?:dage?|days?)", text):
        return today + timedelta(days=int(match.group(1) or match.group(2)))
    try:
        if match := re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text):
            return date(*(int(g) for g in match.groups()))
        month: int | None = None
        if match := re.fullmatch(r"(\d{1,2})\s*[/.\-]\s*(\d{1,2})\.?", text):
            month = int(match.group(2))
        elif match := re.fullmatch(r"(\d{1,2})\.?\s*([a-zæøå]{3,})\.?", text):
            month = next(
                (i for i, m in enumerate(_MONTHS, 1) if match.group(2).startswith(m)), None
            )
            if month is None:
                return None
        elif not (match := re.fullmatch(r"(\d{1,2})\.?", text)):
            return None
        day = int(match.group(1))
        if month is not None:
            found = date(today.year, month, day)
            return found if found >= today else date(today.year + 1, month, day)
        for ahead in range(62):
            candidate = today + timedelta(days=ahead)
            if candidate.day == day:
                return candidate
    except ValueError:
        return None
    return None
