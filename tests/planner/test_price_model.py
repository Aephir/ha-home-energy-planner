"""Tests for the weather-based price model."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import math
from zoneinfo import ZoneInfo

import pytest

from custom_components.home_energy_planner.planner.price_model import (
    WIND_SITES,
    Weather,
    fit,
    fit_tariff,
    predict,
    wind_power,
)

TZ = ZoneInfo("Europe/Copenhagen")
START = datetime(2026, 1, 1, tzinfo=TZ).astimezone(UTC)


def _wind(hour: int) -> float:
    return 6 + 5 * math.sin(hour / 17) + 3 * math.sin(hour / 5)


def _world(days: int) -> tuple[dict[datetime, float], Weather]:
    """Prices that fall with wind and follow the time of day."""
    prices: dict[datetime, float] = {}
    weather = Weather()
    for i in range(days * 24):
        hour = START + timedelta(hours=i)
        wind = _wind(i)
        weather.wind[hour] = wind
        weather.wind_local[hour] = wind / 3
        weather.solar[hour] = 0.0
        local = hour.astimezone(TZ).hour
        prices[hour] = 2.0 - 0.15 * wind + (0.5 if 17 <= local < 20 else 0.0)
    return prices, weather


def test_wind_power_curve() -> None:
    assert wind_power(5) == 0.0  # below cut-in
    assert wind_power(12 * 3.6) == pytest.approx(1.0)
    assert wind_power(30 * 3.6) == 0.0  # storm cut-out
    assert 0 < wind_power(8 * 3.6) < 1


def test_weather_adds_sites() -> None:
    weather = Weather()
    hour = START
    site = WIND_SITES[0]
    weather.add_wind(site, [hour], [15 * 3.6])
    weather.add_solar(site, [hour], [500.0])
    assert weather.wind[hour] == pytest.approx(site.weight)
    assert weather.wind_local[hour] == pytest.approx(site.weight)
    assert weather.solar[hour] == pytest.approx(site.weight * 0.5)
    assert weather.covers([hour])
    assert not weather.covers([hour + timedelta(hours=1)])


def test_fit_and_predict_learn_the_wind() -> None:
    prices, weather = _world(80)
    cut = START + timedelta(days=70)
    train = {h: v for h, v in prices.items() if h < cut}
    coef = fit(train, weather, TZ)
    assert coef is not None
    target = [h for h in prices if cut <= h < cut + timedelta(days=2)]
    predicted = predict(coef, train, weather, target, TZ)
    assert set(predicted) == set(target)  # the second day is predicted from the first
    error = sum(abs(predicted[h] - prices[h]) for h in target) / len(target)
    yesterday = sum(abs(prices[h - timedelta(days=1)] - prices[h]) for h in target) / len(target)
    assert error < 0.1
    assert error < yesterday / 3


def test_fit_needs_enough_days() -> None:
    prices, weather = _world(10)
    assert fit(prices, weather, TZ) is None


def test_predict_stops_without_weather() -> None:
    prices, weather = _world(40)
    coef = fit(prices, weather, TZ)
    assert coef is not None
    later = [START + timedelta(days=50, hours=h) for h in range(24)]
    assert predict(coef, prices, weather, later, TZ) == {}


def test_fit_tariff() -> None:
    pairs = []
    for day in range(3):
        for i in range(24):
            hour = START + timedelta(days=day, hours=i)
            spot = 0.5 + 0.1 * day + 0.01 * i
            local = hour.astimezone(TZ).hour
            pairs.append((hour, spot, 1.25 * spot + (1.0 if 17 <= local < 21 else 0.4)))
    result = fit_tariff(pairs, TZ)
    assert result is not None
    factor, add = result
    assert factor == pytest.approx(1.25)
    assert add[18] == pytest.approx(1.0)
    assert add[3] == pytest.approx(0.4)
    assert fit_tariff(pairs[:30], TZ) is None
