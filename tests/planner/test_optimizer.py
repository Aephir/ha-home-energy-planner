"""Tests for the optimizer."""

from __future__ import annotations

from datetime import timedelta

import pytest

from custom_components.home_energy_planner.planner.models import (
    SLOT,
    BatteryIntent,
    BatterySpec,
    CarNeed,
    PlanInputs,
    PriceSlot,
    SiteSpec,
)
from custom_components.home_energy_planner.planner.optimizer import (
    baseline_cost,
    make_plan,
    schedule_cars,
)

from .conftest import START, make_prices

SITE = SiteSpec(phases=3, fuse_a=25, import_limit_kw=3.68)
BATTERY = BatterySpec(
    capacity_kwh=10,
    min_soc=0.1,
    max_soc=0.9,
    max_charge_kw=3.0,
    max_discharge_kw=3.0,
    intents=frozenset(
        {
            BatteryIntent.SELF_USE,
            BatteryIntent.GRID_CHARGE,
            BatteryIntent.EXPORT,
            BatteryIntent.IDLE,
        }
    ),
)


def _inputs(prices: list[PriceSlot], **kwargs: object) -> PlanInputs:
    count = len(prices)
    defaults: dict[str, object] = {
        "now": START,
        "prices": prices,
        "load_kw": [1.0] * count,
        "load_kw_high": [1.5] * count,
        "pv_kw": [0.0] * count,
        "site": SITE,
    }
    defaults.update(kwargs)
    return PlanInputs(**defaults)  # type: ignore[arg-type]


def test_car_takes_cheapest_slots_before_deadline() -> None:
    prices = make_prices([3, 1, 2, 0.5, 0.1, 0.1])
    car = CarNeed(
        "car", energy_needed_kwh=5.0, deadline=START + SLOT * 4, max_kw=11, efficiency=1.0
    )
    per_slot, schedules = schedule_cars([car], prices, [1.0] * 6, SITE)
    # 5 kWh at 11 kW: slot 3 (0.5) full = 2.75, slot 1 (1.0) rest 2.25.
    assert per_slot[3]["car"] == pytest.approx(11)
    assert per_slot[1]["car"] == pytest.approx(9)
    assert "car" not in per_slot[4]
    assert schedules["car"].energy_kwh == pytest.approx(5.0)
    assert schedules["car"].shortfall_kwh == 0
    assert schedules["car"].first_start == prices[1].start


def test_car_shortfall_spills_after_deadline() -> None:
    prices = make_prices([1, 1, 0.1, 0.1])
    car = CarNeed("car", energy_needed_kwh=5.0, deadline=START + SLOT, max_kw=11, efficiency=1.0)
    per_slot, schedules = schedule_cars([car], prices, [0.0] * 4, SITE)
    assert schedules["car"].shortfall_kwh == pytest.approx(2.25)
    assert per_slot[2]["car"] == pytest.approx(9)


def test_car_respects_fuse_headroom_and_min_power() -> None:
    prices = make_prices([1, 1])
    site = SiteSpec(phases=1, fuse_a=16, fuse_margin=1.0)  # 3.68 kW
    car = CarNeed(
        "car", energy_needed_kwh=2.0, deadline=None, max_kw=11, min_kw=1.5, efficiency=1.0
    )
    per_slot, _ = schedule_cars([car], prices, [2.5, 0.5], site)
    assert "car" not in per_slot[0]  # 1.18 kW headroom < min 1.5
    assert per_slot[1]["car"] == pytest.approx(3.18)


def test_car_extra_only_when_cheap() -> None:
    prices = make_prices([1, 0.2, 0.3])
    car = CarNeed("car", 0.0, None, max_kw=4, extra_kwh=1.0, value_price=0.25, efficiency=1.0)
    per_slot, schedules = schedule_cars([car], prices, [0.0] * 3, SITE)
    assert {i for i, s in enumerate(per_slot) if s} == {1}
    assert schedules["car"].energy_kwh == pytest.approx(1.0)


def test_two_cars_share_headroom() -> None:
    prices = make_prices([1])
    site = SiteSpec(phases=3, fuse_a=25, fuse_margin=1.0)  # 17.25 kW
    cars = [
        CarNeed("a", 10, None, max_kw=11, efficiency=1.0),
        CarNeed("b", 10, None, max_kw=11, efficiency=1.0),
    ]
    per_slot, _ = schedule_cars(cars, prices, [0.0], site)
    assert per_slot[0]["a"] == pytest.approx(11)
    assert per_slot[0]["b"] == pytest.approx(6.25)


