"""Shared helpers for planner tests."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from custom_components.home_energy_planner.planner.models import SLOT, PriceSlot

START = datetime(2026, 12, 7, 0, 0, tzinfo=UTC)


def make_prices(buy: list[float], sell_offset: float = 0.5) -> list[PriceSlot]:
    """Price slots from a list of buy prices; sell is buy minus an offset."""
    return [PriceSlot(START + SLOT * i, b, b - sell_offset) for i, b in enumerate(buy)]


@pytest.fixture
def start() -> datetime:
    """Fixed start time."""
    return START
