"""When to override the battery's own controller.

Many home batteries already plan around the day-ahead prices on their own:
charge in cheap hours, cover the house and sell at peaks. What they cannot
know is what Home Assistant knows: that a car will come home and take the
cheap night hours, that the house will be empty for days, and so on.

So the battery's own controller leads, and the planner only steps in where
that knowledge is worth money. To find out, the battery is planned twice over
the published prices:

* as the battery sees it: a usual house load and no cars;
* with everything Home Assistant knows: the expected load and the cars.

Both are then played against what is actually expected. The battery's own
controller decides again in every slot from the level it has reached, so when a
car keeps it from charging, it catches up afterwards, as the real one does; only
what it loses by that counts as a gain. If the second
saves at least ``min_gain`` over the first, the slots where the two differ are
overridden; everywhere else the battery decides for itself. The first plan
stands in for the battery's own controller, whose rules are not known; the
comparison with the full planner (``shadow``) shows how well that works.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime

from .models import SLOT, BatteryIntent, BatterySpec, Plan, PlanInputs
from .optimizer import (
    BatteryPolicy,
    _BatteryModel,
    _car_phases,
    _pad,
    phase_car_kw,
    plan_battery,
    slot_loads,
)
from .prices import terminal_price

HOLD_SHARE = 0.5
"""An override in force stays until its gain falls below this share of ``min_gain``."""

SAME_KW = 0.05
"""The battery is left alone where it would do the same within this power."""


@dataclass(frozen=True, slots=True)
class OverrideDecision:
    """Where the planner overrides the battery's own controller."""

    gain: float = 0.0
    """Money the full plan is expected to save over the battery's own view."""

    intents: dict[datetime, BatteryIntent] = field(default_factory=dict)
    """Overridden slots (start) and what the battery should do in them."""

    @property
    def active(self) -> bool:
        """Whether any slot is overridden."""
        return bool(self.intents)

    def intent_at(self, when: datetime) -> BatteryIntent | None:
        """The override for the slot containing ``when``, if any."""
        for start, intent in self.intents.items():
            if start <= when < start + SLOT:
                return intent
        return None

    @property
    def until(self) -> datetime | None:
        """End of the last overridden slot."""
        return max(self.intents) + SLOT if self.intents else None


def battery_view(
    inputs: PlanInputs,
    battery: BatterySpec,
    typical_load: Sequence[float],
    typical_load_high: Sequence[float],
    steps: int = 40,
) -> BatteryPolicy:
    """How a price-aware battery decides on its own: usual load, no cars."""
    count = len(inputs.prices)
    view = replace(
        inputs,
        load_kw=_pad(typical_load, count),
        load_kw_high=_pad(typical_load_high, count),
        cars=[],
    )
    zeros = [0.0] * count
    return BatteryPolicy(view, battery, zeros, steps, zeros)


def decide_overrides(
    inputs: PlanInputs,
    plan: Plan,
    typical_load: Sequence[float],
    typical_load_high: Sequence[float],
    min_gain: float,
    *,
    holding: bool = False,
    steps: int = 40,
) -> OverrideDecision:
    """Compare the full plan with the battery's own view and decide what to override.

    ``holding`` means an override is in force; it is then kept until the gain
    falls below ``HOLD_SHARE`` of ``min_gain``, so a gain close to the limit
    does not switch the battery back and forth.
    """
    battery = inputs.battery
    full = [slot.battery_intent for slot in plan.slots]
    if battery is None or not full or any(intent is None for intent in full):
        return OverrideDecision()
    count = len(plan.slots)
    known = replace(
        inputs,
        prices=inputs.prices[:count],
        load_kw=_pad(inputs.load_kw, count),
        load_kw_high=_pad(inputs.load_kw_high, count),
        pv_kw=_pad(inputs.pv_kw, count),
    )
    phases = {car.car_id: _car_phases(car, inputs.site) for car in inputs.cars}
    car_kw = [sum(slot.car_kw.values()) for slot in plan.slots]
    car_phase = [phase_car_kw(slot.car_kw, phases) for slot in plan.slots]
    own = battery_view(known, battery, typical_load, typical_load_high, steps)
    end_value = (
        inputs.terminal_price
        if inputs.terminal_price is not None
        else terminal_price(known.prices, battery.discharge_efficiency)
    )
    model = _BatteryModel(battery, inputs.site)
    loads = slot_loads(
        inputs.site, known.load_kw, known.load_kw_high, known.pv_kw, car_kw, car_phase
    )
    own_level = plan_level = inputs.battery_kwh
    gain = 0.0
    intents: dict[datetime, BatteryIntent] = {}
    for index, slot in enumerate(plan.slots):
        planned = slot.battery_intent
        assert planned is not None
        price = known.prices[index]
        # Left alone, the battery decides again in every slot from the level it
        # has reached: what a car kept it from charging, it charges later.
        alone = model.step(own.choose(index, own_level)[0], own_level, loads[index], price)
        # Along the plan, only slots where the battery would do something else
        # need an override.
        step = model.step(planned, plan_level, loads[index], price)
        usual = model.step(own.choose(index, plan_level)[0], plan_level, loads[index], price)
        if abs(step.battery_kw - usual.battery_kw) > SAME_KW:
            intents[slot.start] = planned
        gain += alone.cost - step.cost
        own_level, plan_level = alone.level, step.level
    gain += (plan_level - own_level) * end_value
    limit = min_gain * (HOLD_SHARE if holding else 1.0)
    if gain <= 0 or gain < limit:
        return OverrideDecision(gain=gain)
    return OverrideDecision(gain=gain, intents=intents)


def first_intent_from(
    inputs: PlanInputs, plan: Plan, level: float, steps: int = 40
) -> BatteryIntent | None:
    """What the full planner would do now with ``level`` stored, cars as planned.

    Used by the shadow accounting, whose simulated battery drifts away from
    the real one.
    """
    if inputs.battery is None or not plan.slots:
        return None
    count = len(plan.slots)
    known = replace(
        inputs,
        prices=inputs.prices[:count],
        load_kw=_pad(inputs.load_kw, count),
        load_kw_high=_pad(inputs.load_kw_high, count),
        pv_kw=_pad(inputs.pv_kw, count),
        battery_kwh=level,
    )
    phases = {car.car_id: _car_phases(car, inputs.site) for car in inputs.cars}
    car_kw = [sum(slot.car_kw.values()) for slot in plan.slots]
    car_phase = [phase_car_kw(slot.car_kw, phases) for slot in plan.slots]
    planned = plan_battery(known, car_kw, steps, car_phase)
    return planned[0][0] if planned else None
