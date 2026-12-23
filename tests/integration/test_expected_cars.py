"""Cars planned before they are plugged in, the plug-in reminder and one-off departures."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.util import dt as dt_util

from .conftest import CAR_ID
from .test_control import coordinator_of, plug_in_family_car, refresh, tags

TRACKER = "device_tracker.family_car"


def _place(hass: HomeAssistant, state: str, km_north: float = 0.0) -> None:
    hass.states.async_set(
        TRACKER,
        state,
        {
            "latitude": hass.config.latitude + km_north / 111.2,
            "longitude": hass.config.longitude,
        },
    )


async def test_car_at_home_is_planned_and_reminded(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry()
    coordinator = coordinator_of(entry)
    coordinator.cars[CAR_ID].tracker = TRACKER
    # Leaving in 3 hours with 30 kWh to add: charging has to start now.
    coordinator.state.car(CAR_ID).departure_override = (
        dt_util.utcnow() + timedelta(hours=3)
    ).isoformat()
    _place(hass, "home")
    coordinator.request_replan()
    await refresh(hass, entry)
    view = coordinator.data.cars[CAR_ID]
    assert not view.at_charger
    assert view.home_unplugged
    assert view.expected_arrival is not None
    plan = coordinator.plan
    assert plan is not None
    assert plan.cars[CAR_ID].energy_kwh > 0
    # Nothing is switched for a car that is not plugged in.
    assert coordinator.controller.assignments().get("charger1") is None
    # Its charging starts now, so a reminder goes out.
    assert any(f"plug_in_{CAR_ID}" in t for t in tags(notify_calls))

    await plug_in_family_car(hass, entry)
    await refresh(hass, entry)
    cleared = [c for c in notify_calls if c.data.get("message") == "clear_notification"]
    assert any(f"plug_in_{CAR_ID}" in str(c.data["data"]["tag"]) for c in cleared)


async def test_nearby_car_arrives_and_far_car_is_not_planned(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    entry = await setup_entry()
    coordinator = coordinator_of(entry)
    car = coordinator.cars[CAR_ID]
    car.tracker = TRACKER
    _place(hass, "not_home", km_north=30)
    coordinator.request_replan()
    await refresh(hass, entry)
    view = coordinator.data.cars[CAR_ID]
    assert view.expected_arrival is not None
    assert not view.home_unplugged
    assert view.expected_level is not None
    assert view.expected_level < 40

    _place(hass, "not_home", km_north=600)
    coordinator.request_replan()
    await refresh(hass, entry)
    view = coordinator.data.cars[CAR_ID]
    assert view.expected_arrival is None
    assert coordinator.plan is not None
    assert coordinator.plan.cars.get(CAR_ID) is None


async def test_next_departure_overrides_and_clears(
    hass: HomeAssistant, setup_entry: Callable[..., Any], freezer: Any
) -> None:
    entry = await setup_entry()
    coordinator = coordinator_of(entry)
    await plug_in_family_car(hass, entry)
    later = dt_util.utcnow() + timedelta(days=3)
    await hass.services.async_call(
        "datetime",
        "set_value",
        {"entity_id": "datetime.family_car_next_departure", "datetime": later},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert coordinator.data.cars[CAR_ID].departure == later.replace(microsecond=0)
    state = hass.states.get("datetime.family_car_next_departure")
    assert state is not None
    assert state.state != "unknown"

    freezer.tick(timedelta(days=3, minutes=1))
    coordinator.request_replan()
    await refresh(hass, entry)
    assert coordinator.state.car(CAR_ID).departure_override is None
    departure = coordinator.data.cars[CAR_ID].departure
    assert departure is not None
    assert departure - dt_util.utcnow() < timedelta(days=1)
