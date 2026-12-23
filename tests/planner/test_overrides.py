"""Tests for overriding the battery's own controller only when it pays."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from custom_components.home_energy_planner.planner.models import (
    SLOT,
    BatteryIntent,
    BatterySpec,
    CarNeed,
    PlanInputs,
    PriceSlot,
    SiteSpec,
)
from custom_components.home_energy_planner.planner.optimizer import make_plan
from custom_components.home_energy_planner.planner.overrides import (
    decide_overrides,
    first_intent_from,
)

START = datetime(2026, 12, 7, 18, tzinfo=UTC)
BATTERY = BatterySpec(
    capacity_kwh=10,
    min_soc=0.0,
    max_soc=1.0,
    max_charge_kw=3.0,
    max_discharge_kw=3.0,
)


def _prices(buys: list[float], spread: float = 1.0) -> list[PriceSlot]:
    return [PriceSlot(START + SLOT * i, b, b - spread) for i, b in enumerate(buys)]


def _inputs(buys: list[float], load: float, **kwargs: object) -> PlanInputs:
    count = len(buys)
    defaults: dict[str, object] = {
        "now": START,
        "prices": _prices(buys),
        "load_kw": [load] * count,
        "load_kw_high": [load] * count,
        "pv_kw": [0.0] * count,
        "site": SiteSpec(),
        "battery": BATTERY,
        "battery_kwh": 0.0,
    }
    defaults.update(kwargs)
    return PlanInputs(**defaults)  # type: ignore[arg-type]


def test_no_override_without_extra_knowledge() -> None:
    inputs = _inputs([2.0] * 4 + [1.0] * 4 + [5.0] * 8, 0.5)
    plan = make_plan(inputs)
    decision = decide_overrides(inputs, plan, inputs.load_kw, inputs.load_kw_high, 1.0)
    assert abs(decision.gain) < 1e-6
    assert not decision.active
    assert decision.until is None


def test_car_taking_the_cheap_hours_moves_battery_charging_earlier() -> None:
    # The inverter may only import 5 kW in all: with the house and the car in
    # the cheap hours there is no room left to charge the battery then.
    car = CarNeed(
        car_id="car",
        energy_needed_kwh=2.7,
        deadline=START + SLOT * 8,
        max_kw=3.0,
        efficiency=0.9,
    )
    buys = [2.0] * 4 + [1.0] * 4 + [5.0] * 4
    inputs = _inputs(
        buys,
        2.0,
        prices=_prices(buys, spread=4.0),
        site=SiteSpec(import_limit_kw=5.0),
        cars=[car],
    )
    plan = make_plan(inputs)
    assert all(sum(s.car_kw.values()) > 0 for s in plan.slots[4:8])
    decision = decide_overrides(inputs, plan, inputs.load_kw, inputs.load_kw_high, 1.0)
    assert decision.gain > 1.0
    early = {t: i for t, i in decision.intents.items() if t < START + SLOT * 4}
    assert BatteryIntent.GRID_CHARGE in early.values()
    assert decision.until is not None
    assert decision.until <= START + SLOT * 8


PEAK_THEN_CHEAP = (
    [PriceSlot(START + SLOT * i, 5.0, 4.0) for i in range(8)]
    + [PriceSlot(START + SLOT * i, 5.0, 1.0) for i in range(8, 24)]
    + [PriceSlot(START + SLOT * i, 1.0, 0.0) for i in range(24, 40)]
)


def test_empty_house_sells_more_than_the_battery_would() -> None:
    # The battery keeps enough for the usual 2 kW until the cheap hours,
    # but nobody is home: most of it can be sold at the peak.
    inputs = _inputs([0.0] * 40, 0.2, prices=PEAK_THEN_CHEAP, battery_kwh=10.0)
    plan = make_plan(inputs)
    usual = [2.0] * 40
    decision = decide_overrides(inputs, plan, usual, usual, 1.0)
    assert decision.gain > 2.0
    assert decision.intent_at(START) is BatteryIntent.EXPORT


def test_an_override_in_force_holds_until_the_gain_halves() -> None:
    inputs = _inputs([0.0] * 40, 0.2, prices=PEAK_THEN_CHEAP, battery_kwh=10.0)
    plan = make_plan(inputs)
    usual = [2.0] * 40
    gain = decide_overrides(inputs, plan, usual, usual, 0.0).gain
    assert gain > 0
    assert not decide_overrides(inputs, plan, usual, usual, gain * 1.5).active
    assert decide_overrides(inputs, plan, usual, usual, gain * 1.5, holding=True).active


def test_planner_choice_for_another_level() -> None:
    inputs = _inputs([1.0] * 4 + [5.0] * 8, 0.5)
    plan = make_plan(inputs)
    assert first_intent_from(inputs, plan, 0.0) is BatteryIntent.GRID_CHARGE
    assert first_intent_from(inputs, plan, 10.0) is not BatteryIntent.GRID_CHARGE


def test_a_battery_that_catches_up_after_the_car_leaves_little_to_gain() -> None:
    # The car blocks the battery in the cheapest hour, but the next hour costs
    # only a little more: the battery charges then by itself.
    car = CarNeed(
        car_id="car",
        energy_needed_kwh=2.7,
        deadline=START + SLOT * 8,
        max_kw=3.0,
        efficiency=0.9,
    )

    def gain(after: float) -> float:
        buys = [1.2] * 4 + [1.0] * 4 + [after] * 4 + [5.0] * 4
        inputs = _inputs(
            buys,
            2.0,
            prices=_prices(buys, spread=4.0),
            site=SiteSpec(import_limit_kw=5.0),
            battery=replace(BATTERY, capacity_kwh=2.5),
            cars=[car],
        )
        plan = make_plan(inputs)
        assert all(sum(s.car_kw.values()) > 0 for s in plan.slots[4:8])
        return decide_overrides(inputs, plan, inputs.load_kw, inputs.load_kw_high, 0.0).gain

    assert 0 <= gain(1.25) < 0.3
    assert gain(4.0) > 3.0


def test_no_override_where_the_battery_would_do_the_same() -> None:
    # While the car charges there is no import left for the battery, so its own
    # wish to charge and the plan's choice both come to nothing.
    car = CarNeed(
        car_id="car",
        energy_needed_kwh=2.7,
        deadline=START + SLOT * 8,
        max_kw=3.0,
        efficiency=0.9,
    )
    buys = [2.0] * 4 + [1.0] * 4 + [5.0] * 4
    inputs = _inputs(
        buys,
        2.0,
        prices=_prices(buys, spread=4.0),
        site=SiteSpec(import_limit_kw=5.0),
        cars=[car],
    )
    plan = make_plan(inputs)
    decision = decide_overrides(inputs, plan, inputs.load_kw, inputs.load_kw_high, 0.0)
    idle = {s.start for s in plan.slots[4:8] if s.battery_kw == 0}
    assert idle
    assert decision.active
    assert not idle & set(decision.intents)
