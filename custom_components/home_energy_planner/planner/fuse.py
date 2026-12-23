"""Main fuse watchdog logic.

The watchdog watches the highest phase current. When it stays above the
limit for a number of readings, it first stops the battery's grid charging (if
the battery is grid charging). If that is not enough, it lowers the car's
charging current (if the car supports it) and otherwise stops the car. A single
reading far above the limit stops both at once. Once the current has stayed low
for a while, charging is resumed or the current is raised again.

Charging resumes on its own only when the car fits under the limit at full
current. When a car that can be throttled fits only at a lower current, the
watchdog offers that instead (the caller asks the user, then calls
:meth:`FuseGuard.accept_offer`); the current is then raised step by step. This
keeps the watchdog from stopping and starting the car over and over.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
import math


class GuardAction(StrEnum):
    """What the watchdog wants done."""

    NONE = "none"
    THROTTLE = "throttle"
    BATTERY = "battery"
    STOP = "stop"
    RESUME = "resume"
    RESTORE = "restore"
    OFFER = "offer"
    """There is room for the car at a lower current only: ask before resuming."""
    ALERT = "alert"


@dataclass(frozen=True, slots=True)
class GuardConfig:
    """Watchdog thresholds."""

    limit_a: float = 25.0
    consecutive: int = 2
    hard_factor: float = 1.4
    resume_below_a: float = 22.0
    resume_after: timedelta = timedelta(minutes=5)
    throttle: bool = True
    min_amps: int = 6
    max_amps: int = 16
    margin_a: float = 1.0


@dataclass(frozen=True, slots=True)
class GuardDecision:
    """The result of one reading."""

    action: GuardAction
    amps: int | None = None
    peak_a: float = 0.0
    hold_battery: bool = False
    """Stop the battery's grid charging."""

    release_battery: bool = False
    """The battery may grid charge again."""


class FuseGuard:
    """Stateful watchdog. Feed it every phase-current reading."""

    def __init__(self, config: GuardConfig) -> None:
        self.config = config
        self.over_count = 0
        self.stopped = False
        self.throttled_amps: int | None = None
        self.battery_held = False
        self._low_since: datetime | None = None
        self._alerted = False
        self.offered = False
        """A lower-current restart has been offered and not yet answered."""

    @property
    def car_held(self) -> bool:
        """Whether the watchdog currently holds the car back."""
        return self.stopped or self.throttled_amps is not None

    @property
    def active(self) -> bool:
        """Whether the watchdog holds the car or the battery back."""
        return self.car_held or self.battery_held

    def accept_offer(self, amps: int) -> None:
        """Resume the car at a lower current, raised step by step afterwards."""
        self.stopped = False
        self.offered = False
        self._low_since = None
        self.throttled_amps = amps if amps < self.config.max_amps else None

    def fit_amps(self, peak: float) -> int:
        """Highest car current that fits next to a reading taken with the car off."""
        config = self.config
        return math.floor(config.limit_a - config.margin_a - peak)

    def force_stop(self) -> None:
        """Record that the car was stopped because throttling it failed."""
        self.stopped = True
        self.throttled_amps = None

    def reset(self) -> None:
        """Forget the hold on the car (for example when it is unplugged)."""
        self.over_count = 0
        self.stopped = False
        self.offered = False
        self.throttled_amps = None
        if not self.battery_held:
            self._low_since = None

    def step(
        self,
        now: datetime,
        currents: list[float],
        car_charging: bool,
        car_amps: float | None,
        can_throttle: bool,
        battery_charging: bool = False,
    ) -> GuardDecision:
        """Process one reading of all phase currents.

        ``battery_charging`` means the battery is grid charging under the
        planner's control, so the watchdog may stop it.
        """
        config = self.config
        if not currents:
            return GuardDecision(GuardAction.NONE)
        peak = max(abs(value) for value in currents)
        if peak > config.limit_a:
            return self._over(peak, car_charging, car_amps, can_throttle, battery_charging)
        self.over_count = 0
        self._alerted = False
        if not self.active:
            return GuardDecision(GuardAction.NONE, peak_a=peak)
        throttle = config.throttle and can_throttle
        resume_below = config.resume_below_a
        if self.stopped:
            car_a = config.min_amps if throttle else config.max_amps
            resume_below = min(resume_below, config.limit_a - config.margin_a - car_a)
        if peak >= resume_below:
            self._low_since = None
            return GuardDecision(GuardAction.NONE, peak_a=peak)
        if self._low_since is None:
            self._low_since = now
        if now - self._low_since < config.resume_after:
            return GuardDecision(GuardAction.NONE, peak_a=peak)
        self._low_since = None
        release = self.battery_held
        self.battery_held = False
        if self.stopped:
            fit = self.fit_amps(peak)
            if not throttle or fit >= config.max_amps:
                self.stopped = False
                self.offered = False
                return GuardDecision(GuardAction.RESUME, peak_a=peak, release_battery=release)
            if self.offered:
                return GuardDecision(GuardAction.NONE, peak_a=peak, release_battery=release)
            self.offered = True
            amps = max(config.min_amps, fit)
            return GuardDecision(GuardAction.OFFER, amps, peak, release_battery=release)
        if self.throttled_amps is not None:
            room = config.limit_a - config.margin_a - peak
            target = min(config.max_amps, math.floor(self.throttled_amps + room))
            if target >= config.max_amps:
                self.throttled_amps = None
                return GuardDecision(
                    GuardAction.RESTORE, config.max_amps, peak, release_battery=release
                )
            if target > self.throttled_amps:
                self.throttled_amps = target
                return GuardDecision(GuardAction.RESTORE, target, peak, release_battery=release)
        return GuardDecision(GuardAction.NONE, peak_a=peak, release_battery=release)

    def _over(
        self,
        peak: float,
        car_charging: bool,
        car_amps: float | None,
        can_throttle: bool,
        battery_charging: bool,
    ) -> GuardDecision:
        """Handle a reading above the limit."""
        config = self.config
        hard = peak > config.limit_a * config.hard_factor
        self._low_since = None
        self.over_count += 1
        if not hard and self.over_count < config.consecutive:
            return GuardDecision(GuardAction.NONE, peak_a=peak)
        hold_battery = battery_charging and not self.battery_held
        if hold_battery:
            self.battery_held = True
            self.over_count = 0
            if not (hard and car_charging):
                return GuardDecision(GuardAction.BATTERY, peak_a=peak, hold_battery=True)
        if not car_charging:
            if not self._alerted:
                self._alerted = True
                return GuardDecision(GuardAction.ALERT, peak_a=peak)
            return GuardDecision(GuardAction.NONE, peak_a=peak)
        self.over_count = 0
        if not hard:
            current = car_amps if car_amps is not None else float(config.max_amps)
            if config.throttle and can_throttle:
                target = math.floor(current - (peak - config.limit_a) - config.margin_a)
                if target >= config.min_amps:
                    self.throttled_amps = target
                    return GuardDecision(GuardAction.THROTTLE, target, peak)
        self.stopped = True
        self.throttled_amps = None
        return GuardDecision(GuardAction.STOP, peak_a=peak, hold_battery=hold_battery)
