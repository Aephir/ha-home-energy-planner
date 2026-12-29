"""Carry out the plan, guard the main fuse, and handle manual changes."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
import logging
import math
from typing import TYPE_CHECKING, Any

from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.util import dt as dt_util

from .adapters import CHARGING_POWER_KW, Car, SwitchCharger
from .const import (
    CONF_CAR_POLL_MINUTES,
    CONF_FUSE_A,
    CONF_IDENTIFY_MINUTES,
    CONF_MIN_SWITCH_MINUTES,
    CONF_PHASE_CURRENT_SENSORS,
    CONF_UNKNOWN_CAR_ACTION,
    CONF_VOLTAGE,
    CONF_WATCHDOG_ENABLED,
    CONF_WATCHDOG_HARD_FACTOR,
    CONF_WATCHDOG_LIMIT_A,
    CONF_WATCHDOG_READINGS,
    CONF_WATCHDOG_RESUME_A,
    CONF_WATCHDOG_RESUME_MINUTES,
    CONF_WATCHDOG_THROTTLE,
    DOMAIN,
    EVENT_ACTION,
    MIN_DWELL_SECONDS,
    MODE_MANUAL,
    MODE_NOW,
    MODE_OFF,
    MODE_SMART,
    UNKNOWN_HOURS_CHOICES,
    UNKNOWN_HOURS_PREFIX,
    UNKNOWN_NOW,
    UNKNOWN_OFF,
    UNKNOWN_SMART,
    VERIFY_SECONDS,
    unknown_hours,
)
from .inputs import float_state, is_on
from .planner.fuse import FuseGuard, GuardAction, GuardConfig
from .planner.models import BatteryIntent
from .store import is_paused, parse_dt

if TYPE_CHECKING:
    from .coordinator import HepCoordinator

_LOGGER = logging.getLogger(__name__)

UNKNOWN_CAR = "unknown"
GUARD_DEBOUNCE = 2.0
PRE_START_REFRESH = timedelta(minutes=30)
MISSING_GRACE = timedelta(minutes=5)
"""How long a car's battery level may be missing before the car is asked for it."""
MISSING_MAX_WAIT = timedelta(days=1)
CONFLICT_PLATFORM = "ev_smart_charging"
CONFLICT_KEY = "smart_charging_activated"
CONFLICT_UNIQUE_SUFFIX = ".switch.smartchargingactivated"
PHASE_STALE = timedelta(minutes=3)
"""A phase reading older than this is treated as missing."""
PHASE_ALERT_AFTER = timedelta(minutes=2)
OFFER_TIMEOUT = timedelta(minutes=15)
"""Unanswered offer to restart at a lower current: start anyway (car beats battery)."""
OWN_ECHO_WINDOW = timedelta(minutes=5)
"""How long after a command a matching state change still counts as ours."""
RESET_WINDOW = timedelta(hours=1)
MAX_RESETS = 3
"""Times within the window the battery may leave our mode by itself before we stop correcting it."""
BUSY_GAP = timedelta(hours=4)
"""A job of the battery's own may go quiet this long (while a car charges) and still be running."""
BUSY_GAP_FULL = timedelta(minutes=15)
"""The same once the battery is full."""
BUSY_FULL_SOC = 98.0


OVERRIDE_WORDS = {
    BatteryIntent.GRID_CHARGE: "charge from the grid",
    BatteryIntent.EXPORT: "sell",
    BatteryIntent.SELF_USE: "cover the house only",
    BatteryIntent.IDLE: "hold its charge",
}
"""How an overridden battery mode is described in notifications."""


