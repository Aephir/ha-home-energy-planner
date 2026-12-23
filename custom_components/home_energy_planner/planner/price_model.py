"""Forecast day-ahead spot prices past the published ones from wind and sun.

In the Nordic market the price of a day depends mostly on how much wind and
sun there is in the region, which the same hour on recent days says little
about. This model predicts each hour of a day from

- the prices of the day before (level and shape),
- the wind expected at the wind farms that set the price area's price, turned
  into power with a simple turbine curve,
- the sun expected over the solar parks,
- the hour of the day and whether it is a weekend.

It is a ridge regression, refitted on about a year of history. Backtested on
DK2 over the year to December 2026 with weather forecasts made two days ahead
(what is available in the evening for the day after tomorrow), it cut the
average error from 0.30 to 0.22 DKK/kWh compared with the median of recent
days, and the cost of choosing between known and unknown hours for a 6 hour
charge by about two thirds.

Everything here is plain Python, so it runs inside Home Assistant without
extra packages. Times are UTC; ``tz`` gives the local day.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo

RIDGE = 1.0
FEATURE_COUNT = 34


@dataclass(frozen=True, slots=True)
class Site:
    """A point whose weather drives the price."""

    name: str
    latitude: float
    longitude: float
    weight: float
    """Rough capacity represented, in GW."""

    local: bool = False
    """In the price area itself (wind only)."""


# The sites are public points chosen in December 2026 to stand for the wind and
# solar capacity that sets DK1 and DK2 prices: the Danish and German offshore
# farms and the onshore and solar areas around them. Weights are rough GW. The
# monthly refit adapts to more or less capacity at these points, but not to
# capacity in new places: review the list when large farms come online (for
# example the North Sea "Thor" farm, or new Baltic farms near Zealand,
# Bornholm or Germany), and watch the forecast's error, which the planner
# logs every day and compares with the recent-days estimate.
SITES_REVIEWED = "2026-12"

WIND_SITES: tuple[Site, ...] = (
    Site("kriegers_flak", 55.0, 12.9, 0.6, local=True),
    Site("rodsand", 54.55, 11.6, 1.0, local=True),
    Site("anholt", 56.6, 11.2, 0.4),
    Site("horns_rev", 55.5, 7.8, 1.2),
    Site("west_jutland", 56.2, 8.6, 4.0),
    Site("german_north_sea", 54.3, 6.5, 8.0),
    Site("german_baltic", 54.7, 13.3, 2.0, local=True),
)
SOLAR_SITES: tuple[Site, ...] = (
    Site("zealand", 55.5, 11.8, 1.5),
    Site("jutland", 56.0, 9.3, 3.0),
    Site("north_germany", 53.5, 10.0, 10.0),
)
AREAS = ("DK1", "DK2")
"""Price areas the sites above describe."""


def wind_power(speed_kmh: float) -> float:
    """Share of rated power a turbine gives at a 100 m wind speed."""
    speed = speed_kmh / 3.6
    if speed < 3 or speed > 25:
        return 0.0
    return min(1.0, ((speed - 3) / 9) ** 3)


@dataclass(slots=True)
class Weather:
    """Hourly weather indices, keyed by UTC hour."""

    wind: dict[datetime, float] = field(default_factory=dict)
    """Wind power index for the whole region."""

    wind_local: dict[datetime, float] = field(default_factory=dict)
    """Wind power index for the sites in the price area."""

    solar: dict[datetime, float] = field(default_factory=dict)
    """Sunshine index."""

    def add_wind(
        self, site: Site, hours: Sequence[datetime], speeds: Sequence[float | None]
    ) -> None:
        """Add one wind site's speeds (km/h at 100 m)."""
        for hour, speed in zip(hours, speeds, strict=False):
            if speed is None:
                continue
            power = site.weight * wind_power(speed)
            self.wind[hour] = self.wind.get(hour, 0.0) + power
            if site.local:
                self.wind_local[hour] = self.wind_local.get(hour, 0.0) + power

    def add_solar(
        self, site: Site, hours: Sequence[datetime], radiation: Sequence[float | None]
    ) -> None:
        """Add one solar site's radiation (W/m²)."""
        for hour, value in zip(hours, radiation, strict=False):
            if value is None:
                continue
            self.solar[hour] = self.solar.get(hour, 0.0) + site.weight * value / 1000

    def covers(self, hours: Sequence[datetime]) -> bool:
        """Whether there is wind for every hour."""
        return all(hour in self.wind for hour in hours)