def test_battery_charges_cheap_and_discharges_expensive() -> None:
    prices = make_prices([0.5] * 8 + [3.0] * 8, sell_offset=10)
    plan = make_plan(_inputs(prices, battery=BATTERY, battery_kwh=1.0, terminal_price=0.0))
    first = {slot.battery_intent for slot in plan.slots[:8]}
    assert BatteryIntent.GRID_CHARGE in first
    late = [slot for slot in plan.slots[8:] if slot.battery_kw < 0]
    assert late
    assert plan.cost < plan.baseline_cost
    assert plan.savings > 0


def test_battery_exports_when_sell_beats_value() -> None:
    prices = [PriceSlot(START + SLOT * i, 1.0, 5.0 if i == 2 else 0.0) for i in range(4)]
    plan = make_plan(_inputs(prices, battery=BATTERY, battery_kwh=8.0, terminal_price=0.5))
    assert plan.slots[2].battery_intent is BatteryIntent.EXPORT
    assert plan.slots[2].grid_kw < 0


def test_no_export_when_not_allowed() -> None:
    prices = [PriceSlot(START + SLOT * i, 1.0, 5.0) for i in range(4)]
    site = SiteSpec(export_allowed=False)
    plan = make_plan(_inputs(prices, battery=BATTERY, battery_kwh=8.0, site=site, pv_kw=[5.0] * 4))
    assert all(slot.battery_intent is not BatteryIntent.EXPORT for slot in plan.slots)
    assert all(slot.cost >= 0 for slot in plan.slots)


def test_export_limit() -> None:
    prices = [PriceSlot(START + SLOT * i, 1.0, 5.0) for i in range(2)]
    site = SiteSpec(export_limit_kw=1.0)
    plan = make_plan(
        _inputs(
            prices,
            battery=BATTERY,
            battery_kwh=8.0,
            site=site,
            load_kw=[0.0] * 2,
            load_kw_high=[0.0] * 2,
        )
    )
    exporting = [s for s in plan.slots if s.battery_intent is BatteryIntent.EXPORT]
    assert exporting
    assert all(s.grid_kw >= -1.0 - 1e-9 for s in exporting)


def test_battery_respects_floor_and_ceiling() -> None:
    prices = make_prices([0.1] * 20 + [5.0] * 20)
    plan = make_plan(_inputs(prices, battery=BATTERY, battery_kwh=5.0))
    levels = [slot.battery_kwh_end for slot in plan.slots]
    assert all(level is not None and 1.0 - 1e-6 <= level <= 9.0 + 1e-6 for level in levels)


def test_wear_cost_suppresses_small_spreads() -> None:
    prices = make_prices([1.0] * 4 + [1.05] * 4, sell_offset=10)
    worn = BatterySpec(capacity_kwh=10, wear_cost=0.5, intents=BATTERY.intents)
    plan = make_plan(_inputs(prices, battery=worn, battery_kwh=1.5, terminal_price=0.0))
    assert all(slot.battery_intent is not BatteryIntent.GRID_CHARGE for slot in plan.slots)


def test_solar_surplus_charges_in_self_use() -> None:
    prices = make_prices([1.0] * 4, sell_offset=1.0)  # sell 0
    only_self_use = BatterySpec(capacity_kwh=10, intents=frozenset({BatteryIntent.SELF_USE}))
    plan = make_plan(_inputs(prices, battery=only_self_use, battery_kwh=2.0, pv_kw=[3.0] * 4))
    assert all(slot.battery_kw > 0 for slot in plan.slots)


def test_plan_without_battery_and_slot_lookup() -> None:
    prices = make_prices([1.0, 2.0])
    plan = make_plan(_inputs(prices, pv_kw=[0.0, 3.0], site=SiteSpec(export_allowed=False)))
    assert plan.slots[0].battery_intent is None
    assert plan.slots[1].cost == 0.0
    assert plan.slot_at(START + timedelta(minutes=20)) is plan.slots[1]
    assert plan.slot_at(START + timedelta(hours=5)) is None
    assert plan.stored_value_change == 0.0


