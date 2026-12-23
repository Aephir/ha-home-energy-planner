"""Tests for the weather-based price forecast, with the web services faked."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
import math
from typing import Any
from unittest.mock import AsyncMock, patch

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.home_energy_planner.planner.price_model import SOLAR_SITES, WIND_SITES
from custom_components.home_energy_planner.price_forecast import (
    ARCHIVE_URL,
    EDS_URL,
    FORECAST_URL,
    MIN_SCORED,
    TARIFF_URL,
    PriceForecaster,
)

FEES = 0.123
MARKUP = 0.1


def _tariff_now(local_hour: int) -> float:
    return 0.9 if 17 <= local_hour < 21 else 0.1


def _tariff_new(local_hour: int) -> float:
    """From the change: winter tariffs, a much dearer peak."""
    return 1.5 if 17 <= local_hour < 21 else 0.3


def _change(now: datetime) -> datetime:
    """Local midnight after ``now``, when the grid tariff changes."""
    local = dt_util.as_local(now)
    return (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)


def _record(owner: str, note: str, start: datetime, end: datetime | None, prices: list[float]):
    row: dict[str, Any] = {
        "ChargeOwner": owner,
        "ChargeTypeCode": "C1",
        "Note": note,
        "ValidFrom": start.strftime("%Y-%m-%dT%H:%M:%S"),
        "ValidTo": end.strftime("%Y-%m-%dT%H:%M:%S") if end else None,
    }
    for hour, price in enumerate(prices, start=1):
        row[f"Price{hour}"] = price
    return row


def _tariff_records(now: datetime) -> dict[str, Any]:
    old = datetime(2020, 1, 1)
    change = _change(now).replace(tzinfo=None)
    flat_fee = [FEES / 3] + [None] * 23
    return {
        "records": [
            _record("Right", "Nettarif C", old, change, [_tariff_now(h) for h in range(24)]),
            _record("Right", "Nettarif C", change, None, [_tariff_new(h) for h in range(24)]),
            _record("Other", "Nettarif C time", old, None, [0.2] * 6 + [0.5] * 18),
            *(
                _record("Energinet", note, old, None, flat_fee)
                for note in ("Transmissions nettarif", "Systemtarif", "Elafgift")
            ),
        ]
    }


def _speed(hour: datetime) -> float:
    i = hour.timestamp() / 3600
    return 30 + 20 * math.sin(i / 17) + 10 * math.sin(i / 5)


def _spot(hour: datetime) -> float:
    local = dt_util.as_local(hour).hour
    return 2.0 - 0.03 * _speed(hour) + (0.5 if 17 <= local < 20 else 0.0)


def _hours(start: datetime, end: datetime) -> list[datetime]:
    first = start.replace(minute=0, second=0, microsecond=0)
    return [first + timedelta(hours=i) for i in range(int((end - first).total_seconds() // 3600))]


def _eds(start: datetime, end: datetime) -> dict[str, Any]:
    return {
        "records": [
            {"TimeUTC": h.strftime("%Y-%m-%dT%H:%M:%S"), "DayAheadPriceDKK": _spot(h) * 1000}
            for h in _hours(start, end)
        ]
    }


def _meteo(hours: list[datetime], variable: str, count: int, value: Any) -> list[dict[str, Any]]:
    times = [h.strftime("%Y-%m-%dT%H:%M") for h in hours]
    return [{"hourly": {"time": times, variable: [value(h) for h in hours]}} for _ in range(count)]


def _mock(aioclient_mock: AiohttpClientMocker, now: datetime, history: datetime) -> None:
    aioclient_mock.get(EDS_URL, json=_eds(history, now + timedelta(days=2)))
    aioclient_mock.get(TARIFF_URL, json=_tariff_records(now))
    archive = _hours(history, now)
    future = _hours(now - timedelta(days=2), now + timedelta(days=4))
    for url, hours, suffix in (
        (ARCHIVE_URL, archive, "_previous_day2"),
        (FORECAST_URL, future, ""),
    ):
        wind = "wind_speed_100m" + suffix
        solar = "shortwave_radiation" + suffix
        aioclient_mock.get(
            f"{url}?hourly={wind}", json=_meteo(hours, wind, len(WIND_SITES), _speed)
        )
        aioclient_mock.get(
            f"{url}?hourly={solar}", json=_meteo(hours, solar, len(SOLAR_SITES), lambda h: 0.0)
        )


def _true_buy(hour: datetime, now: datetime) -> float:
    local = dt_util.as_local(hour)
    tariff = _tariff_new if local >= _change(now) else _tariff_now
    return 1.25 * (_spot(hour) + tariff(local.hour) + FEES) + MARKUP


def _buy(now: datetime) -> dict[datetime, float]:
    """Three days of quarter-hour buy prices: spot and tariffs with VAT, plus a markup."""
    result = {}
    for hour in _hours(now - timedelta(days=3), now):
        for quarter in range(4):
            result[hour + timedelta(minutes=15 * quarter)] = _true_buy(hour, now)
    return result


async def test_forecaster_fits_and_estimates(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    now = dt_util.utcnow()
    _mock(aioclient_mock, now, now - timedelta(days=400))
    forecaster = PriceForecaster(hass, "DK2", None)
    assert forecaster.enabled
    assert await forecaster.async_update(now, _buy(now))
    assert forecaster.problem is None
    assert forecaster.coef is not None
    stored = forecaster.stored()
    assert stored is not None
    assert stored["area"] == "DK2"

    # Published prices end with tomorrow; estimate the day after.
    last = max(forecaster.spot)
    starts = [last + timedelta(minutes=15 * i) for i in range(4, 4 + 24 * 4)]
    slots = forecaster.estimate(starts)
    assert len(slots) == len(starts)
    assert all(slot.estimated for slot in slots)
    # The grid tariff is found from the buy prices, and the new season's tariff is used
    # although the buy prices only ever had the old one.
    assert forecaster.grid_tariff == "Right|C1"
    errors = [abs(slot.buy / 1.05 - _true_buy(slot.start.replace(minute=0), now)) for slot in slots]
    assert sum(errors) / len(errors) < 0.25
    peak = [s for s in slots if 17 <= dt_util.as_local(s.start).hour < 21 and s.start.minute == 0]
    for slot in peak:
        assert abs(slot.buy / 1.05 - _true_buy(slot.start, now)) < 0.4
    status = forecaster.status(now)
    assert status["in_use"]
    assert status["grid_tariff"] == "Right|C1"
    assert status["fit_error"] is not None

    # A saved model is used again, and not refitted within a month.
    again = PriceForecaster(hass, "DK2", stored)
    assert again.coef == forecaster.coef
    assert not await again.async_update(now + timedelta(days=1), _buy(now))


async def test_predictions_are_checked_and_judged(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    now = dt_util.utcnow()
    _mock(aioclient_mock, now, now - timedelta(days=400))
    forecaster = PriceForecaster(hass, "DK2", None)
    await forecaster.async_update(now, _buy(now))
    last = max(forecaster.spot)
    starts = [last + timedelta(hours=i) for i in range(1, 25)]
    forecaster.estimate(starts)
    assert len(forecaster.pending) == 24
    # The real prices are published: every prediction is checked against them.
    for hour in starts:
        forecaster.spot[hour] = _spot(hour)
    forecaster._score(now)
    assert not forecaster.pending
    stats = forecaster.accuracy(last + timedelta(days=1))
    assert stats["hours_checked"] == 24
    assert stats["error"] is not None
    assert stats["error_recent_days"] is not None
    # Saved and read back.
    again = PriceForecaster(hass, "DK2", forecaster.stored())
    assert len(again.scores) == 24

    # Worse than recent days over enough hours: the planner falls back, but keeps checking.
    base = last - timedelta(days=20)
    forecaster.scores = [(base + timedelta(hours=i), 1.0, 1.5, 1.5, 1.1) for i in range(MIN_SCORED)]
    forecaster._judge(base + timedelta(days=11))
    assert not forecaster.trusted
    assert not forecaster.in_use
    for hour in starts:
        del forecaster.spot[hour]
    assert forecaster.estimate(starts) == []
    assert all(hour in forecaster.pending for hour in starts)


async def test_forecaster_reports_failures(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(EDS_URL, status=429)
    aioclient_mock.get(FORECAST_URL, status=500)
    aioclient_mock.get(ARCHIVE_URL, status=500)
    aioclient_mock.get(TARIFF_URL, status=500)
    forecaster = PriceForecaster(hass, "DK2", None)
    now = dt_util.utcnow()
    assert not await forecaster.async_update(now, {})
    assert forecaster.problem is not None
    assert "not fitted" in forecaster.problem
    assert forecaster.estimate([now]) == []


async def test_unknown_area_is_off(hass: HomeAssistant) -> None:
    forecaster = PriceForecaster(hass, "none", None)
    assert not forecaster.enabled
    assert not await forecaster.async_update(datetime(2026, 1, 1, tzinfo=UTC), {})


@pytest.mark.parametrize("area", ["dk2", "DK2"])
async def test_price_area_option_reaches_the_forecaster(
    hass: HomeAssistant, setup_entry: Callable[..., Any], area: str
) -> None:
    with patch.object(PriceForecaster, "async_update", AsyncMock(return_value=False)):
        entry = await setup_entry(options={"price_area": area})
    forecaster = entry.runtime_data.forecaster
    assert forecaster is not None
    assert forecaster.area == "DK2"
