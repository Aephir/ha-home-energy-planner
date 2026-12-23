"""Price forecast past the published prices, from wind and sun (DK1 and DK2).

Data comes from free services that need no account or key, and nothing about
the household is sent to them:

- Energi Data Service (Energinet): day-ahead spot prices for the price area,
  and the published grid tariffs and fees (DatahubPricelist).
- Open-Meteo: weather forecasts for fixed public points at wind farms and
  solar areas, and its archive of past forecasts for fitting the model.

The model (see :mod:`.planner.price_model`) is refitted once a month on the
past year. Spot prices become buy prices as

    buy = factor × spot + markup[hour] + tariffs and fees (by date)

where ``factor`` (VAT on the spot price, 1.25 in Denmark) and the household's
own markup are learned from the buy price sensor, and the tariffs and fees for
each date come from the published price list (see :mod:`.planner.tariffs`).
That way a change of season or a new year's tariffs is right from the first
hour, although the buy price sensor only knows today's.

Every prediction is checked once the real price is published, against the
recent-days estimate. When the model has been worse than recent days over the
last 30 days, the planner uses recent days instead and raises a repair issue,
until the model is better again. Everything is logged.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
import json
import logging
from statistics import median
from typing import Any

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from .planner.models import PriceSlot
from .planner.price_model import (
    AREAS,
    SITES_REVIEWED,
    SOLAR_SITES,
    WIND_SITES,
    Site,
    Weather,
    fit,
    fit_error,
    fit_tariff,
    predict,
)
from .planner.tariffs import (
    FEE_NOTES,
    GRID_NOTES,
    MATCH_LIMIT,
    Charge,
    Tariffs,
    adjusted_pairs,
    parse_charges,
    rank_grid_tariffs,
)

_LOGGER = logging.getLogger(__name__)

EDS_URL = "https://api.energidataservice.dk/dataset/DayAheadPrices"
TARIFF_URL = "https://api.energidataservice.dk/dataset/DatahubPricelist"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
ARCHIVE_URL = "https://previous-runs-api.open-meteo.com/v1/forecast"
TIMEOUT = aiohttp.ClientTimeout(total=120)

REFIT = timedelta(days=30)
TRAIN_DAYS = 400
RETRY = timedelta(hours=6)
WEATHER_EVERY = timedelta(hours=3)
WEATHER_STALE = timedelta(hours=12)
SPOT_EVERY = timedelta(hours=1)
TARIFF_EVERY = timedelta(days=1)
RECENT_DAYS = 15
PREMIUM = 0.05
"""Estimated prices are made this much dearer, so a known price wins a close call."""

SCORE_DAYS = 30
"""Days of checked predictions that decide whether the model is trusted."""

KEEP_SCORES = timedelta(days=60)
MIN_SCORED = 240
"""Hours checked before the model can be judged (about 10 days)."""


def _hour(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=UTC)


def _floor_hour(moment: datetime) -> datetime:
    return moment.replace(minute=0, second=0, microsecond=0)


def _hourly_spot(records: Sequence[Mapping[str, Any]]) -> dict[datetime, float]:
    """Hourly mean of the (quarter-hourly) spot price, in currency per kWh."""
    sums: dict[datetime, list[float]] = {}
    for row in records:
        value = row.get("DayAheadPriceDKK")
        time = row.get("TimeUTC")
        if value is None or time is None:
            continue
        hour = _hour(str(time)).replace(minute=0)
        sums.setdefault(hour, []).append(float(value) / 1000)
    return {hour: sum(v) / len(v) for hour, v in sums.items()}


def _coords(sites: Sequence[Site]) -> dict[str, str]:
    return {
        "latitude": ",".join(str(s.latitude) for s in sites),
        "longitude": ",".join(str(s.longitude) for s in sites),
    }


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


class PriceForecaster:
    """Keeps the model fitted, the inputs fresh and its accuracy checked."""

    def __init__(self, hass: HomeAssistant, area: str, stored: Mapping[str, Any] | None) -> None:
        """Create for a price area; ``stored`` is the saved state, if any."""
        self.hass = hass
        self.area = area
        self.coef: list[float] | None = None
        self.fitted: datetime | None = None
        self.fit_info: dict[str, Any] = {}
        self.grid_tariff: str | None = None
        self.pending: dict[datetime, list[float]] = {}
        """Hour → [first prediction, latest prediction] of the spot price."""
        self.scores: list[tuple[datetime, float, float, float, float]] = []
        """(hour, actual, first prediction, latest prediction, recent-days estimate)."""
        if stored and stored.get("area") == area:
            if stored.get("coef"):
                self.coef = [float(v) for v in stored["coef"]]
                self.fitted = dt_util.parse_datetime(str(stored.get("fitted", "")))
                self.fit_info = dict(stored.get("fit_info") or {})
            self.grid_tariff = stored.get("grid_tariff")
            for key, values in (stored.get("pending") or {}).items():
                moment = dt_util.parse_datetime(key)
                if moment is not None:
                    self.pending[moment] = [float(v) for v in values]
            for row in stored.get("scores") or []:
                moment = dt_util.parse_datetime(str(row[0]))
                if moment is not None:
                    self.scores.append((moment, *(float(v) for v in row[1:5])))  # type: ignore[arg-type]
        self.weather = Weather()
        self.spot: dict[datetime, float] = {}
        self.tariff: tuple[float, dict[int, float]] | None = None
        self.charges: list[Charge] = []
        self.tariffs: Tariffs | None = None
        self.problem: str | None = "starting"
        self.trusted = True
        self._weather_at: datetime | None = None
        self._spot_at: datetime | None = None
        self._tariffs_at: datetime | None = None
        self._fit_failed_at: datetime | None = None
        self._logged_changes: set[str] = set()
        self._logged_no_match = False

    @property
    def enabled(self) -> bool:
        """Whether the area is one the model knows."""
        return self.area in AREAS

    def stored(self) -> dict[str, Any]:
        """State to save: the model, the tariff found and the accuracy record."""
        return {
            "area": self.area,
            "coef": self.coef,
            "fitted": self.fitted.isoformat() if self.fitted else None,
            "fit_info": self.fit_info,
            "grid_tariff": self.grid_tariff,
            "pending": {h.isoformat(): v for h, v in self.pending.items()},
            "scores": [[h.isoformat(), *v] for h, *v in self.scores],
        }

    # Downloads

    async def _get(self, url: str, params: Mapping[str, str]) -> Any:
        session = async_get_clientsession(self.hass)
        async with session.get(url, params=params, timeout=TIMEOUT) as response:
            response.raise_for_status()
            return json.loads(await response.text())

    async def _spot(self, start: datetime, end: datetime) -> dict[datetime, float]:
        data = await self._get(
            EDS_URL,
            {
                "start": start.strftime("%Y-%m-%dT%H:%M"),
                "end": end.strftime("%Y-%m-%dT%H:%M"),
                "filter": json.dumps({"PriceArea": [self.area]}),
                "columns": "TimeUTC,DayAheadPriceDKK",
                "timezone": "UTC",
                "limit": "0",
            },
        )
        return _hourly_spot(data.get("records", []))

    async def _weather(self, url: str, params: Mapping[str, str], suffix: str = "") -> Weather:
        weather = Weather()
        for sites, variable, add in (
            (WIND_SITES, "wind_speed_100m", weather.add_wind),
            (SOLAR_SITES, "shortwave_radiation", weather.add_solar),
        ):
            data = await self._get(
                url,
                {**_coords(sites), **params, "hourly": variable + suffix, "timezone": "UTC"},
            )
            rows = data if isinstance(data, list) else [data]
            for site, row in zip(sites, rows, strict=True):
                hourly = row["hourly"]
                add(site, [_hour(t) for t in hourly["time"]], hourly[variable + suffix])
        return weather

    async def _async_tariffs(self, now: datetime) -> None:
        data = await self._get(
            TARIFF_URL,
            {"filter": json.dumps({"Note": [*GRID_NOTES, *FEE_NOTES]}), "limit": "0"},
        )
        charges = parse_charges(data.get("records", []))
        if not charges:
            raise ValueError("no tariffs in the published price list")
        self.charges = charges
        self._tariffs_at = now
        _LOGGER.debug("Read %d published tariff entries", len(charges))

    async def _async_fit(self, now: datetime) -> None:
        end = _floor_hour(now)
        start = end - timedelta(days=TRAIN_DAYS)
        prices = await self._spot(start, end + timedelta(days=2))
        # The same download holds the recent prices: saves a call to a rate-limited API.
        self.spot = {h: v for h, v in prices.items() if h >= end - timedelta(days=RECENT_DAYS)}
        self._spot_at = now
        prices = {h: v for h, v in prices.items() if h < end}
        archive = await self._weather(
            ARCHIVE_URL,
            {"start_date": start.date().isoformat(), "end_date": end.date().isoformat()},
            "_previous_day2",
        )
        tz = dt_util.get_default_time_zone()
        coef = await self.hass.async_add_executor_job(fit, prices, archive, tz)
        if coef is None:
            raise ValueError("not enough history to fit the price model")
        error = await self.hass.async_add_executor_job(fit_error, coef, prices, archive, tz)
        self.coef = coef
        self.fitted = now
        self.fit_info = {
            "hours": len(prices),
            "first": min(prices).isoformat(),
            "last": max(prices).isoformat(),
            "fit_error": round(error, 4) if error is not None else None,
            "sites_reviewed": SITES_REVIEWED,
        }
        _LOGGER.info(
            "Price model for %s fitted on %d hours (%s to %s), average error on them "
            "%.3f per kWh. Wind sites: %s. Solar sites: %s. Sites last reviewed %s",
            self.area,
            len(prices),
            self.fit_info["first"][:10],
            self.fit_info["last"][:10],
            error or 0.0,
            ", ".join(f"{s.name} ({s.latitude}, {s.longitude}) {s.weight} GW" for s in WIND_SITES),
            ", ".join(f"{s.name} ({s.latitude}, {s.longitude}) {s.weight} GW" for s in SOLAR_SITES),
            SITES_REVIEWED,
        )
        _LOGGER.debug("Price model coefficients: %s", [round(c, 4) for c in coef])

    # Update

    async def async_update(self, now: datetime, buy: Mapping[datetime, float]) -> bool:
        """Refresh what is due. Returns whether the model was refitted."""
        if not self.enabled:
            self.problem = "no model for this price area"
            return False
        refitted = False
        errors: list[str] = []

        async def attempt(name: str, step: Callable[[], Awaitable[None]]) -> bool:
            try:
                await step()
            except (aiohttp.ClientError, TimeoutError, ValueError, KeyError) as err:
                errors.append(f"{type(err).__name__}: {err}")
                _LOGGER.warning("Price forecast: %s failed: %s", name, err)
                return False
            return True

        due = self.coef is None or self.fitted is None or now - self.fitted > REFIT
        if due and (self._fit_failed_at is None or now - self._fit_failed_at > RETRY):
            refitted = await attempt("fitting the model", lambda: self._async_fit(now))
            if not refitted:
                self._fit_failed_at = now
        if self._weather_at is None or now - self._weather_at > WEATHER_EVERY:

            async def weather() -> None:
                self.weather = await self._weather(
                    FORECAST_URL, {"past_days": "2", "forecast_days": "4"}
                )
                self._weather_at = now

            await attempt("reading the weather forecast", weather)
        if self._spot_at is None or now - self._spot_at > SPOT_EVERY:

            async def spot() -> None:
                self.spot = await self._spot(
                    now - timedelta(days=RECENT_DAYS), now + timedelta(days=2)
                )
                self._spot_at = now

            await attempt("reading spot prices", spot)
        tariffs_due = self._tariffs_at is None or now - self._tariffs_at > TARIFF_EVERY
        if tariffs_due:
            await attempt("reading the published tariffs", lambda: self._async_tariffs(now))
        self._fit_markup(now, buy, tariffs_due)
        self._score(now)
        self.problem = self._problem(now, errors[0] if errors else None)
        return refitted

    def _fit_markup(self, now: datetime, buy: Mapping[datetime, float], detect: bool) -> None:
        """Learn how spot becomes the buy price, using the published tariffs."""
        tz = dt_util.get_default_time_zone()
        hourly_buy: dict[datetime, list[float]] = {}
        for moment, value in buy.items():
            hourly_buy.setdefault(_floor_hour(moment), []).append(value)
        pairs = [
            (hour, self.spot[hour], sum(v) / len(v))
            for hour, v in hourly_buy.items()
            if hour in self.spot
        ]
        if self.charges and (detect or self.tariffs is None):
            self._choose_tariff(pairs, tz)
        if self.tariffs is not None:
            pairs = adjusted_pairs(pairs, self.tariffs, tz)
            for day in self.tariffs.changes_between(now, now + timedelta(days=3), tz):
                if day not in self._logged_changes:
                    self._logged_changes.add(day)
                    _LOGGER.info(
                        "Tariffs or fees change on %s; prices estimated from then on use the "
                        "published new ones",
                        day,
                    )
        tariff = fit_tariff(pairs, tz)
        if tariff is not None:
            self.tariff = tariff

    def _choose_tariff(self, pairs: Sequence[tuple[datetime, float, float]], tz: Any) -> None:
        ranked = rank_grid_tariffs(pairs, self.charges, tz)
        if ranked and ranked[0].spread <= MATCH_LIMIT:
            key = ranked[0].key
            if key != self.grid_tariff:
                _LOGGER.info(
                    "Grid tariff found from the buy prices: %s (left-over spread %.4f per kWh; "
                    "next best: %s)",
                    key,
                    ranked[0].spread,
                    ", ".join(f"{m.key} {m.spread:.4f}" for m in ranked[1:3]) or "none",
                )
            self.grid_tariff = key
            self._logged_no_match = False
        elif self.grid_tariff is None and not self._logged_no_match and len(pairs) >= 48:
            self._logged_no_match = True
            _LOGGER.warning(
                "No published grid tariff matches the buy prices, so a change of season "
                "or tariff is only learned after it happens. Closest: %s",
                ", ".join(f"{m.key} {m.spread:.4f}" for m in ranked[:3]) or "none",
            )
        self.tariffs = Tariffs(self.charges, self.grid_tariff)

    # Accuracy

    def _recent_estimate(self, hour: datetime) -> float | None:
        """The recent-days estimate of the spot price: median of the last 7 days."""
        values = [
            self.spot[h] for back in range(1, 8) if (h := hour - timedelta(days=back)) in self.spot
        ]
        return median(values) if len(values) >= 3 else None

    def _score(self, now: datetime) -> None:
        """Check predictions whose real price is now published."""
        scored: dict[str, list[tuple[float, float]]] = {}
        tz = dt_util.get_default_time_zone()
        for hour in sorted(self.pending):
            first, last = self.pending[hour]
            actual = self.spot.get(hour)
            if actual is None:
                if hour < now - timedelta(days=3):
                    del self.pending[hour]
                continue
            del self.pending[hour]
            base = self._recent_estimate(hour)
            if base is None:
                continue
            self.scores.append((hour, actual, first, last, base))
            day = hour.astimezone(tz).date().isoformat()
            scored.setdefault(day, []).append((abs(last - actual), abs(base - actual)))
        self.scores = [s for s in self.scores if s[0] > now - KEEP_SCORES]
        for day, errors in scored.items():
            _LOGGER.info(
                "Price forecast checked for %s (%d h): average error %.3f per kWh, "
                "recent days %.3f",
                day,
                len(errors),
                sum(e[0] for e in errors) / len(errors),
                sum(e[1] for e in errors) / len(errors),
            )
        self._judge(now)

    def accuracy(self, now: datetime) -> dict[str, Any]:
        """Average spot price errors over the last 30 days (per kWh)."""
        recent = [s for s in self.scores if s[0] > now - timedelta(days=SCORE_DAYS)]
        return {
            "hours_checked": len(recent),
            "error": _round(_mean([abs(s[3] - s[1]) for s in recent])),
            "error_earliest": _round(_mean([abs(s[2] - s[1]) for s in recent])),
            "error_recent_days": _round(_mean([abs(s[4] - s[1]) for s in recent])),
        }

    def _judge(self, now: datetime) -> None:
        stats = self.accuracy(now)
        trusted = True
        if stats["hours_checked"] >= MIN_SCORED and stats["error"] is not None:
            trusted = stats["error"] <= stats["error_recent_days"]
        if trusted != self.trusted:
            if trusted:
                _LOGGER.info("Price forecast is better than recent days again: %s", stats)
            else:
                _LOGGER.warning(
                    "Price forecast has been worse than the recent-days estimate over the last "
                    "%d days, so recent days are used until it is better: %s",
                    SCORE_DAYS,
                    stats,
                )
        self.trusted = trusted

    def _problem(self, now: datetime, error: str | None) -> str | None:
        """What stops the forecast from working, if anything.

        A failed refresh is not a problem while the data from earlier is still
        good enough to estimate with.
        """
        detail = f" ({error})" if error else ""
        if self.coef is None:
            return f"model not fitted yet{detail}"
        if self._weather_at is None or now - self._weather_at > WEATHER_STALE:
            return f"no recent weather forecast{detail}"
        if self.tariff is None:
            return "not enough buy price history to learn the tariffs yet"
        return None

    @property
    def in_use(self) -> bool:
        """Whether the planner uses this forecast (otherwise recent days)."""
        return self.coef is not None and self.tariff is not None and self.trusted

    def status(self, now: datetime) -> dict[str, Any]:
        """Everything worth seeing about the forecast, for a sensor and diagnostics."""
        tz = dt_util.get_default_time_zone()
        return {
            "area": self.area,
            "in_use": self.in_use,
            "problem": self.problem,
            "fitted": self.fitted.isoformat() if self.fitted else None,
            **self.fit_info,
            **self.accuracy(now),
            "grid_tariff": self.grid_tariff,
            "tariffs_now": self.tariffs.describe(now, tz) if self.tariffs else None,
            "spot_factor": round(self.tariff[0], 4) if self.tariff else None,
            "markup": (
                {h: round(v, 4) for h, v in sorted(self.tariff[1].items())} if self.tariff else None
            ),
            "weather_updated": self._weather_at.isoformat() if self._weather_at else None,
            "wind_sites": [s.name for s in WIND_SITES],
            "solar_sites": [s.name for s in SOLAR_SITES],
        }

    # Estimate

    def _charge(self, start: datetime, tz: Any) -> float:
        """Tariffs and fees for ``start``; the latest known ones if not published."""
        if self.tariffs is None:
            return 0.0
        for back in range(8):
            charge = self.tariffs.at(start - timedelta(days=back), tz)
            if charge is not None:
                return charge
        return 0.0

    def estimate(self, starts: Sequence[datetime]) -> list[PriceSlot]:
        """Estimated buy prices for ``starts``; stops at the first it cannot estimate.

        Predictions are recorded so they can be checked later, also while the
        planner does not use them.
        """
        if self.coef is None or self.tariff is None or not starts:
            return []
        tz = dt_util.get_default_time_zone()
        hours = sorted({_floor_hour(s) for s in starts})
        first = hours[0]
        known = {h: v for h, v in self.spot.items() if h < first}
        spot = {h: v for h, v in self.spot.items() if h >= first}
        missing = [h for h in hours if h not in spot]
        if missing:
            predicted = predict(self.coef, {**known, **spot}, self.weather, missing, tz)
            for hour, value in predicted.items():
                record = self.pending.get(hour)
                if record is None:
                    self.pending[hour] = [value, value]
                else:
                    record[1] = value
            spot.update(predicted)
        if not self.trusted:
            return []
        factor, add = self.tariff
        slots: list[PriceSlot] = []
        for start in starts:
            hour = _floor_hour(start)
            if hour not in spot:
                break
            local_hour = hour.astimezone(tz).hour
            value = factor * spot[hour] + add.get(local_hour, 0.0) + self._charge(start, tz)
            slots.append(PriceSlot(start, value + abs(value) * PREMIUM, None, estimated=True))
        return slots


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 4)