def local_days(hours: Sequence[datetime], tz: tzinfo) -> dict[date, list[datetime]]:
    """UTC hours grouped by local day, in order."""
    days: dict[date, list[datetime]] = {}
    for hour in sorted(hours):
        days.setdefault(hour.astimezone(tz).date(), []).append(hour)
    return days


def _features(
    hours: Sequence[datetime],
    prev_prices: Sequence[float],
    weather: Weather,
    prev_hours: Sequence[datetime],
    tz: tzinfo,
) -> list[list[float]]:
    """Feature rows for the hours of one day."""
    prev_mean = sum(prev_prices) / len(prev_prices)
    wind_day = sum(weather.wind[h] for h in hours) / len(hours)
    prev_wind = [weather.wind[h] for h in prev_hours if h in weather.wind]
    wind_prev = sum(prev_wind) / len(prev_wind) if prev_wind else wind_day
    by_hour = {h.astimezone(tz).hour: p for h, p in zip(prev_hours, prev_prices, strict=False)}
    rows = []
    for hour in hours:
        local = hour.astimezone(tz)
        onehot = [0.0] * 24
        onehot[local.hour] = 1.0
        weekend = 1.0 if local.weekday() >= 5 else 0.0
        wind = weather.wind[hour]
        rows.append(
            [
                *onehot,
                prev_mean,
                by_hour.get(local.hour, prev_mean),
                wind,
                wind * wind,
                weather.wind_local.get(hour, 0.0),
                weather.solar.get(hour, 0.0),
                wind_day - wind_prev,
                prev_mean * wind,
                weekend,
                weekend * prev_mean,
            ]
        )
    return rows


def _solve(matrix: list[list[float]], vector: list[float]) -> list[float]:
    """Solve a small symmetric positive definite system by Gaussian elimination."""
    size = len(vector)
    rows = [[*matrix[i], vector[i]] for i in range(size)]
    for col in range(size):
        pivot = max(range(col, size), key=lambda r: abs(rows[r][col]))
        rows[col], rows[pivot] = rows[pivot], rows[col]
        lead = rows[col][col]
        if abs(lead) < 1e-12:
            continue
        for r in range(col + 1, size):
            factor = rows[r][col] / lead
            if factor:
                row_r, row_c = rows[r], rows[col]
                for c in range(col, size + 1):
                    row_r[c] -= factor * row_c[c]
    solution = [0.0] * size
    for r in range(size - 1, -1, -1):
        lead = rows[r][r]
        if abs(lead) < 1e-12:
            continue
        total = rows[r][size] - sum(rows[r][c] * solution[c] for c in range(r + 1, size))
        solution[r] = total / lead
    return solution


def fit(prices: Mapping[datetime, float], weather: Weather, tz: tzinfo) -> list[float] | None:
    """Fit the model on hourly spot prices and the weather forecasts for them.

    Only whole local days of 24 hours with weather for every hour are used.
    Returns ``None`` with less than 30 such days.
    """
    days = local_days(list(prices), tz)
    xtx = [[0.0] * FEATURE_COUNT for _ in range(FEATURE_COUNT)]
    xty = [0.0] * FEATURE_COUNT
    used = 0
    for day, hours in days.items():
        prev = days.get(day - timedelta(days=1))
        if len(hours) != 24 or not prev or len(prev) != 24 or not weather.covers(hours):
            continue
        rows = _features(hours, [prices[h] for h in prev], weather, prev, tz)
        for row, hour in zip(rows, hours, strict=True):
            target = prices[hour]
            for i, xi in enumerate(row):
                if xi:
                    xty[i] += xi * target
                    xtx_i = xtx[i]
                    for j, xj in enumerate(row):
                        xtx_i[j] += xi * xj
        used += 1
    if used < 30:
        return None
    for i in range(FEATURE_COUNT):
        xtx[i][i] += RIDGE
    return _solve(xtx, xty)