def test_baseline_charges_cars_at_once() -> None:
    prices = make_prices([2.0, 0.1])
    car = CarNeed("car", 2.75, None, max_kw=11, efficiency=1.0)
    inputs = _inputs(prices, cars=[car], load_kw=[0.0, 0.0])
    assert baseline_cost(inputs) == pytest.approx(2.75 * 2.0)
    plan = make_plan(inputs)
    assert plan.cost == pytest.approx(2.75 * 0.1)


def test_baseline_skips_export_when_not_allowed() -> None:
    prices = make_prices([1.0])
    inputs = _inputs(prices, pv_kw=[5.0], site=SiteSpec(export_allowed=False))
    assert baseline_cost(inputs) == 0.0


def test_battery_below_floor_is_handled() -> None:
    prices = make_prices([0.1, 3.0])
    plan = make_plan(_inputs(prices, battery=BATTERY, battery_kwh=0.0, terminal_price=2.0))
    assert plan.slots[0].battery_intent is BatteryIntent.GRID_CHARGE


def test_missing_load_series_padded() -> None:
    prices = make_prices([1.0, 1.0, 1.0])
    plan = make_plan(_inputs(prices, load_kw=[2.0], load_kw_high=[], pv_kw=[]))
    assert [s.load_kw for s in plan.slots] == [2.0, 2.0, 2.0]


def test_single_phase_car_uses_one_phase_of_headroom() -> None:
    site = SiteSpec(phases=3, fuse_a=16, fuse_margin=1.0)  # 3.68 kW per phase
    car = CarNeed("car", energy_needed_kwh=10, deadline=None, max_kw=7.4, efficiency=1.0, phases=1)
    per_slot, _ = schedule_cars([car], make_prices([1.0]), [3 * 0.68], site)
    assert per_slot[0]["car"] == pytest.approx(3.0)


def test_single_phase_battery_charges_within_its_phase() -> None:
    battery = BatterySpec(
        capacity_kwh=20,
        min_soc=0.1,
        max_soc=0.9,
        max_charge_kw=6,
        intents=(frozenset({BatteryIntent.SELF_USE, BatteryIntent.GRID_CHARGE})),
    )
    site = SiteSpec(phases=3, fuse_a=25, fuse_margin=1.0, battery_phase=1)  # 5.75 kW per phase
    prices = make_prices([0.1, 5.0, 5.0, 5.0])
    car = CarNeed("car", energy_needed_kwh=1.0, deadline=None, max_kw=11, efficiency=1.0)
    plan = make_plan(
        _inputs(
            prices,
            site=site,
            battery=battery,
            battery_kwh=2.0,
            cars=[car],
            load_kw=[1.5] * 4,
            load_kw_high=[3.0] * 4,
        )
    )
    first = plan.slots[0]
    assert first.car_kw["car"] == pytest.approx(4.0)  # 1 kWh in one slot
    assert first.battery_intent is BatteryIntent.GRID_CHARGE
    # 5.75 kW phase minus 1 kW cautious house share minus 4/3 kW of car.
    assert first.battery_kw == pytest.approx(5.75 - 1.0 - 4 / 3)


def test_self_use_does_not_cover_the_car() -> None:
    battery = BatterySpec(
        capacity_kwh=20,
        min_soc=0.1,
        max_soc=0.9,
        max_discharge_kw=6,
        intents=(frozenset({BatteryIntent.SELF_USE})),
    )
    prices = make_prices([2.0])
    car = CarNeed("car", energy_needed_kwh=2.75, deadline=None, max_kw=11, efficiency=1.0)
    plan = make_plan(_inputs(prices, battery=battery, battery_kwh=10.0, cars=[car]))
    slot = plan.slots[0]
    assert slot.battery_kw == pytest.approx(-1.0)  # the house load only
    assert slot.grid_kw == pytest.approx(11.0)


def test_asap_car_takes_earliest_slots() -> None:
    prices = make_prices([3, 3, 0.1, 0.1])
    car = CarNeed("car", 2.5, None, max_kw=11.0, efficiency=1.0, asap=True)
    per_slot, schedules = schedule_cars([car], prices, [0.5] * 4, SITE)
    assert per_slot[0]["car"] == pytest.approx(10.0)
    assert "car" not in per_slot[2]
    assert schedules["car"].shortfall_kwh == 0