class Controller:
    """Applies the plan to the hardware."""

    def __init__(self, coordinator: HepCoordinator) -> None:
        self.coordinator = coordinator
        self.hass = coordinator.hass
        self._assignments: dict[str, str | None] = dict.fromkeys(coordinator.chargers)
        self._identify_started: dict[str, datetime] = {}
        self._missing: dict[str, tuple[datetime, int]] = {}
        """Cars without a battery level: when to ask them, and the tries so far."""

        self._unknown_choice: dict[str, str] = {}
        self.overrides: dict[str, datetime | None] = {}
        """Charger id to override end; ``None`` means until unplugged."""

        self._watchdog_hold: set[str] = set()
        self._battery_switch: datetime | None = None
        self._battery_desired: BatteryIntent | None = None
        self._verify_at: datetime | None = None
        self._battery_retried = False
        self._battery_option: str | None = None
        """The last mode the battery reported, kept while it is offline."""
        self._battery_resets: list[datetime] = []
        self.battery_mismatch = False
        self.battery_held = False
        """The watchdog has stopped the battery's grid charging."""
        self._own_mode = False
        """The planner is in control and has put the battery in its own mode for now."""
        self.peak_phase_a: float | None = None
        self.overload = False
        self.guard = FuseGuard(self._guard_config())
        self._unsubs: list[CALLBACK_TYPE] = []
        self._guard_pending: CALLBACK_TYPE | None = None
        self._conflict_warned = False
        self._planned_amps: dict[str, int] = {}
        """Car id to the current set because the fuse leaves less than full power."""
        self._plan_amps_before: dict[str, int] = {}

        self._conflict_turned_off: list[str] = []
        self._phase_missing_since: datetime | None = None
        self._phase_warned = False
        self._car_stopped: set[str] = set()
        self._offer_at: datetime | None = None
        self._offer_declined = False
        """Cars the watchdog stopped through their own integration."""
        self._amps_before: int | None = None
        """The car's own current before the watchdog or the plan lowered it."""
        self._plan_override_until: datetime | None = None
        """End of the override announced to the user."""
        self._plan_override_declined: datetime | None = None
        """The user let the battery decide until then."""

    # ------------------------------------------------------------- lifecycle

    def _guard_config(self) -> GuardConfig:
        option = self.coordinator.option
        fuse = float(self.coordinator.config_value(CONF_FUSE_A) or 25)
        limit = float(option(CONF_WATCHDOG_LIMIT_A) or fuse)
        resume = option(CONF_WATCHDOG_RESUME_A)
        return GuardConfig(
            limit_a=limit,
            consecutive=int(option(CONF_WATCHDOG_READINGS)),
            hard_factor=float(option(CONF_WATCHDOG_HARD_FACTOR)),
            resume_below_a=float(resume) if resume else limit - 3,
            resume_after=timedelta(minutes=float(option(CONF_WATCHDOG_RESUME_MINUTES))),
            throttle=bool(option(CONF_WATCHDOG_THROTTLE)),
        )

    @callback
    def async_start(self) -> None:
        """Subscribe to the entities we react to."""
        phases: list[str] = self.coordinator.config_value(CONF_PHASE_CURRENT_SENSORS) or []
        if phases:
            self._unsubs.append(
                async_track_state_change_event(self.hass, phases, self._phase_changed)
            )
        battery = self.coordinator.battery
        if battery is not None:
            self._battery_option = battery.current_option()
            self._unsubs.append(
                async_track_state_change_event(self.hass, [battery.select], self._battery_changed)
            )
        switches = [c.switch for c in self.coordinator.chargers.values()]
        if switches:
            self._unsubs.append(
                async_track_state_change_event(self.hass, switches, self._switch_changed)
            )
        notifier = self.coordinator.notifier
        notifier.register("override_", self._override_answer)
        notifier.register("identify_", self._identify_answer)
        notifier.register("takeover", self._takeover_answer)
        notifier.register("conflict", self._conflict_answer)
        notifier.register("battery_override", self._battery_override_answer)
        notifier.register("battery_reset", self._battery_override_answer)
        notifier.register("fuse_resume", self._resume_answer)
        notifier.register("battery_plan", self._plan_override_answer)

    @callback
    def async_stop(self) -> None:
        """Unsubscribe."""
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        if self._guard_pending:
            self._guard_pending()
            self._guard_pending = None

    # ------------------------------------------------------------- cars

    def assignments(self) -> dict[str, str]:
        """Charger id to the car at it (or ``unknown``)."""
        return {c: a for c, a in self._assignments.items() if a is not None}

    def unknown_action(self, charger_id: str) -> str:
        """What to do with an unidentified car at a charger."""
        return self._unknown_choice.get(
            charger_id, str(self.coordinator.option(CONF_UNKNOWN_CAR_ACTION))
        )

    def _cars_for(self, charger_id: str) -> list[str]:
        coordinator = self.coordinator
        single = len(coordinator.chargers) == 1
        return [
            car_id
            for car_id, car in coordinator.cars.items()
            if car.charger_id == charger_id or (car.charger_id is None and single)
        ]

    def _set_override(self, charger_id: str, until: datetime | None, active: bool) -> None:
        state = self.coordinator.state
        car_id = self._assignments.get(charger_id)
        if active:
            self.overrides[charger_id] = until
        else:
            self.overrides.pop(charger_id, None)
        if car_id and car_id != UNKNOWN_CAR:
            car_state = state.car(car_id)
            car_state.manual_until = (until.isoformat() if until else "") if active else None
        self.coordinator.store.async_schedule_save()

    def override_active(self, charger_id: str, now: datetime) -> bool:
        """Whether a manual override holds the charger."""
        if charger_id not in self.overrides:
            return False
        until = self.overrides[charger_id]
        if until is not None and until <= now:
            self._set_override(charger_id, None, False)
            return False
        return True

    def update_assignments(self, now: datetime) -> None:
        """Work out which car is at which charger."""
        coordinator = self.coordinator
        for charger_id, charger in coordinator.chargers.items():
            status = charger.status()
            current = self._assignments.get(charger_id)
            if status.connected is None:
                continue  # charger can't tell right now: keep what we know
            if not status.connected:
                if current not in (None, UNKNOWN_CAR):
                    self._session_ended(current)
                self._clear_stale_overrides(charger_id)
                if charger_id in self._watchdog_hold or (
                    current is not None and self.guard.car_held
                ):
                    self._watchdog_hold.discard(charger_id)
                    if not self._watchdog_hold:
                        self.guard.reset()
                if current is not None or charger_id in self.overrides:
                    self._set_override(charger_id, None, False)
                    self._assignments[charger_id] = None
                    self._unknown_choice.pop(charger_id, None)
                    self.hass.async_create_task(
                        coordinator.notifier.async_clear(f"identify_{charger_id}")
                    )
                    coordinator.request_replan()
                self._identify_started.pop(charger_id, None)
                continue
            if current is not None and current != UNKNOWN_CAR:
                continue
            found = [
                car_id
                for car_id in self._cars_for(charger_id)
                if not coordinator.cars[car_id].manual and coordinator.cars[car_id].at_charger()
            ]
            if found:
                self._assignments[charger_id] = found[0]
                self._restore_override(charger_id, found[0], now)
                self._identify_started.pop(charger_id, None)
                coordinator.request_replan()
                if current == UNKNOWN_CAR:
                    self.hass.async_create_task(
                        coordinator.notifier.async_clear(f"identify_{charger_id}")
                    )
                continue
            if current == UNKNOWN_CAR:
                continue
            started = self._identify_started.get(charger_id)
            if started is None:
                self._identify_started[charger_id] = now
                self.hass.async_create_task(self._async_refresh_cars(charger_id, now))
                continue
            wait = timedelta(minutes=float(coordinator.option(CONF_IDENTIFY_MINUTES)))
            if now - started >= wait:
                self._assignments[charger_id] = UNKNOWN_CAR
                self._identify_started.pop(charger_id, None)
                coordinator.request_replan()
                self.hass.async_create_task(self._async_ask_identity(charger_id))

    def _session_ended(self, car_id: str) -> None:
        """A known car was unplugged: "charge now" lasts one session only."""
        car_state = self.coordinator.state.car(car_id)
        if car_state.mode == MODE_NOW:
            car_state.mode = MODE_SMART
            self.coordinator.store.async_schedule_save()
            self._fire("car_mode", car=car_id, mode=MODE_SMART, reason="unplugged")

    def _clear_stale_overrides(self, charger_id: str) -> None:
        """Forget stored overrides of cars that are not plugged in here."""
        state = self.coordinator.state
        for car_id in self._cars_for(charger_id):
            if (
                state.car(car_id).manual_until is not None
                and car_id not in self._assignments.values()
            ):
                state.car(car_id).manual_until = None
                self.coordinator.store.async_schedule_save()

    def _restore_override(self, charger_id: str, car_id: str, now: datetime) -> None:
        """Bring back a manual override that was active before a restart."""
        car_state = self.coordinator.state.car(car_id)
        value = car_state.manual_until
        if value is None or charger_id in self.overrides:
            return
        until = parse_dt(value)
        if value and (until is None or until <= now):
            car_state.manual_until = None
            self.coordinator.store.async_schedule_save()
            return
        self.overrides[charger_id] = until

    async def _async_refresh_cars(self, charger_id: str, now: datetime) -> None:
        """Ask integrated cars for fresh data when a car is plugged in."""
        for car_id in self._cars_for(charger_id):
            await self._async_force_update(car_id, now, ignore_limit=True)

    async def _async_force_update(
        self, car_id: str, now: datetime, ignore_limit: bool = False
    ) -> None:
        coordinator = self.coordinator
        car = coordinator.cars[car_id]
        last = parse_dt(coordinator.state.last_force_update.get(car_id))
        limit = timedelta(minutes=float(coordinator.option(CONF_CAR_POLL_MINUTES)))
        if not ignore_limit and last is not None and now - last < limit:
            return
        if await car.async_force_update():
            coordinator.state.last_force_update[car_id] = now.isoformat()
            coordinator.store.async_schedule_save()

    async def _async_ask_identity(self, charger_id: str) -> None:
        coordinator = self.coordinator
        charger = coordinator.chargers[charger_id]
        actions = [(car_id, coordinator.cars[car_id].name) for car_id in self._cars_for(charger_id)]
        actions = actions[:2]
        actions.append((UNKNOWN_NOW, "Charge now"))
        actions.extend(
            (f"{UNKNOWN_HOURS_PREFIX}{hours}", f"Cheapest {hours} h")
            for hours in UNKNOWN_HOURS_CHOICES
        )
        actions.append((UNKNOWN_OFF, "Don't charge"))
        fallback = str(coordinator.option(CONF_UNKNOWN_CAR_ACTION))
        await coordinator.notifier.async_send(
            f"identify_{charger_id}",
            f"Car plugged in at {charger.name}",
            "No known car reports being plugged in. Pick a car, or how long it should "
            f"charge in the cheapest hours. Until you answer: {fallback.replace('_', ' ')}.",
            actions,
        )

    async def _identify_answer(self, topic: str, choice: str) -> None:
        charger_id = topic.removeprefix("identify_")
        if charger_id not in self.coordinator.chargers:
            return
        await self.async_identify(charger_id, choice)

    async def async_identify(self, charger_id: str, choice: str) -> None:
        """Say which car is at a charger, or what to do with an unknown car."""
        coordinator = self.coordinator
        if choice in coordinator.cars:
            self._assignments[charger_id] = choice
        elif choice in (UNKNOWN_NOW, UNKNOWN_OFF, UNKNOWN_SMART) or unknown_hours(choice):
            self._assignments[charger_id] = UNKNOWN_CAR
            self._unknown_choice[charger_id] = choice
        else:
            return
        await coordinator.notifier.async_clear(f"identify_{charger_id}")
        self._fire("identified", charger=charger_id, choice=choice)
        coordinator.request_replan()
        await coordinator.async_request_refresh()

    # ------------------------------------------------------------- overrides

    async def _switch_changed(self, event: Event[EventStateChangedData]) -> None:
        new = event.data["new_state"]
        old = event.data["old_state"]
        if new is None or old is None or new.state == old.state:
            return
        if new.state not in (STATE_ON, STATE_OFF) or old.state not in (STATE_ON, STATE_OFF):
            return
        if self.coordinator.contexts.is_ours(new.context):
            return
        charger_id = next(
            (c for c, ch in self.coordinator.chargers.items() if ch.switch == new.entity_id),
            None,
        )
        if charger_id is None:
            return
        charger = self.coordinator.chargers[charger_id]
        if self._expected_switch(charger, new.state == STATE_ON, dt_util.utcnow()):
            return
        self._set_override(charger_id, None, True)
        self._fire("manual_override", charger=charger_id, state=new.state)
        await self.coordinator.notifier.async_send(
            f"override_{charger_id}",
            f"{charger.name} switched by hand",
            f"Charging was turned {new.state}. Automatic control is paused for this charger "
            "until the car is unplugged.",
            [("keep", "Keep manual"), ("2", "2 h"), ("6", "6 h"), ("auto", "Back to automatic")],
        )
        self.coordinator.data.chargers = self.charger_views()
        self.coordinator.async_update_listeners()

    def _expected_switch(self, charger: SwitchCharger, on: bool, now: datetime) -> bool:
        """Whether a switch change without our context is still not a manual one.

        * It matches what we last asked for, shortly after we asked: the
          charger's cloud reported our own command late.
        * It switched off because the session ended: the car is full or
          stopped drawing power, so the charger was no longer charging.
        """
        recent = charger.last_switch is not None and now - charger.last_switch <= OWN_ECHO_WINDOW
        if recent and charger.requested == on:
            return True
        if on:
            return False
        status = charger.status()
        if charger.state_sensor and status.connected and not status.charging:
            return True
        return status.power_kw is not None and status.power_kw <= CHARGING_POWER_KW

    async def _override_answer(self, topic: str, choice: str) -> None:
        charger_id = topic.removeprefix("override_")
        await self.async_set_override(charger_id, choice)

    async def async_set_override(self, charger_id: str, choice: str) -> None:
        """Keep, time-limit or end a manual override."""
        if charger_id not in self.coordinator.chargers:
            return
        now = dt_util.utcnow()
        if choice == "auto":
            self._set_override(charger_id, None, False)
        elif choice == "keep":
            self._set_override(charger_id, None, True)
        else:
            try:
                hours = float(choice)
            except ValueError:
                return
            self._set_override(charger_id, now + timedelta(hours=hours), True)
        self.coordinator.request_replan()
        await self.coordinator.async_request_refresh()

    # ------------------------------------------------------------- watchdog

    async def _phase_changed(self, event: Event[EventStateChangedData]) -> None:
        if self._guard_pending is not None:
            return
        self._guard_pending = async_call_later(self.hass, GUARD_DEBOUNCE, self._guard_tick)

    async def _guard_tick(self, _now: datetime) -> None:
        self._guard_pending = None
        await self.async_check_fuse(dt_util.utcnow())

    def _phase_sensors_quiet(self, now: datetime) -> bool:
        """Whether a phase sensor has not reported for a while."""
        sensors: list[str] = self.coordinator.config_value(CONF_PHASE_CURRENT_SENSORS) or []
        for sensor in sensors:
            state = self.hass.states.get(sensor)
            if state is None or now - state.last_reported > PHASE_STALE:
                return True
        return False

    def _battery_grid_charging(self) -> bool:
        """Whether the battery is, or may be, grid charging under the planner's control.

        A battery the planner has put in its own mode may charge whenever it
        likes, and does not tell, so it counts as charging.
        """
        battery = self.coordinator.battery
        if battery is None:
            return False
        return self._own_mode or (
            self.coordinator.state.controller_was_on is not None
            and battery.current_intent() is BatteryIntent.GRID_CHARGE
        )

    def _phase_readings(self, now: datetime) -> tuple[list[float], list[str]]:
        """Phase currents, estimating any that are unavailable or stale.

        Returns the currents and the sensors that had to be estimated. An
        estimate is the house load (measured, or the cautious forecast) spread
        over the phases, plus each charging car on the busiest phase.
        """
        coordinator = self.coordinator
        sensors: list[str] = coordinator.config_value(CONF_PHASE_CURRENT_SENSORS) or []
        missing: list[str] = []
        values: list[float | None] = []
        for sensor in sensors:
            state = self.hass.states.get(sensor)
            value = float_state(self.hass, sensor)
            if state is None or value is None or now - state.last_reported > PHASE_STALE:
                missing.append(sensor)
                values.append(None)
            else:
                values.append(abs(value))
        if not missing:
            return [float(v) for v in values if v is not None], []
        voltage = float(coordinator.config_value(CONF_VOLTAGE) or 230)
        phases = max(1, len(sensors))
        house = coordinator.house_load_now()
        if house is None:
            house = coordinator.load_high_now or 0.0
        car_kw = 0.0
        for charger in coordinator.chargers.values():
            status = charger.status()
            if status.charging:
                power = status.power_kw if status.power_kw is not None else charger.max_kw
                car_kw += power / max(1, charger.phases)
        estimate = (house / phases + car_kw) * 1000 / voltage
        return [estimate if v is None else v for v in values], missing

    async def _async_phase_alert(self, now: datetime, missing: list[str]) -> None:
        """Warn (once) while the phase sensors are unavailable, and clear it after."""
        coordinator = self.coordinator
        issue_id = f"fuse_sensors_{coordinator.entry.entry_id}"
        if not missing:
            self._phase_missing_since = None
            if self._phase_warned:
                self._phase_warned = False
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)
                await coordinator.notifier.async_clear("fuse_sensors", alert=True)
            return
        if self._phase_missing_since is None:
            self._phase_missing_since = now
        if self._phase_warned or now - self._phase_missing_since < PHASE_ALERT_AFTER:
            return
        self._phase_warned = True
        names = ", ".join(missing)
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key="fuse_sensors",
            translation_placeholders={"entities": names},
        )
        await coordinator.notifier.async_send(
            "fuse_sensors",
            "Fuse watchdog is estimating",
            f"No current reading from {names}. The watchdog now estimates the phase current "
            "from house load and car power, and acts on that estimate.",
            alert=True,
        )

    async def async_check_fuse(self, now: datetime) -> None:
        """Read the phase currents and act on overload."""
        coordinator = self.coordinator
        sensors: list[str] = coordinator.config_value(CONF_PHASE_CURRENT_SENSORS) or []
        if not sensors:
            return
        values, missing = self._phase_readings(now)
        await self._async_phase_alert(now, missing)
        self.peak_phase_a = max(values)
        self.overload = self.peak_phase_a > self.guard.config.limit_a
        if not coordinator.option(CONF_WATCHDOG_ENABLED):
            return
        charging = [cid for cid, ch in coordinator.chargers.items() if ch.status().charging]
        car_charger = next(iter(charging), None) or next(iter(self._watchdog_hold), None)
        car = None
        if car_charger is not None:
            charger = coordinator.chargers[car_charger]
            self.guard.config = replace(
                self.guard.config, min_amps=charger.min_amps, max_amps=charger.max_amps
            )
            car_id = self._assignments.get(car_charger)
            if car_id and car_id in coordinator.cars:
                car = coordinator.cars[car_id]
        status = car.status() if car else None
        decision = self.guard.step(
            now,
            values,
            bool(charging),
            status.amps if status else None,
            bool(car and car.can_throttle),
            self._battery_grid_charging(),
        )
        notifier = coordinator.notifier
        if decision.hold_battery:
            await self._async_hold_battery()
        if decision.release_battery:
            self.battery_held = False
            coordinator.request_replan()
        if decision.action is GuardAction.NONE:
            return
        _LOGGER.info("Fuse watchdog: %s (peak %.1f A)", decision.action, decision.peak_a)
        self._fire("watchdog", action=decision.action.value, peak_a=decision.peak_a)
        if decision.action is GuardAction.BATTERY:
            await notifier.async_send(
                "fuse",
                "Battery grid charging stopped",
                f"Phase current reached {decision.peak_a:.0f} A. The battery is kept from "
                "charging from the grid until the current drops.",
                alert=True,
            )
        elif decision.action is GuardAction.THROTTLE and car and decision.amps:
            if self._amps_before is None and status is not None and status.amps is not None:
                self._amps_before = int(status.amps)
            if await self._async_car_amps(car, decision.amps):
                await notifier.async_send(
                    "fuse",
                    "Car charging reduced",
                    f"Phase current reached {decision.peak_a:.0f} A. "
                    f"Car lowered to {decision.amps} A.",
                    alert=True,
                )
            else:
                self.guard.force_stop()
                await self._async_watchdog_stop(charging, decision.peak_a, throttle_failed=True)
        elif decision.action is GuardAction.STOP:
            await self._async_watchdog_stop(charging, decision.peak_a)
        elif decision.action is GuardAction.RESUME:
            self._offer_at = None
            await self._async_watchdog_resume(now, car, None)
        elif decision.action is GuardAction.OFFER and decision.amps:
            await self._async_offer_resume(now, decision.amps)
        elif decision.action is GuardAction.RESTORE and car and decision.amps:
            amps = decision.amps
            if not self.guard.car_held:
                amps = min(amps, self._amps_before or amps)
                self._amps_before = None
            await self._async_car_amps(car, amps)
            if not self.guard.active:
                await notifier.async_clear("fuse", alert=True)
        elif decision.action is GuardAction.ALERT:
            await notifier.async_send(
                "fuse_house",
                "High load on the main fuse",
                f"Phase current is {decision.peak_a:.0f} A with no car charging. "
                "The planner cannot lower it; check what is running.",
                alert=True,
            )
        if decision.release_battery and not self.guard.active:
            await notifier.async_clear("fuse", alert=True)

    async def _async_car_amps(self, car: Car, amps: int) -> bool:
        """Set a car's current; return whether the call worked."""
        try:
            await car.async_set_amps(amps)
        except (HomeAssistantError, TimeoutError, ValueError) as err:
            _LOGGER.warning("Could not set %s to %s A: %s", car.name, amps, err)
            return False
        return True

    async def _async_watchdog_stop(
        self, charging: list[str], peak_a: float, throttle_failed: bool = False
    ) -> None:
        """Stop every charging car at its charger."""
        coordinator = self.coordinator
        failed: list[str] = []
        for charger_id in charging:
            charger = coordinator.chargers[charger_id]
            self._watchdog_hold.add(charger_id)
            try:
                await charger.async_set(False)
            except (HomeAssistantError, TimeoutError, ValueError):
                _LOGGER.exception("Could not stop charging at %s", charger.name)
                if not await self._async_stop_from_car(charger_id):
                    failed.append(charger.name)
        reason = (
            " Lowering the car's current failed, so charging was stopped."
            if (throttle_failed)
            else ""
        )
        if failed:
            await coordinator.notifier.async_send(
                "fuse",
                "Could not stop car charging",
                f"Phase current reached {peak_a:.0f} A, and stopping {', '.join(failed)} "
                "failed. Stop charging by hand now.",
                alert=True,
            )
            return
        await coordinator.notifier.async_send(
            "fuse",
            "Car charging stopped",
            f"Phase current reached {peak_a:.0f} A.{reason} Charging resumes when there is "
            "room again.",
            alert=True,
        )

    async def _async_offer_resume(self, now: datetime, amps: int) -> None:
        """Ask whether to restart the car at a lower current."""
        self._offer_at = now
        self._offer_declined = False
        await self.coordinator.notifier.async_send(
            "fuse_resume",
            "Restart car charging at a lower current?",
            f"There is room for {amps} A per phase, not the car's full current. Start at "
            f"{amps} A and raise it as room allows? Without an answer it starts at the lower "
            f"current in {int(OFFER_TIMEOUT.total_seconds() // 60)} minutes.",
            [("start", "Start lower"), ("wait", "Wait for full power")],
            alert=True,
        )

    async def _resume_answer(self, topic: str, choice: str) -> None:
        await self.coordinator.notifier.async_clear("fuse_resume", alert=True)
        if choice == "start":
            await self.async_accept_resume_offer(dt_util.utcnow())
        elif choice == "wait":
            self._offer_declined = True
            self._offer_at = None

    async def async_accept_resume_offer(self, now: datetime) -> None:
        """Restart the car at the current that fits now, if any does."""
        self._offer_at = None
        guard = self.guard
        if not guard.stopped:
            return
        values, _ = self._phase_readings(now)
        amps = guard.fit_amps(max(values))
        if amps < guard.config.min_amps:
            guard.offered = False  # no room after all: offer again later
            return
        amps = min(amps, guard.config.max_amps)
        guard.accept_offer(amps)
        charger_id = next(iter(self._watchdog_hold), None)
        car_id = self._assignments.get(charger_id) if charger_id else None
        car = self.coordinator.cars.get(car_id) if car_id else None
        self._fire("watchdog", action="resume_lower", amps=amps)
        await self._async_watchdog_resume(now, car, amps if car and car.can_throttle else None)

    async def _async_stop_from_car(self, charger_id: str) -> bool:
        """Last resort: stop the car at the charger from the car's own integration."""
        car_id = self._assignments.get(charger_id)
        car = self.coordinator.cars.get(car_id) if car_id else None
        if car is None:
            return False
        try:
            stopped = await car.async_set_charging(False)
        except (HomeAssistantError, TimeoutError, ValueError):
            _LOGGER.exception("Could not stop %s from the car", car.name)
            return False
        if stopped:
            self._car_stopped.add(car.car_id)
            self._fire("watchdog", action="car_stop", car=car_id)
        return stopped

    async def _async_watchdog_resume(
        self, now: datetime, car: Car | None, amps: int | None
    ) -> None:
        """Switch back on the chargers the watchdog stopped.

        With the car at a current that fits; the guard raises it step by step.
        Under automatic control the plan decides whether it should charge now;
        otherwise (shadow mode, manual override) the charger goes back on,
        because the watchdog was the one that switched it off.
        """
        coordinator = self.coordinator
        held = list(self._watchdog_hold)
        self._watchdog_hold.clear()
        if car is not None and amps is not None:
            if self._amps_before is None:
                status = car.status()
                if status.amps is not None:
                    self._amps_before = int(status.amps)
            await self._async_car_amps(car, amps)
        active = coordinator.state.control and not is_paused(
            coordinator.state.all_paused_until, now
        )
        for charger_id in held:
            wanted = self._charger_wants(charger_id, now) if active else None
            if wanted is False:
                continue
            charger = coordinator.chargers[charger_id]
            try:
                await charger.async_set(True)
            except (HomeAssistantError, TimeoutError, ValueError) as err:
                _LOGGER.warning("Could not restart charging at %s: %s", charger.name, err)
            car_id = self._assignments.get(charger_id)
            stopped_car = coordinator.cars.get(car_id) if car_id else None
            if stopped_car is not None and stopped_car.car_id in self._car_stopped:
                self._car_stopped.discard(stopped_car.car_id)
                try:
                    await stopped_car.async_set_charging(True)
                except (HomeAssistantError, TimeoutError, ValueError) as err:
                    _LOGGER.warning("Could not restart %s: %s", stopped_car.name, err)
        if not self.guard.active:
            await coordinator.notifier.async_clear("fuse", alert=True)
        coordinator.request_replan()
        await coordinator.async_request_refresh()

    async def _async_hold_battery(self) -> None:
        """Stop grid charging at once: switch the battery to self-use."""
        battery = self.coordinator.battery
        self.battery_held = True
        if battery is None:
            return
        if self._own_mode and BatteryIntent.SELF_USE in battery.options:
            # Its own controller would start charging again.
            self._own_mode = False
            await self._async_takeover(quiet=True)
        if await battery.async_apply(BatteryIntent.SELF_USE):
            self._battery_desired = BatteryIntent.SELF_USE
            self._battery_switch = dt_util.utcnow()
            self._fire("battery_mode", intent=BatteryIntent.SELF_USE.value, reason="watchdog")

    # ------------------------------------------------------------- battery

    async def _battery_changed(self, event: Event[EventStateChangedData]) -> None:
        """Notice a battery mode chosen by hand while the planner is in control.

        Going offline is not a choice, so the mode is compared with the last one
        the battery reported. A battery that returns to its automatic mode with
        nobody asking for it has reset itself, and gets the planned mode back.
        """
        new = event.data["new_state"]
        coordinator = self.coordinator
        if new is None or new.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return
        before, self._battery_option = self._battery_option, new.state
        if before is None or new.state == before:
            return
        if coordinator.contexts.is_ours(new.context):
            return
        if (
            coordinator.state.controller_was_on is None
            and not coordinator.battery_leads
            and not self._own_mode
        ):
            return  # not under our control: nothing to protect
        battery = coordinator.battery
        recent = (
            self._battery_switch is not None
            and dt_util.utcnow() - self._battery_switch <= OWN_ECHO_WINDOW
        )
        if (
            recent
            and battery is not None
            and self._battery_desired is not None
            and battery.options.get(self._battery_desired) == new.state
        ):
            return  # the battery reported our own command late
        if (
            battery is not None
            and new.context.user_id is None
            and new.context.parent_id is None
            and new.state == battery.options.get(BatteryIntent.AUTO)
        ):
            await self._async_battery_reset()
            return
        self._set_battery_override(None, True)
        self._fire("manual_override", battery=True, state=new.state)
        await coordinator.notifier.async_send(
            "battery_override",
            "Battery mode changed by hand",
            f"The battery was set to {new.state}. The planner leaves the battery alone "
            "until you hand it back.",
            [("keep", "Keep manual"), ("2", "2 h"), ("6", "6 h"), ("auto", "Back to automatic")],
        )
        coordinator.async_update_listeners()

    async def _async_battery_reset(self) -> None:
        """The battery went back to its automatic mode by itself."""
        coordinator = self.coordinator
        if coordinator.state.battery_manual_until is not None:
            return
        now = dt_util.utcnow()
        self._battery_resets = [t for t in self._battery_resets if now - t < RESET_WINDOW]
        if len(self._battery_resets) < MAX_RESETS:
            self._battery_resets.append(now)
            _LOGGER.info("The battery left the planned mode by itself; setting it again")
            self._fire("battery_reset")
            await coordinator.async_request_refresh()
            return
        _LOGGER.warning("The battery keeps going back to its automatic mode; leaving it there")
        await self.async_handback(quiet=True)
        self._set_battery_override(None, True)
        await coordinator.notifier.async_send(
            "battery_reset",
            "Battery does not keep the planned mode",
            f"The battery went back to its automatic mode {MAX_RESETS + 1} times within an "
            "hour. The planner leaves it there until you hand it back.",
            [("2", "Try again in 2 h"), ("auto", "Try again now")],
            alert=True,
        )
        coordinator.async_update_listeners()

    def _set_battery_override(self, until: datetime | None, active: bool) -> None:
        self._battery_resets.clear()
        state = self.coordinator.state
        state.battery_manual_until = (until.isoformat() if until else "") if active else None
        self._battery_desired = None
        if not active:
            self._battery_switch = None  # apply the plan at once, without the switch delay
        self.coordinator.store.async_schedule_save()

    def battery_override_active(self, now: datetime) -> bool:
        """Whether a manual battery override holds the battery."""
        value = self.coordinator.state.battery_manual_until
        if value is None:
            return False
        until = parse_dt(value)
        if until is not None and until <= now:
            self._set_battery_override(None, False)
            self.coordinator.request_replan()
            return False
        return True

    async def _battery_override_answer(self, topic: str, choice: str) -> None:
        await self.async_set_battery_override(choice)

    async def async_set_battery_override(self, choice: str) -> None:
        """Keep, time-limit or end a manual battery override."""
        now = dt_util.utcnow()
        if choice == "auto":
            self._set_battery_override(None, False)
        elif choice == "keep":
            self._set_battery_override(None, True)
        else:
            try:
                hours = float(choice)
            except ValueError:
                return
            self._set_battery_override(now + timedelta(hours=hours), True)
        self.coordinator.request_replan()
        await self.coordinator.async_request_refresh()

    async def _async_announce_override(self, now: datetime) -> None:
        """Tell the user when an override starts, and clear the message when it ends."""
        coordinator = self.coordinator
        decision = coordinator.overrides
        intent = decision.intent_at(now)
        declined = self._plan_override_declined is not None and now < self._plan_override_declined
        until = decision.until if intent is not None and not declined else None
        if until is None:
            if self._plan_override_until is not None:
                self._plan_override_until = None
                await coordinator.notifier.async_clear("battery_plan")
            return
        if self._plan_override_until is not None:
            self._plan_override_until = until
            return
        self._plan_override_until = until
        local = dt_util.as_local(until)
        what = OVERRIDE_WORDS.get(intent, intent.value) if intent else ""
        reasons = ", ".join(coordinator.override_reasons) or "what Home Assistant knows"
        _LOGGER.info(
            "Battery override: %s until %s, expected gain %.2f", what, local, decision.gain
        )
        self._fire("battery_override", intent=intent.value if intent else None, gain=decision.gain)
        await coordinator.notifier.async_send(
            "battery_plan",
            "Planner steps in for the battery",
            f"The battery will {what} (until about {local:%H:%M}) because of {reasons}. "
            f"Expected to save about {decision.gain:.1f} compared with the battery's own plan.",
            [("battery", "Let the battery decide")],
        )

    async def _plan_override_answer(self, topic: str, choice: str) -> None:
        if choice == "battery":
            await self.async_decline_override()

    async def async_decline_override(self) -> None:
        """Let the battery's own controller decide until the current override ends."""
        until = self.coordinator.overrides.until
        self._plan_override_declined = until
        self._plan_override_until = None
        await self.coordinator.notifier.async_clear("battery_plan")
        self._fire("battery_override_declined")
        await self.async_handback(quiet=True)
        self.coordinator.async_update_listeners()

    async def _takeover_answer(self, topic: str, choice: str) -> None:
        if choice == "revert":
            self.coordinator.state.battery_automation = False
            self.coordinator.store.async_schedule_save()
            await self.async_handback()
            self.coordinator.async_update_listeners()

    async def async_handback(self, quiet: bool = False) -> None:
        """Give the battery back to its own controller.

        Sets the battery to its automatic mode and switches its own controller
        back on if it was on before. ``quiet`` marks an automatic handback
        (shutdown, no prices), after which the planner takes over again
        without a notification.
        """
        coordinator = self.coordinator
        battery = coordinator.battery
        state = coordinator.state
        self._own_mode = False
        if battery is None:
            return
        if state.controller_was_on is None:
            if not quiet:
                state.quiet_takeover = False  # announce the next takeover
            return
        state.quiet_takeover = quiet
        if state.battery_manual_until is not None and not quiet:
            self._set_battery_override(None, False)
        await battery.async_apply(BatteryIntent.AUTO)
        if state.controller_was_on:
            await battery.async_set_controller(True)
        state.controller_was_on = None
        self._battery_desired = None
        self._battery_switch = None  # take over again without the switch delay
        coordinator.store.async_schedule_save()
        self._fire("battery_handback")

    async def _async_takeover(self, quiet: bool = False) -> None:
        coordinator = self.coordinator
        battery = coordinator.battery
        state = coordinator.state
        if battery is None or state.controller_was_on is not None:
            return
        was_on = bool(battery.controller_on())
        state.controller_was_on = was_on
        quiet = quiet or state.quiet_takeover
        state.quiet_takeover = False
        coordinator.store.async_schedule_save()
        if was_on:
            await battery.async_set_controller(False)
        if was_on and not quiet:
            await coordinator.notifier.async_send(
                "takeover",
                "Battery under planner control",
                "The battery's own controller was switched off. It is switched back on when "
                "battery automation is turned off.",
                [("revert", "Undo")],
            )
        self._fire("battery_takeover", controller_was_on=was_on)

    def battery_busy(self, now: datetime) -> bool:
        """Whether the battery is doing a job of its own, such as a full charge for upkeep.

        The report goes quiet when the job is interrupted (a car charging, for
        example), so the battery is left alone until the report has been gone
        for a while.
        """
        coordinator = self.coordinator
        battery = coordinator.battery
        state = coordinator.state
        if battery is None:
            return False
        seen = parse_dt(state.battery_busy_seen)
        if battery.busy():
            if seen is None or now - seen >= timedelta(minutes=5):
                state.battery_busy_seen = now.isoformat()
                coordinator.store.async_schedule_save()
            return True
        if seen is None:
            return False
        gap = BUSY_GAP_FULL if (battery.soc() or 0) >= BUSY_FULL_SOC else BUSY_GAP
        if now - seen <= gap:
            return True
        state.battery_busy_seen = None
        coordinator.store.async_schedule_save()
        return False

    def _battery_intent(self, now: datetime) -> tuple[BatteryIntent | None, bool]:
        """Planned intent, adjusted for the actual level. Second value: event-driven.

        ``AUTO`` when the battery is to run in its own mode: while it does a job
        of its own, in slots to hold when it has no hold mode, and, when the
        battery leads, everywhere except in overridden slots.
        """
        intent, event_driven = self._planned_intent(now)
        battery = self.coordinator.battery
        if intent is None or battery is None:
            return intent, event_driven
        if intent is BatteryIntent.IDLE and battery.own_mode_holds:
            intent = BatteryIntent.AUTO
        if (
            self.battery_held
            and intent is BatteryIntent.AUTO
            and not self.coordinator.battery_leads
            and BatteryIntent.SELF_USE in battery.options
        ):
            return BatteryIntent.SELF_USE, True
        return intent, event_driven

    def _planned_intent(self, now: datetime) -> tuple[BatteryIntent | None, bool]:
        """What the plan, the overrides or the battery's own job ask for now."""
        coordinator = self.coordinator
        battery = coordinator.battery
        plan = coordinator.plan
        slot = plan.slot_at(now) if plan else None
        if battery is None or slot is None or slot.battery_intent is None:
            return None, False
        if self.battery_busy(now) and BatteryIntent.AUTO in battery.options:
            return BatteryIntent.AUTO, True
        intent = slot.battery_intent
        if coordinator.battery_leads:
            declined = (
                self._plan_override_declined is not None and now < self._plan_override_declined
            )
            override = None if declined else coordinator.overrides.intent_at(now)
            if override is None:
                return BatteryIntent.AUTO, False
            intent = override
        if self.battery_held and intent is BatteryIntent.GRID_CHARGE:
            return BatteryIntent.SELF_USE, True
        soc = battery.soc()
        if soc is None:
            return intent, False
        if intent is BatteryIntent.GRID_CHARGE and soc >= battery.max_soc * 100:
            fallback = (
                BatteryIntent.IDLE
                if BatteryIntent.IDLE in coordinator.battery_intents
                else BatteryIntent.SELF_USE
            )
            return fallback, True
        if intent is BatteryIntent.EXPORT and soc <= battery.min_soc * 100:
            return BatteryIntent.SELF_USE, True
        return intent, False

    async def _async_battery(self, now: datetime, would_do: list[str]) -> None:
        coordinator = self.coordinator
        battery = coordinator.battery
        state = coordinator.state
        if battery is None:
            return
        active = (
            state.control
            and state.battery_automation
            and not is_paused(state.battery_paused_until, now)
            and not is_paused(state.all_paused_until, now)
        )
        intent, event_driven = self._battery_intent(now)
        if active and self.battery_override_active(now):
            would_do.append("battery: manual")
            return
        if not active:
            await self.async_handback()
            if intent is not None:
                would_do.append(f"battery: {intent.value}")
            return
        plan = coordinator.plan
        if plan is None or plan.slot_at(now) is None:
            await self.async_handback(quiet=True)  # no prices: the battery's own mode is best
            return
        if intent is None or not battery.available:
            return
        limit = timedelta(minutes=float(coordinator.option(CONF_MIN_SWITCH_MINUTES)))
        recent = self._battery_switch is not None and now - self._battery_switch < limit
        if intent is BatteryIntent.AUTO:
            if coordinator.battery_leads:
                await self._async_announce_override(now)
                await self.async_handback(quiet=True)
                self._battery_desired = None
            elif self._own_mode or event_driven or not recent:
                await self._async_own_mode(now)
            return
        if coordinator.battery_leads:
            await self._async_announce_override(now)
        if self._verify_at is not None and now >= self._verify_at:
            self._verify_at = None
            actual = battery.current_intent()
            self.battery_mismatch = actual is not self._battery_desired
            if self.battery_mismatch:
                _LOGGER.warning(
                    "Battery reports %s after asking for %s", actual, self._battery_desired
                )
                if not self._battery_retried and self._battery_desired is not None:
                    self._battery_retried = True
                    await battery.async_apply(self._battery_desired)
                    self._verify_at = now + timedelta(seconds=VERIFY_SECONDS)
                return
        if intent is self._battery_desired and battery.current_intent() is intent:
            return
        if recent and not event_driven and intent is not self._battery_desired:
            return
        self._own_mode = False
        await self._async_takeover(quiet=coordinator.battery_leads)
        if await battery.async_apply(intent):
            self._battery_switch = now
            self._verify_at = now + timedelta(seconds=VERIFY_SECONDS)
            self._battery_retried = False
            self._fire("battery_mode", intent=intent.value)
        self._battery_desired = intent

    async def _async_own_mode(self, now: datetime) -> None:
        """Let the battery run in its own mode while the planner stays in control."""
        battery = self.coordinator.battery
        if battery is None:
            return
        if self._own_mode and battery.current_intent() is BatteryIntent.AUTO:
            return
        if self.coordinator.state.controller_was_on is not None:
            await self.async_handback(quiet=True)
        else:
            await battery.async_apply(BatteryIntent.AUTO)
        self._own_mode = True
        self._battery_switch = now
        self._battery_desired = BatteryIntent.AUTO
        self._verify_at = None
        self.battery_mismatch = False
        self._fire("battery_mode", intent=BatteryIntent.AUTO.value)

    # ------------------------------------------------------------- chargers

    def _charger_wants(self, charger_id: str, now: datetime) -> bool | None:
        """Whether the charger should be on; ``None`` means leave it alone."""
        coordinator = self.coordinator
        state = coordinator.state
        car_id = self._assignments.get(charger_id)
        if car_id is None or charger_id in self._watchdog_hold:
            return None
        if self.override_active(charger_id, now):
            return None
        plan = coordinator.plan
        slot = plan.slot_at(now) if plan else None
        if car_id == UNKNOWN_CAR:
            action = self.unknown_action(charger_id)
            if action == UNKNOWN_OFF:
                return False
            if action == UNKNOWN_NOW or slot is None:
                return True  # without prices a car charges right away: car beats battery
            return bool(slot.car_kw.get(f"{UNKNOWN_CAR}:{charger_id}"))
        car_state = state.car(car_id)
        if not car_state.automation or is_paused(car_state.paused_until, now):
            return None
        if car_state.mode == MODE_MANUAL:
            return None
        if car_state.mode == MODE_OFF:
            return False
        if car_state.mode == MODE_NOW or slot is None:
            return True
        return bool(slot.car_kw.get(car_id))

    async def _async_chargers(self, now: datetime, would_do: list[str]) -> None:
        coordinator = self.coordinator
        state = coordinator.state
        active = state.control and not is_paused(state.all_paused_until, now)
        for charger_id, charger in coordinator.chargers.items():
            wanted = self._charger_wants(charger_id, now)
            if wanted is None:
                continue
            status = charger.status()
            if status.switch_on is None or status.switch_on == wanted:
                continue  # unavailable (reported by the health check) or already right
            if not active:
                would_do.append(f"{charger.name}: {'on' if wanted else 'off'}")
                continue
            if (
                charger.last_switch is not None
                and (now - charger.last_switch).total_seconds() < MIN_DWELL_SECONDS
            ):
                continue
            try:
                switched = await charger.async_set(wanted)
            except (HomeAssistantError, TimeoutError, ValueError) as err:
                _LOGGER.warning("Could not switch %s: %s", charger.name, err)
                continue
            if switched:
                self._fire("charger", charger=charger_id, on=wanted)
        if active:
            await self._async_planned_amps(now)
        await self._async_pre_start_refresh(now)
        await self._async_refresh_missing(now)

    async def _async_planned_amps(self, now: datetime) -> None:
        """Lower a car's current in slots where the fuse leaves less than full power.

        The plan fits each car under the fuse. When it planned less than the
        car's full power because of the house load, the car's current is set
        to match; afterwards the car's own setting is put back. Cars that
        cannot be throttled just charge, and the watchdog guards the fuse.
        """
        coordinator = self.coordinator
        if self.guard.car_held:
            return  # the watchdog owns the car current
        plan = coordinator.plan
        slot = plan.slot_at(now) if plan else None
        voltage = float(coordinator.config_value(CONF_VOLTAGE) or 230)
        for charger_id, charger in coordinator.chargers.items():
            car_id = self._assignments.get(charger_id)
            car = coordinator.cars.get(car_id) if car_id else None
            if car is None or car_id is None or not car.can_throttle:
                continue
            if not charger.status().charging:
                self._planned_amps.pop(car_id, None)
                continue
            schedule = plan.cars.get(car_id) if plan else None
            kw = schedule.limited_kw.get(slot.start) if schedule and slot else None
            if kw is not None:
                amps = math.floor(kw * 1000 / (charger.phases * voltage))
                target = max(charger.min_amps, min(charger.max_amps, amps))
                if self._planned_amps.get(car_id) == target:
                    continue
                if car_id not in self._planned_amps:
                    status = car.status()
                    self._plan_amps_before[car_id] = (
                        int(status.amps) if status.amps is not None else charger.max_amps
                    )
                if await self._async_car_amps(car, target):
                    self._planned_amps[car_id] = target
                    self._fire("car_amps", car=car_id, amps=target, reason="fuse_room")
            elif car_id in self._planned_amps:
                del self._planned_amps[car_id]
                restore = self._plan_amps_before.pop(car_id, charger.max_amps)
                await self._async_car_amps(car, restore)
                self._fire("car_amps", car=car_id, amps=restore, reason="restore")

    async def _async_refresh_missing(self, now: datetime) -> None:
        """Ask a car for data when its battery level is missing, such as after a restart.

        Each try that does not help doubles the wait, up to a day, so that a
        parked car out of reach is not woken again and again.
        """
        coordinator = self.coordinator
        for car_id, car in coordinator.cars.items():
            if car.manual or not car.update_button or not car.soc_sensor:
                continue
            level = self.hass.states.get(car.soc_sensor)
            button = self.hass.states.get(car.update_button)
            if level is None or level.state != STATE_UNKNOWN:
                self._missing.pop(car_id, None)
                continue
            if button is None or button.state == STATE_UNAVAILABLE:
                continue
            due, tries = self._missing.get(car_id, (now + MISSING_GRACE, 0))
            if now >= due:
                wait = timedelta(minutes=float(coordinator.option(CONF_CAR_POLL_MINUTES)))
                due, tries = now + min(wait * 2**tries, MISSING_MAX_WAIT), min(tries + 1, 10)
                try:
                    await self._async_force_update(car_id, now)
                except (HomeAssistantError, TimeoutError, ValueError) as err:
                    _LOGGER.warning("Could not refresh %s: %s", car.name, err)
            self._missing[car_id] = (due, tries)

    async def _async_pre_start_refresh(self, now: datetime) -> None:
        """Fetch fresh car data shortly before a planned charging start."""
        coordinator = self.coordinator
        if not coordinator.state.control:
            return
        for view in coordinator.data.cars.values():
            car = coordinator.cars.get(view.car_id)
            if car is None or car.manual or not view.at_charger or view.planned_start is None:
                continue
            if timedelta(0) < view.planned_start - now <= PRE_START_REFRESH:
                await self._async_force_update(view.car_id, now)

    # ------------------------------------------------------------- conflicts

    def conflicting_switches(self) -> list[str]:
        """Switches of other car-charging controllers that are on.

        Today this finds EV Smart Charging's "Smart charging activated" switch,
        which would turn the same charger on and off as this integration.
        """
        registry = er.async_get(self.hass)
        found = []
        for entry in registry.entities.values():
            if entry.platform != CONFLICT_PLATFORM or entry.domain != "switch":
                continue
            if entry.translation_key != CONFLICT_KEY and not str(entry.unique_id).endswith(
                CONFLICT_UNIQUE_SUFFIX
            ):
                continue
            if is_on(self.hass, entry.entity_id):
                found.append(entry.entity_id)
        return found

    async def _async_check_conflicts(self) -> None:
        """Warn once while another charging controller is active alongside ours."""
        coordinator = self.coordinator
        found = self.conflicting_switches() if coordinator.state.control else []
        if not found:
            if self._conflict_warned:
                self._conflict_warned = False
                await coordinator.notifier.async_clear("conflict", alert=True)
            return
        if self._conflict_warned:
            return
        self._conflict_warned = True
        await coordinator.notifier.async_send(
            "conflict",
            "EV Smart Charging is also active",
            "EV Smart Charging and the planner both control the charger. Its changes are "
            "treated as manual and pause the planner for that charger. Turn it off while "
            "the planner is in control?",
            [("turn_off", "Turn it off")],
            alert=True,
        )

    async def _conflict_answer(self, topic: str, choice: str) -> None:
        notifier = self.coordinator.notifier
        await notifier.async_clear("conflict", alert=True)
        if choice == "turn_off":
            switches = self.conflicting_switches()
            for entity_id in switches:
                await self._async_switch(entity_id, False)
            self._conflict_turned_off = switches
            self._fire("conflict_resolved", switches=switches)
            await notifier.async_send(
                "conflict",
                "EV Smart Charging turned off",
                "The planner now controls the charger alone.",
                [("undo", "Undo")],
            )
        elif choice == "undo":
            for entity_id in self._conflict_turned_off:
                await self._async_switch(entity_id, True)
            self._conflict_turned_off = []
            await notifier.async_send(
                "conflict",
                "EV Smart Charging turned on again",
                "Both now control the charger.",
                [("turn_off", "Turn it off")],
            )

    async def _async_switch(self, entity_id: str, on: bool) -> None:
        await self.hass.services.async_call(
            "switch",
            SERVICE_TURN_ON if on else SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: entity_id},
            blocking=True,
            context=self.coordinator.contexts.new(),
        )

    # ------------------------------------------------------------- execute

    async def async_execute(self, now: datetime) -> None:
        """Apply the current slot of the plan."""
        would_do: list[str] = []
        await self._async_check_conflicts()
        if (
            self._offer_at is not None
            and not self._offer_declined
            and now - self._offer_at >= OFFER_TIMEOUT
        ):
            await self.async_accept_resume_offer(now)
            await self.coordinator.notifier.async_clear("fuse_resume", alert=True)
        if self._phase_missing_since is not None or self._phase_sensors_quiet(now):
            await self.async_check_fuse(now)  # no state changes arrive: check on the tick
        await self._async_battery(now, would_do)
        await self._async_chargers(now, would_do)
        data = self.coordinator.data
        data.would_do = would_do
        data.battery_mismatch = self.battery_mismatch
        data.next_action = ", ".join(would_do) if would_do else self._describe_slot(now)

    def _describe_slot(self, now: datetime) -> str:
        plan = self.coordinator.plan
        slot = plan.slot_at(now) if plan else None
        if slot is None:
            return "none"
        parts = []
        if slot.battery_intent:
            parts.append(f"battery: {slot.battery_intent.value}")
        for car_id, power in slot.car_kw.items():
            if power > 0:
                name = (
                    self.coordinator.cars[car_id].name
                    if car_id in self.coordinator.cars
                    else "unknown car"
                )
                parts.append(f"{name}: charge")
        return ", ".join(parts) if parts else "idle"

    def charger_views(self) -> dict[str, dict[str, Any]]:
        """State of each charger for entities."""
        coordinator = self.coordinator
        now = dt_util.utcnow()
        views: dict[str, dict[str, Any]] = {}
        for charger_id, charger in coordinator.chargers.items():
            status = charger.status()
            car_id = self._assignments.get(charger_id)
            if not status.available:
                normalised = "unavailable"
            elif status.charging:
                normalised = "charging"
            elif status.connected:
                normalised = "connected"
            else:
                normalised = "disconnected"
            views[charger_id] = {
                "state": normalised,
                "car": coordinator.cars[car_id].name
                if car_id and car_id in coordinator.cars
                else car_id,
                "override": self.override_active(charger_id, now),
                "held": charger_id in self._watchdog_hold,
                "power_kw": status.power_kw,
            }
        return views

    def _fire(self, kind: str, **data: Any) -> None:
        self.hass.bus.async_fire(
            EVENT_ACTION,
            {"entry_id": self.coordinator.entry.entry_id, "type": kind, **data},
        )
