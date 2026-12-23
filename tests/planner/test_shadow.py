"""Tests for the shadow accounting next to the full planner."""

from __future__ import annotations

from datetime import UTC, datetime

from custom_components.home_energy_planner.planner.models import (
    BatteryIntent,
    BatterySpec,
    PriceSlot,
    SiteSpec,
)
from custom_components.home_energy_planner.planner.shadow import (
    KEEP_DAYS,
    ShadowTracker,
    battery_grid_kw,
)

START = datetime(2026, 12, 7, 6, tzinfo=UTC)
BATTERY = BatterySpec(
    capacity_kwh=10, min_soc=0.0, max_soc=1.0, max_charge_kw=4, max_discharge_kw=4
)
SITE = SiteSpec()


def _record(tracker: ShadowTracker, intent: BatteryIntent, grid: float | None, **kw: float) -> None:
    tracker.record(
        start=START,
        day="2026-12-07",
        price=PriceSlot(START, kw.get("buy", 4.0), kw.get("sell", 3.0)),
        intent=intent,
        battery=BATTERY,
        site=SITE,
        load_kw=1.0,
        pv_kw=0.0,
        car_kw=0.0,
        car_phase_kw=0.0,
        grid_kw=grid,
        battery_start_kwh=kw.get("begin", 5.0),
        battery_end_kwh=kw.get("end", 5.0),
    )


def test_battery_grid_power_from_level_change() -> None:
    assert battery_grid_kw(BATTERY, 5.0, 6.0) == 1.0 / BATTERY.charge_efficiency / 0.25
    assert battery_grid_kw(BATTERY, 6.0, 5.0) == -1.0 * BATTERY.discharge_efficiency / 0.25


def test_metered_and_simulated_slot() -> None:
    tracker = ShadowTracker()
    # Actually bought 1 kW for the house; the planner would have sold at 4 kW.
    _record(tracker, BatteryIntent.EXPORT, 1.0)
    state = tracker.state
    assert state.slots == 1
    assert state.estimated_slots == 0
    assert abs(state.actual_cost - 1.0 * 0.25 * 4.0) < 1e-9
    assert state.planner_cost < 0  # sold
    assert state.planner_kwh is not None
    assert state.planner_kwh < 5.0
    summary = tracker.summary(value_per_kwh=2.0)
    # Selling at 3 beats keeping energy worth 2: the planner is ahead.
    assert summary["planner_advantage"] > 0
    assert summary["days"]["2026-12-07"]["actual"] == 1.0


def test_estimated_grid_and_storage_round_trip() -> None:
    tracker = ShadowTracker()
    _record(tracker, BatteryIntent.SELF_USE, None, begin=5.0, end=4.75)
    assert tracker.state.estimated_slots == 1
    # The house took 1 kW, the battery gave 0.25 kWh: hardly anything bought.
    assert tracker.state.actual_cost < 0.1
    again = ShadowTracker(tracker.state.as_dict())
    assert again.state == tracker.state
    assert ShadowTracker({"unknown": 1}).state.slots == 0


def test_old_days_are_dropped() -> None:
    tracker = ShadowTracker()
    tracker.reset(START, 5.0)
    for day in range(KEEP_DAYS + 5):
        tracker.record(
            start=START,
            day=f"2026-{1 + day // 28:02d}-{1 + day % 28:02d}",
            price=PriceSlot(START, 1.0, 0.5),
            intent=None,
            battery=BATTERY,
            site=SITE,
            load_kw=0.5,
            pv_kw=0.0,
            car_kw=0.0,
            car_phase_kw=0.0,
            grid_kw=0.5,
            battery_start_kwh=5.0,
            battery_end_kwh=5.0,
        )
    assert len(tracker.state.days) == KEEP_DAYS
