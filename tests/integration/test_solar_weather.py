"""Cloud cover from a weather entity for the solar forecast correction."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.util import dt as dt_util

from custom_components.home_energy_planner.const import CONF_WEATHER_ENTITY

from .conftest import ENTRY_DATA
from .test_control import coordinator_of

WEATHER = "weather.test_home"


async def test_cloud_forecast_sorts_hours_into_clear_and_cloudy(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    now = dt_util.utcnow()
    hour = now.replace(minute=0, second=0, microsecond=0)
    hass.states.async_set(WEATHER, "sunny", {"cloud_coverage": 10})

    async def forecasts(call: ServiceCall) -> dict[str, Any]:
        return {
            WEATHER: {
                "forecast": [
                    {"datetime": (hour + timedelta(hours=1)).isoformat(), "cloud_coverage": 90},
                    {"datetime": (hour + timedelta(hours=2)).isoformat(), "cloud_coverage": 5},
                    {"datetime": (hour + timedelta(hours=3)).isoformat()},
                ]
            }
        }

    hass.services.async_register(
        "weather", "get_forecasts", forecasts, supports_response=SupportsResponse.ONLY
    )
    entry = await setup_entry(data={**ENTRY_DATA, CONF_WEATHER_ENTITY: WEATHER})
    coordinator = coordinator_of(entry)
    await coordinator._async_update_clouds(now)

    assert coordinator._sky_at(now) == "clear"  # the current hour comes from the entity
    assert coordinator._sky_at(hour + timedelta(hours=1, minutes=15)) == "cloudy"
    assert coordinator._sky_at(hour + timedelta(hours=2)) == "clear"
    assert coordinator._sky_at(hour + timedelta(hours=3)) is None


async def test_no_weather_entity_or_service_is_harmless(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    entry = await setup_entry(data={**ENTRY_DATA, CONF_WEATHER_ENTITY: WEATHER})
    coordinator = coordinator_of(entry)
    await coordinator._async_update_clouds(dt_util.utcnow())  # no such service
    assert coordinator._cloud_now() is None
    assert coordinator._sky_at(dt_util.utcnow() + timedelta(hours=1)) is None


async def test_without_weather_entity_the_sky_is_unknown(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    coordinator = coordinator_of(await setup_entry())
    hass.states.async_set(WEATHER, "sunny", {"cloud_coverage": 10})
    assert coordinator._sky_at(dt_util.utcnow()) is None
