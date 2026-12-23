"""Solar forecast: learns how far an external forecast is off.

Forecast services such as Solcast already handle the sun's height, the roof's
angle and the weather. What they do not know is the site itself: trees, other
houses, the building's own wings, panel quirks. Those effects follow the sun's
position in the sky, not the clock, so the corrector learns per patch of sky
(elevation and azimuth) and keeps clear and cloudy hours apart, because shade
only matters when the sun is out. A patch learned in December applies again in
early January and in early November the year after.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

CORRECTION_VERSION = 2
MIN_FORECAST_KW = 0.1
MIN_SAMPLES = 4
"""Observations (15-minute slots) before a patch of sky is trusted."""
RATIO_LIMITS = (0.02, 1.6)
ALPHA_FLOOR = 0.1
"""Weight of the newest observation once a patch has many; keeps it adapting
to trees growing, leaves falling or panels getting dirty."""
ELEVATION_STEP = 4
AZIMUTH_STEP = 10
CLOUDY_FROM = 60
"""Cloud cover (%) from which an hour counts as cloudy."""

SKY_CLEAR = "clear"
SKY_CLOUDY = "cloudy"
SKY_ANY = "any"
"""Stored when no weather entity is set."""

Sun = tuple[float, float]
"""Elevation and compass azimuth in degrees."""
Cell = tuple[str, int, int]


def sky_of(cloud_cover: float | None) -> str | None:
    """Clear or cloudy from cloud cover in percent; None when unknown."""
    if cloud_cover is None:
        return None
    return SKY_CLOUDY if cloud_cover >= CLOUDY_FROM else SKY_CLEAR


def _bins(sun: Sun) -> tuple[int, int]:
    elevation, azimuth = sun
    return int(elevation // ELEVATION_STEP), int(azimuth % 360 // AZIMUTH_STEP)


class SolarCorrector:
    """Learns how far an external forecast is off, per patch of sky and sky type."""

    def __init__(self) -> None:
        self._cells: dict[Cell, tuple[float, int]] = {}

    def update(self, sun: Sun, sky: str | None, forecast_kw: float, actual_kw: float) -> None:
        """Learn from one observation."""
        if forecast_kw < MIN_FORECAST_KW or actual_kw < 0 or sun[0] <= 0:
            return
        ratio = min(max(actual_kw / forecast_kw, RATIO_LIMITS[0]), RATIO_LIMITS[1])
        key = (sky or SKY_ANY, *_bins(sun))
        current, count = self._cells.get(key, (1.0, 0))
        count += 1
        alpha = max(1.0 / count, ALPHA_FLOOR)
        self._cells[key] = (current + alpha * (ratio - current), count)

    def _pooled(self, keys: Iterable[Cell]) -> float | None:
        weight = 0
        ratio_sum = 0.0
        for key in keys:
            if key in self._cells:
                ratio, count = self._cells[key]
                ratio_sum += ratio * count
                weight += count
        return ratio_sum / weight if weight >= MIN_SAMPLES else None

    def factor(self, sun: Sun, sky: str | None) -> float:
        """Multiplier for the forecast with the sun here and this sky.

        Uses the patch itself when it has enough observations, otherwise the
        patches around it, otherwise no correction. An unknown sky pools clear
        and cloudy observations.
        """
        if sun[0] <= 0:
            return 1.0
        skies = (sky,) if sky is not None else (SKY_CLEAR, SKY_CLOUDY, SKY_ANY)
        elevation, azimuth = _bins(sun)
        exact = self._pooled((s, elevation, azimuth) for s in skies)
        if exact is not None:
            return exact
        around = self._pooled(
            (s, elevation + de, (azimuth + da) % (360 // AZIMUTH_STEP))
            for s in skies
            for de in (-1, 0, 1)
            for da in (-1, 0, 1)
        )
        return around if around is not None else 1.0

    def apply(
        self, suns: Sequence[Sun], skies: Sequence[str | None], forecast_kw: Sequence[float]
    ) -> list[float]:
        """Correct a forecast series."""
        return [
            max(0.0, value * self.factor(sun, sky))
            for sun, sky, value in zip(suns, skies, forecast_kw, strict=True)
        ]

    def table(self) -> list[dict[str, Any]]:
        """What has been learned, for diagnostics."""
        return [
            {
                "sky": sky,
                "elevation": [e * ELEVATION_STEP, (e + 1) * ELEVATION_STEP],
                "azimuth": [a * AZIMUTH_STEP, (a + 1) * AZIMUTH_STEP],
                "ratio": round(ratio, 3),
                "observations": count,
            }
            for (sky, e, a), (ratio, count) in sorted(self._cells.items())
        ]

    def as_dict(self) -> dict[str, Any]:
        """Serialise for storage."""
        return {
            "version": CORRECTION_VERSION,
            "cells": {
                f"{s}|{e}|{a}": [round(r, 4), c] for (s, e, a), (r, c) in self._cells.items()
            },
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> SolarCorrector:
        """Restore from storage. Older per-hour data is dropped: it cannot be mapped."""
        model = cls()
        if not data or data.get("version") != CORRECTION_VERSION:
            return model
        cells = data.get("cells", {})
        if isinstance(cells, Mapping):
            for key, value in cells.items():
                try:
                    sky, elevation, azimuth = str(key).split("|")
                    ratio, count = value
                    model._cells[(sky, int(elevation), int(azimuth))] = (float(ratio), int(count))
                except (TypeError, ValueError):
                    continue
        return model
