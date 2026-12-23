"""Tests for the fuse watchdog."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from custom_components.home_energy_planner.planner.fuse import (
    FuseGuard,
    GuardAction,
    GuardConfig,
)

T0 = datetime(2026, 12, 7, 18, 0, tzinfo=UTC)


def test_two_readings_then_throttle() -> None:
    guard = FuseGuard(GuardConfig())
    assert guard.step(T0, [27, 10, 10], True, 16, True).action is GuardAction.NONE
    decision = guard.step(T0, [27, 10, 10], True, 16, True)
    assert decision.action is GuardAction.THROTTLE
    assert decision.amps == 13
    assert guard.active


def test_stop_when_throttle_not_possible() -> None:
    guard = FuseGuard(GuardConfig())
    guard.step(T0, [35, 0, 0], True, 16, True)
    decision = guard.step(T0, [35, 0, 0], True, 16, True)
    assert decision.action is GuardAction.STOP
    guard2 = FuseGuard(GuardConfig(throttle=False))
    guard2.step(T0, [26], True, None, True)
    assert guard2.step(T0, [26], True, None, True).action is GuardAction.STOP


def test_hard_limit_stops_at_once() -> None:
    guard = FuseGuard(GuardConfig())
    decision = guard.step(T0, [-36.0, 1, 1], True, 16, True)
    assert decision.action is GuardAction.STOP
    assert decision.peak_a == 36.0


def test_resume_after_quiet_period() -> None:
    guard = FuseGuard(GuardConfig(resume_after=timedelta(minutes=5)))
    guard.step(T0, [40], True, 16, True)
    assert (
        guard.step(T0 + timedelta(minutes=1), [23], False, None, False).action is GuardAction.NONE
    )
    # A car that cannot be throttled needs room for its full 16 A: 10 A is too much.
    assert (
        guard.step(T0 + timedelta(minutes=2), [10], False, None, False).action is GuardAction.NONE
    )
    assert (
        guard.step(T0 + timedelta(minutes=8), [10], False, None, False).action is GuardAction.NONE
    )
    assert guard.step(T0 + timedelta(minutes=9), [7], False, None, False).action is GuardAction.NONE
    assert (
        guard.step(T0 + timedelta(minutes=15), [7], False, None, False).action is GuardAction.RESUME
    )
    assert not guard.active


def test_resume_throttled_at_amps_that_fit() -> None:
    guard = FuseGuard(GuardConfig(resume_after=timedelta(minutes=5)))
    guard.step(T0, [40], True, 16, True)
    assert guard.stopped
    # 20 A of house load leaves no room for even 6 A: stay stopped.
    assert guard.step(T0 + timedelta(minutes=1), [20], False, None, True).action is GuardAction.NONE
    guard.step(T0 + timedelta(minutes=2), [12], False, None, True)
    decision = guard.step(T0 + timedelta(minutes=8), [12], False, None, True)
    assert decision.action is GuardAction.OFFER  # only a lower current fits: ask first
    assert decision.amps == 12  # 25 A limit - 1 A margin - 12 A
    assert guard.stopped
    # Asked once; no new offer while waiting for the answer.
    assert guard.step(T0 + timedelta(minutes=9), [12], False, None, True).action is (
        GuardAction.NONE
    )
    guard.accept_offer(12)
    assert not guard.stopped
    assert guard.throttled_amps == 12
    guard.step(T0 + timedelta(minutes=9), [16], True, 12, True)
    decision = guard.step(T0 + timedelta(minutes=15), [16], True, 12, True)
    assert decision.action is GuardAction.RESTORE
    assert decision.amps == 16


def test_force_stop() -> None:
    guard = FuseGuard(GuardConfig())
    guard.step(T0, [27], True, 16, True)
    guard.step(T0, [27], True, 16, True)
    guard.force_stop()
    assert guard.stopped
    assert guard.throttled_amps is None


def test_restore_steps_back_up() -> None:
    guard = FuseGuard(GuardConfig(resume_after=timedelta(0)))
    guard.step(T0, [27], True, 16, True)
    guard.step(T0, [27], True, 16, True)
    assert guard.throttled_amps == 13
    decision = guard.step(T0, [21.5], True, 13, True)
    assert decision.action is GuardAction.RESTORE
    assert decision.amps == 15
    decision = guard.step(T0, [10], True, 15, True)
    assert decision.action is GuardAction.RESTORE
    assert decision.amps == 16
    assert not guard.active


def test_restore_no_room() -> None:
    guard = FuseGuard(GuardConfig(resume_after=timedelta(0), resume_below_a=24.5))
    guard.step(T0, [27], True, 16, True)
    guard.step(T0, [27], True, 16, True)
    assert guard.step(T0, [24.2], True, 13, True).action is GuardAction.NONE


def test_alert_when_house_alone_overloads() -> None:
    guard = FuseGuard(GuardConfig())
    assert guard.step(T0, [30], False, None, False).action is GuardAction.NONE
    assert guard.step(T0, [30], False, None, False).action is GuardAction.ALERT
    assert guard.step(T0, [30], False, None, False).action is GuardAction.NONE
    guard.step(T0, [5], False, None, False)
    guard.step(T0, [30], False, None, False)
    assert guard.step(T0, [30], False, None, False).action is GuardAction.ALERT


def test_empty_and_reset() -> None:
    guard = FuseGuard(GuardConfig())
    assert guard.step(T0, [], True, 16, True).action is GuardAction.NONE
    guard.step(T0, [40], True, 16, True)
    guard.reset()
    assert not guard.active


def test_battery_is_stopped_before_the_car() -> None:
    guard = FuseGuard(GuardConfig(limit_a=25, consecutive=2))
    guard.step(T0, [27], True, 16, True, battery_charging=True)
    decision = guard.step(T0, [27], True, 16, True, battery_charging=True)
    assert decision.action is GuardAction.BATTERY
    assert decision.hold_battery
    assert guard.battery_held
    assert not guard.car_held
    # Still too high with the battery held: now the car is throttled.
    guard.step(T0, [27], True, 16, True, battery_charging=False)
    decision = guard.step(T0, [27], True, 16, True, battery_charging=False)
    assert decision.action is GuardAction.THROTTLE


def test_hard_overload_stops_battery_and_car_together() -> None:
    guard = FuseGuard(GuardConfig(limit_a=25))
    decision = guard.step(T0, [40], True, 16, True, battery_charging=True)
    assert decision.action is GuardAction.STOP
    assert decision.hold_battery


def test_battery_hold_is_released_after_low_period() -> None:
    guard = FuseGuard(GuardConfig(limit_a=25, consecutive=1, resume_below_a=22))
    assert guard.step(T0, [27], False, None, False, battery_charging=True).hold_battery
    assert guard.step(T0 + timedelta(minutes=1), [10], False, None, False).action is (
        GuardAction.NONE
    )
    decision = guard.step(T0 + timedelta(minutes=7), [10], False, None, False)
    assert decision.release_battery
    assert not guard.active


def test_reset_keeps_battery_hold() -> None:
    guard = FuseGuard(GuardConfig(limit_a=25, consecutive=1))
    guard.step(T0, [27], False, None, False, battery_charging=True)
    guard.reset()
    assert guard.battery_held