def test_fuse_limited_slots_are_recorded() -> None:
    prices = make_prices([1, 2])
    car = CarNeed("car", 4.0, START + SLOT * 2, max_kw=11.0, efficiency=1.0)
    _, schedules = schedule_cars([car], prices, [12.0, 0.5], SITE)
    # 12 kW of house load leaves less than 11 kW for the car in the first slot.
    limited = schedules["car"].limited_kw
    assert prices[0].start in limited
    assert limited[prices[0].start] < 11.0


def test_estimated_slots_are_for_cars_only() -> None:
    known = make_prices([2.0, 2.0])
    estimated = [PriceSlot(START + SLOT * (2 + i), 0.5, None, estimated=True) for i in range(2)]
    car = CarNeed("car", 2.0, START + SLOT * 4, max_kw=11.0, efficiency=1.0)
    plan = make_plan(_inputs(known + estimated, battery=BATTERY, battery_kwh=5.0, cars=[car]))
    assert len(plan.slots) == 2  # the plan covers published prices only
    assert all(not slot.car_kw for slot in plan.slots)  # the car waits for cheaper hours
    assert plan.cars["car"].slots == [START + SLOT * 2]


def test_solar_surplus_attracts_the_car() -> None:
    prices = make_prices([1.0, 1.2], sell_offset=1.0)
    car = CarNeed("car", 2.0, START + SLOT * 2, max_kw=8.0, efficiency=1.0)
    off = make_plan(_inputs(prices, cars=[car]))
    assert off.slots[0].car_kw.get("car")
    on = make_plan(_inputs(prices, cars=[car], pv_kw=[0.0, 9.0], car_solar=True))
    assert on.slots[1].car_kw.get("car")
    assert not on.slots[0].car_kw.get("car")


def _spike_then_peak() -> list[PriceSlot]:
    """A selling spike, then expensive hours, then cheap ones."""
    rows = [(1.0, 0.0)] * 2 + [(1.0, 6.0)] + [(4.0, 0.0)] * 7 + [(0.2, 0.0)] * 2
    return [PriceSlot(START + SLOT * i, b, s) for i, (b, s) in enumerate(rows)]


def test_without_reserve_the_battery_sells_a_spike() -> None:
    plan = make_plan(_inputs(_spike_then_peak(), battery=BATTERY, battery_kwh=2.0))
    assert plan.slots[2].battery_intent is BatteryIntent.EXPORT


def test_house_reserve_keeps_energy_for_the_peak() -> None:
    plan = make_plan(
        _inputs(_spike_then_peak(), battery=BATTERY, battery_kwh=2.0, house_reserve=1.0)
    )
    assert all(slot.battery_intent is not BatteryIntent.EXPORT for slot in plan.slots)


def test_house_reserve_values() -> None:
    from custom_components.home_energy_planner.planner.optimizer import house_reserve, slot_loads

    prices = _spike_then_peak()
    loads = slot_loads(SITE, [1.0] * 12, [1.5] * 12, [0.0] * 12, [0.0] * 12, [0.0] * 12)
    reserve = house_reserve(prices, loads, BATTERY, 0.5)
    # Slot 2 must keep half of 7 expensive slots of 1.5 kW for the house.
    expected = BATTERY.min_kwh + 0.5 * 7 * 1.5 * 0.25 / BATTERY.discharge_efficiency
    assert reserve[2] == pytest.approx(expected)
    assert reserve[11] == pytest.approx(BATTERY.min_kwh)
    assert house_reserve(prices, loads, BATTERY, 0.0) == [0.0] * 12


def test_expected_car_waits_for_its_arrival() -> None:
    prices = make_prices([0.1, 0.1, 2.0, 2.0, 2.0, 2.0])
    car = CarNeed(
        car_id="car",
        energy_needed_kwh=2.0,
        deadline=START + SLOT * 6,
        max_kw=11.0,
        efficiency=1.0,
        available_from=START + SLOT * 2,
        expected=True,
    )
    _, schedules = schedule_cars([car], prices, [0.0] * 6, SITE)
    assert schedules["car"].slots
    assert min(schedules["car"].slots) >= START + SLOT * 2