def fit_error(
    coef: Sequence[float], prices: Mapping[datetime, float], weather: Weather, tz: tzinfo
) -> float | None:
    """Mean absolute error of the model on the days it was fitted on."""
    days = local_days(list(prices), tz)
    total = 0.0
    count = 0
    for day, hours in days.items():
        prev = days.get(day - timedelta(days=1))
        if len(hours) != 24 or not prev or len(prev) != 24 or not weather.covers(hours):
            continue
        rows = _features(hours, [prices[h] for h in prev], weather, prev, tz)
        for row, hour in zip(rows, hours, strict=True):
            total += abs(sum(c * x for c, x in zip(coef, row, strict=True)) - prices[hour])
            count += 1
    return total / count if count else None


def predict(
    coef: Sequence[float],
    known: Mapping[datetime, float],
    weather: Weather,
    hours: Sequence[datetime],
    tz: tzinfo,
) -> dict[datetime, float]:
    """Predict spot prices for ``hours`` (UTC, whole hours).

    ``known`` holds hourly spot prices up to the first hour to predict. Each
    local day is predicted from the day before, which may itself be predicted.
    Stops at the first day without weather or without a day before.
    """
    values = dict(known)
    result: dict[datetime, float] = {}
    wanted = sorted(set(hours))
    if not wanted:
        return result
    for day, day_hours in local_days(wanted, tz).items():
        if not weather.covers(day_hours):
            break
        start = datetime.combine(day, datetime.min.time(), tz)
        prev_hours = [h for h in values if start - timedelta(days=1) <= h.astimezone(tz) < start]
        prev_hours.sort()
        if len(prev_hours) < 20:
            break
        rows = _features(day_hours, [values[h] for h in prev_hours], weather, prev_hours, tz)
        for row, hour in zip(rows, day_hours, strict=True):
            value = sum(c * x for c, x in zip(coef, row, strict=True))
            values[hour] = value
            result[hour] = value
    return result


def fit_tariff(
    pairs: Sequence[tuple[datetime, float, float]], tz: tzinfo
) -> tuple[float, dict[int, float]] | None:
    """Fit ``buy = factor * spot + add[local hour]`` from (hour, spot, buy) pairs.

    Danish buy prices are the spot price plus tariffs and taxes that depend on
    the hour, all with VAT, which this shape captures. Needs every hour of the
    day at least twice.
    """
    by_hour: dict[int, list[tuple[float, float]]] = {}
    for moment, spot, buy in pairs:
        by_hour.setdefault(moment.astimezone(tz).hour, []).append((spot, buy))
    if len(by_hour) < 24 or min(len(v) for v in by_hour.values()) < 2:
        return None
    # Factor from within-hour variation, so the per-hour additions do not leak in.
    num = den = 0.0
    for rows in by_hour.values():
        mean_spot = sum(s for s, _ in rows) / len(rows)
        mean_buy = sum(b for _, b in rows) / len(rows)
        for spot, buy in rows:
            num += (spot - mean_spot) * (buy - mean_buy)
            den += (spot - mean_spot) ** 2
    factor = num / den if den > 1e-9 else 1.25
    factor = min(max(factor, 0.5), 2.0)
    add = {hour: sum(b - factor * s for s, b in rows) / len(rows) for hour, rows in by_hour.items()}
    return factor, add
