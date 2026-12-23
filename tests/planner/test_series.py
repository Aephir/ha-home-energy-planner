"""Tests for series parsing and resampling."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from custom_components.home_energy_planner.planner.series import (
    Interval,
    floor_slot,
    horizon_end,
    parse_series,
    parse_time,
    resample,
    slot_starts,
)

T0 = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)


def test_parse_time_variants() -> None:
    assert parse_time("2026-12-07T10:00:00Z") == T0
    assert parse_time(datetime(2026, 12, 7, 10, 0)) == T0
    assert parse_time("not a time") is None
    assert parse_time(42) is None


def test_start_end_value_strings_and_datetimes() -> None:
    raw = [
        {"start": "2026-12-07T10:00:00+00:00", "end": "2026-12-07T10:15:00+00:00", "value": 1.5},
        {"start": T0 + timedelta(minutes=15), "end": T0 + timedelta(minutes=30), "value": "2.5"},
        {"start": "bad", "value": 1},
        {"value": 3},
        "junk",
    ]
    result = parse_series(raw)
    assert [i.value for i in result] == [1.5, 2.5]
    assert result[1].end == T0 + timedelta(minutes=30)


def test_hourly_price_list_infers_end() -> None:
    raw = [{"hour": T0 + timedelta(hours=h), "price": float(h)} for h in range(3)]
    result = parse_series(raw)
    assert result[0].end - result[0].start == timedelta(hours=1)
    assert result[-1].end == T0 + timedelta(hours=3)


def test_solcast_shape_with_value_key() -> None:
    tz = ZoneInfo("Europe/Copenhagen")
    raw = [
        {
            "period_start": datetime(2026, 12, 7, 11, 0, tzinfo=tz),
            "pv_estimate": 1.0,
            "pv_estimate10": 0.2,
        },
        {
            "period_start": datetime(2026, 12, 7, 11, 30, tzinfo=tz),
            "pv_estimate": 2.0,
            "pv_estimate10": 0.4,
        },
    ]
    assert [i.value for i in parse_series(raw)] == [1.0, 2.0]
    assert [i.value for i in parse_series(raw, "pv_estimate10")] == [0.2, 0.4]
    assert parse_series(raw)[0].end - parse_series(raw)[0].start == timedelta(minutes=30)


def test_mapping_shape() -> None:
    raw = {
        "2026-12-07T10:00:00+00:00": 1000,
        "2026-12-07T11:00:00+00:00": 2000,
        "x": 1,
        "2026-12-07T12:00:00+00:00": None,
    }
    result = parse_series(raw)
    assert [i.value for i in result] == [1000.0, 2000.0]


def test_non_sequence_returns_empty() -> None:
    assert parse_series(None) == []
    assert parse_series("abc") == []


def test_resample_weighted_and_gaps() -> None:
    intervals = [
        Interval(T0, T0 + timedelta(hours=1), 4.0),
        Interval(T0 + timedelta(hours=1), T0 + timedelta(hours=1, minutes=10), 1.0),
    ]
    starts = slot_starts(T0 + timedelta(minutes=45), 3)
    values = resample(intervals, starts)
    assert values[0] == 4.0
    assert values[1] == 1.0
    assert values[2] is None
    assert horizon_end(intervals) == T0 + timedelta(hours=1, minutes=10)
    assert horizon_end([]) is None


def test_floor_slot() -> None:
    assert floor_slot(T0 + timedelta(minutes=29, seconds=5)) == T0 + timedelta(minutes=15)