def test_cheap_extra_energy_stays_before_departure() -> None:
    prices = make_prices([2.0, 2.0, 0.1, 0.1])
    car = CarNeed(
        car_id="car",
        energy_needed_kwh=0.0,
        deadline=START + SLOT * 2,
        max_kw=11.0,
        extra_kwh=5.0,
        value_price=0.5,
        efficiency=1.0,
    )
    _, schedules = schedule_cars([car], prices, [0.0] * 4, SITE)
    assert schedules["car"].slots == []  # cheap slots come after the car has left


def _car_slots(per_slot: list[dict[str, float]]) -> list[int]:
    return [i for i, slot in enumerate(per_slot) if "car" in slot]


def test_one_stretch_closes_small_gaps() -> None:
    # The cheapest four slots are 1, 2, 4, 5; slot 3 is a little dearer.
    prices = make_prices([3.0, 1.0, 1.0, 1.05, 1.0, 1.0, 3.0])
    scattered = CarNeed("car", 11.0, None, max_kw=11, efficiency=1.0)
    per_slot, _ = schedule_cars([scattered], prices, [0.0] * 7, SITE)
    assert _car_slots(per_slot) == [1, 2, 4, 5]
    stretch = CarNeed("car", 11.0, None, max_kw=11, efficiency=1.0, one_stretch=True)
    per_slot, schedules = schedule_cars([stretch], prices, [0.0] * 7, SITE)
    assert _car_slots(per_slot) == [1, 2, 3, 4]
    assert schedules["car"].energy_kwh == pytest.approx(11.0)
    assert schedules["car"].shortfall_kwh == 0


def test_one_stretch_includes_cheap_extra_energy() -> None:
    prices = make_prices([3.0, 1.0, 0.5, 1.1, 0.5, 1.0, 3.0])
    car = CarNeed(
        "car",
        2.75,
        None,
        max_kw=11,
        extra_kwh=5.5,
        value_price=1.0,
        efficiency=1.0,
        one_stretch=True,
    )
    per_slot, schedules = schedule_cars([car], prices, [0.0] * 7, SITE)
    # Need plus cheap extra is three slots; slots 2-4 are the cheapest stretch.
    assert _car_slots(per_slot) == [2, 3, 4]
    assert schedules["car"].energy_kwh == pytest.approx(8.25)


def test_one_stretch_spans_an_expensive_gap_when_asked() -> None:
    prices = make_prices([1.0, 1.0, 9.0, 9.0, 1.0, 1.0])
    car = CarNeed("car", 11.0, None, max_kw=11, efficiency=1.0, one_stretch=True)
    per_slot, _ = schedule_cars([car], prices, [0.0] * 6, SITE)
    assert _car_slots(per_slot) == [0, 1, 2, 3]


def test_one_stretch_respects_the_deadline() -> None:
    prices = make_prices([2.0, 2.0, 2.1, 0.1, 0.1, 0.1])
    car = CarNeed("car", 5.5, START + SLOT * 3, max_kw=11, efficiency=1.0, one_stretch=True)
    per_slot, schedules = schedule_cars([car], prices, [0.0] * 6, SITE)
    assert _car_slots(per_slot) == [0, 1]
    assert schedules["car"].shortfall_kwh == 0


def test_plan_keeps_one_stretch_when_it_costs_about_the_same() -> None:
    prices = make_prices([3.0, 1.0, 1.0, 1.05, 1.0, 1.0, 3.0])
    car = CarNeed("car", 11.0, None, max_kw=11, efficiency=1.0, one_stretch=True)
    plan = make_plan(_inputs(prices, cars=[car], battery=BATTERY, battery_kwh=5.0))
    assert [i for i, slot in enumerate(plan.slots) if slot.car_kw] == [1, 2, 3, 4]


def test_plan_uses_scattered_slots_when_one_stretch_costs_clearly_more() -> None:
    prices = make_prices([1.0, 1.0, 9.0, 9.0, 1.0, 1.0])
    car = CarNeed("car", 11.0, None, max_kw=11, efficiency=1.0, one_stretch=True)
    plan = make_plan(_inputs(prices, cars=[car]))
    assert [i for i, slot in enumerate(plan.slots) if slot.car_kw] == [0, 1, 4, 5]
