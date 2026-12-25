"""Pause-until for the whole planner, the battery and each car; next departure per car."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from homeassistant.components.datetime import DateTimeEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import HepConfigEntry, HepCoordinator
from .entity import BATTERY_DEVICE, HepEntity
from .store import RuntimeState, parse_dt

PARALLEL_UPDATES = 0

type Getter = Callable[[RuntimeState], str | None]
type Setter = Callable[[RuntimeState, str | None], None]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HepConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the pause entities."""
    coordinator = entry.runtime_data

    def set_all(state: RuntimeState, value: str | None) -> None:
        state.all_paused_until = value

    def set_battery(state: RuntimeState, value: str | None) -> None:
        state.battery_paused_until = value

    entities: list[DateTimeEntity] = [
        PausedUntil(coordinator, "paused_until", lambda s: s.all_paused_until, set_all)
    ]
    if coordinator.battery is not None:
        entities.append(
            PausedUntil(
                coordinator,
                "battery_paused_until",
                lambda s: s.battery_paused_until,
                set_battery,
                BATTERY_DEVICE,
            )
        )
    if coordinator.trips.persons:
        entities.append(ExpectedHome(coordinator, "expected_home"))
    async_add_entities(entities)
    for car_id in coordinator.cars:

        def get_car(state: RuntimeState, car_id: str = car_id) -> str | None:
            return state.car(car_id).paused_until

        def set_car(state: RuntimeState, value: str | None, car_id: str = car_id) -> None:
            state.car(car_id).paused_until = value

        def get_departure(state: RuntimeState, car_id: str = car_id) -> str | None:
            return state.car(car_id).departure_override

        def set_departure(state: RuntimeState, value: str | None, car_id: str = car_id) -> None:
            state.car(car_id).departure_override = value

        async_add_entities(
            [
                PausedUntil(coordinator, "car_paused_until", get_car, set_car, car_id),
                PausedUntil(coordinator, "next_departure", get_departure, set_departure, car_id),
            ],
            config_subentry_id=car_id,
        )


class PausedUntil(HepEntity, DateTimeEntity):
    """A stored date and time: a pause end, or a car's one-off departure.

    A time in the past clears it.
    """

    def __init__(
        self,
        coordinator: HepCoordinator,
        key: str,
        getter: Getter,
        setter: Setter,
        part: str | None = None,
    ) -> None:
        """Create the entity."""
        super().__init__(coordinator, key, part)
        self._getter = getter
        self._setter = setter

    @property
    def native_value(self) -> datetime | None:
        """Pause end, if any."""
        return parse_dt(self._getter(self.coordinator.state))

    async def async_set_value(self, value: datetime) -> None:
        """Set the time; a time in the past clears it."""
        self._setter(
            self.coordinator.state, value.isoformat() if value > dt_util.utcnow() else None
        )
        await self.coordinator.store.async_save()
        self.coordinator.request_replan()
        await self.coordinator.async_request_refresh()
        self.async_write_ha_state()


class ExpectedHome(HepEntity, DateTimeEntity):
    """When the household is back from a trip, as set by hand or in the notification.

    Counts while nobody is home, and is cleared when someone comes home. A time
    in the past clears it.
    """

    _unrecorded_attributes = frozenset({"trips"})

    @property
    def native_value(self) -> datetime | None:
        """The stored return, if any."""
        return self.coordinator.trips.return_at

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The trips read from the calendars."""
        return self.coordinator.trips.attributes()

    async def async_set_value(self, value: datetime) -> None:
        """Set the return."""
        await self.coordinator.trips.async_set_return(value)
        self.async_write_ha_state()
