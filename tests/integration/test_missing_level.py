"""A car whose battery level is missing is asked for it; vacation mode at home."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.common import async_mock_service

from custom_components.home_energy_planner.planner.load_forecast import DayKind, Occupancy

from .conftest import CAR_DATA, CAR_ID, ENTRY_DATA

BUTTON = "button.car_update"
LEVEL = "sensor.test_car_level"


async def _coordinator(setup_entry: Callable[..., Any], **data: Any) -> Any:
    car = {**CAR_DATA, "update_button": BUTTON, "soc_sensor": LEVEL}
    entry = await setup_entry(
        data={**ENTRY_DATA, **data},
        subentries=[
            ConfigSubentryData(
                data=car,
                subentry_id=CAR_ID,
                subentry_type="car",
                title="Family car",
                unique_id=None,
            )
        ],
    )
    return entry.runtime_data


async def _run(
    hass: HomeAssistant, coordinator: Any, freezer: FrozenDateTimeFactory, minutes: int
) -> None:
    for _ in range(minutes // 5):
        freezer.tick(timedelta(minutes=5))
        await coordinator.async_refresh()
        await hass.async_block_till_done()


async def test_asks_again_ever_more_rarely(
    hass: HomeAssistant, setup_entry: Callable[..., Any], freezer: FrozenDateTimeFactory
) -> None:
    hass.states.async_set(BUTTON, "unknown")
    hass.states.async_set(LEVEL, "unknown")
    coordinator = await _coordinator(setup_entry)
    presses = async_mock_service(hass, "button", "press")
    assert not coordinator.state.control  # also while it only compares
    assert not presses
    await _run(hass, coordinator, freezer, 10)
    assert [c.data["entity_id"] for c in presses] == [BUTTON]
    await _run(hass, coordinator, freezer, 24 * 60)
    # After 0, 1, 3, 7 and 15 hours.
    assert len(presses) == 5

    hass.states.async_set(LEVEL, "70")
    await _run(hass, coordinator, freezer, 10)
    hass.states.async_set(LEVEL, "unknown")
    await _run(hass, coordinator, freezer, 15)
    assert len(presses) == 6


@pytest.mark.parametrize(("level", "button"), [("70", "unknown"), ("unknown", "unavailable")])
async def test_does_not_ask(
    hass: HomeAssistant,
    setup_entry: Callable[..., Any],
    freezer: FrozenDateTimeFactory,
    level: str,
    button: str,
) -> None:
    hass.states.async_set(BUTTON, button)
    hass.states.async_set(LEVEL, level)
    coordinator = await _coordinator(setup_entry)
    presses = async_mock_service(hass, "button", "press")
    await _run(hass, coordinator, freezer, 120)
    assert not presses


async def test_vacation_at_home(hass: HomeAssistant, setup_entry: Callable[..., Any]) -> None:
    from custom_components.home_energy_planner.planner.context import slot_context

    hass.states.async_set("person.anna", "home")
    hass.states.async_set("input_boolean.vacation", "on")
    hass.states.async_set(LEVEL, "50")
    coordinator = await _coordinator(
        setup_entry, persons=["person.anna"], vacation_entity="input_boolean.vacation"
    )
    from homeassistant.util import dt as dt_util

    now = dt_util.now()
    context = slot_context(coordinator._household(now), now + timedelta(hours=5))
    assert (context.day, context.occupancy) == (DayKind.OFF, Occupancy.HOME)
    car = coordinator.cars[CAR_ID]
    assert coordinator._arrival(car, 50.0, dt_util.utcnow()) is not None
