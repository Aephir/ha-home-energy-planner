"""Tests for price helpers."""

from __future__ import annotations

import pytest

from custom_components.home_energy_planner.planner.prices import (
    build_price_slots,
    car_value_price,
    percentile,
    sell_price,
    terminal_price,
)
from custom_components.home_energy_planner.planner.series import slot_starts

from .conftest import START, make_prices


def test_percentile() -> None:
    assert percentile([1, 2, 3, 4, 5], 0.5) == 3
    assert percentile([1, 2], 0.5) == 1.5
    assert percentile([3], 2) == 3
    with pytest.raises(ValueError, match="empty"):
        percentile([], 0.5)


def test_sell_price_passes_negative() -> None:
    assert sell_price(-0.2, 0.015) == pytest.approx(-0.215)
    assert sell_price(None, 0.015) is None


def test_build_price_slots_stops_at_gap() -> None:
    starts = slot_starts(START, 4)
    slots = build_price_slots(starts, [1.0, 2.0, None, 3.0], [0.5, None, 1.0, 1.0], 0.01)
    assert len(slots) == 2
    assert slots[0].sell == pytest.approx(0.49)
    assert slots[1].sell is None
    assert build_price_slots(starts, [1.0] * 4, None, 0.0)[0].sell is None


def test_car_value_price_slides_with_fill() -> None:
    history = [float(i) for i in range(101)]
    assert car_value_price(history, 0.0) == pytest.approx(30)
    assert car_value_price(history, 1.0) == pytest.approx(5)
    assert car_value_price(history, 0.5) == pytest.approx(17.5)
    assert car_value_price([], 0.5) is None


def test_terminal_price() -> None:
    assert terminal_price([], 0.9) == 0.0
    assert terminal_price(make_prices([1, 2, 3, 4]), 1.0) == pytest.approx(1.5)


def test_estimate_prices_from_recent_days() -> None:
    from datetime import timedelta

    from custom_components.home_energy_planner.planner.prices import estimate_prices

    target = START + timedelta(days=2)
    history = {
        target - timedelta(days=1): 1.0,
        target - timedelta(days=2): 3.0,
        target - timedelta(days=3): 2.0,
    }
    slots = estimate_prices(history, [target, target + timedelta(minutes=15)])
    assert len(slots) == 1  # stops at the first slot without history
    assert slots[0].estimated
    assert slots[0].buy == pytest.approx(2.0 * 1.1)
    assert estimate_prices({}, [target]) == []
