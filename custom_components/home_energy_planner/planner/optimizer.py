"""Plan cars and battery over the price horizon.

Cars come first: they are placed in the cheapest slots before their deadline
(or in the earliest slots for "charge now"), within the fuse headroom left by
the cautious house load on each phase. The
battery is then planned with dynamic programming over its stored energy,
treating the car load as fixed.

House load is assumed to be spread evenly over the phases. A car charging on
fewer phases than the site has is counted as if all its power were on the
busiest phase, which is the cautious choice when its phase is not known.

The battery in self-use covers the house only, not the car. Running the battery
into the car is modelled as export at the same time as car charging: behind a
summation meter the two net out.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
import math

from .models import (
    SLOT_HOURS,
    BatteryIntent,
    BatterySpec,
    CarNeed,
    CarSchedule,
    Plan,
    PlanInputs,
    PlanSlot,
    PriceSlot,
    SiteSpec,
)
from .prices import percentile, terminal_price
from .series import floor_slot

DP_INTENTS = (
    BatteryIntent.SELF_USE,
    BatteryIntent.IDLE,
    BatteryIntent.GRID_CHARGE,
    BatteryIntent.EXPORT,
)


STRETCH_MARGIN = 1.0
"""Cars charge in one stretch unless the whole plan (cars and battery) with
scattered slots is cheaper by more than this (currency)."""


def _pad(values: Sequence[float], count: int) -> list[float]:
    """Cut or extend a series to ``count`` items, repeating the last value."""
    if not values:
        return [0.0] * count
    result = list(values[:count])
    while len(result) < count:
        result.append(result[-1])
    return result


def _slot_cost(grid_kw: float, price: PriceSlot) -> float:
    """Money spent (positive) or earned (negative) in one slot."""
    energy = grid_kw * SLOT_HOURS
    if energy >= 0:
        return energy * price.buy
    if price.sell is None:
        return 0.0
    return energy * price.sell


def _car_phases(car: CarNeed, site: SiteSpec) -> int:
    return max(1, min(car.phases, site.phases))


def phase_car_kw(cars: dict[str, float], phases: dict[str, int]) -> float:
    """Car power on the busiest phase."""
    return sum(power / phases.get(car_id, 1) for car_id, power in cars.items())


def solar_car_prices(
    prices: Sequence[PriceSlot],
    load: Sequence[float],
    pv: Sequence[float],
    car_kw: float,
) -> list[float]:
    """Price of car energy per slot when expected solar surplus covers part of it.

    The part covered by surplus costs what the surplus would have sold for;
    the rest costs the buy price.
    """
    result = []
    for index, price in enumerate(prices):
        surplus = max(0.0, pv[index] - load[index]) if index < len(pv) else 0.0
        share = min(1.0, surplus / car_kw) if car_kw > 0 else 0.0
        sell = price.sell if price.sell is not None else 0.0
        result.append(share * min(sell, price.buy) + (1 - share) * price.buy)
    return result


def schedule_cars(
    cars: Sequence[CarNeed],
    prices: Sequence[PriceSlot],
    load_high: Sequence[float],
    site: SiteSpec,
    rank: Sequence[float] | None = None,
) -> tuple[list[dict[str, float]], dict[str, CarSchedule]]:
    """Place car charging in the cheapest slots that respect the fuse.

    ``rank`` is the price used to choose slots (the buy price by default, or
    a price lowered by expected solar surplus). Returns the car power per slot
    and a schedule per car.
    """
    count = len(prices)
    ranking = list(rank) if rank is not None else [price.buy for price in prices]
    per_slot: list[dict[str, float]] = [{} for _ in range(count)]
    schedules: dict[str, CarSchedule] = {}
    phases = {car.car_id: _car_phases(car, site) for car in cars}
    limited: dict[str, dict[int, float]] = {car.car_id: {} for car in cars}

    def headroom(index: int, car: CarNeed) -> float:
        used = phase_car_kw(per_slot[index], phases)
        room = site.phase_limit_kw - load_high[index] / site.phases - used
        return max(0.0, room) * phases[car.car_id]

    def place(
        car: CarNeed, order: Sequence[int], energy: float
    ) -> tuple[list[tuple[int, float, float | None]], float]:
        """Where grid energy would go over the slots in ``order``, and what is left.

        Each entry is (slot, power, limited power or ``None``).
        """
        placed: list[tuple[int, float, float | None]] = []
        for index in order:
            if energy <= 1e-6:
                break
            if car.car_id in per_slot[index]:
                continue
            room = headroom(index, car)
            power = min(car.max_kw, room)
            if power <= 0 or power < car.min_kw:
                continue
            wanted = energy / SLOT_HOURS
            cap = room if room < car.max_kw and wanted >= room else None
            power = min(power, max(wanted, car.min_kw))
            placed.append((index, power, cap))
            energy -= power * SLOT_HOURS
        return placed, max(0.0, energy)

    def commit(car: CarNeed, placed: list[tuple[int, float, float | None]]) -> None:
        for index, power, cap in placed:
            per_slot[index][car.car_id] = power
            if cap is not None:
                limited[car.car_id][index] = cap

    def allocate(car: CarNeed, order: Sequence[int], energy: float) -> float:
        """Allocate grid energy over the slots in ``order``; return the rest."""
        placed, rest = place(car, order, energy)
        commit(car, placed)
        return rest

    def cost_of(placed: list[tuple[int, float, float | None]]) -> float:
        return sum(power * SLOT_HOURS * ranking[index] for index, power, _ in placed)

    def scattered(car: CarNeed, usable: list[int], before: list[int], need: float) -> float:
        """Need in the cheapest slots, then cheap extra energy; return the shortfall."""
        shortfall = 0.0
        if need > 0:
            after = [i for i in usable if i not in set(before)]
            remaining = allocate(car, sorted(before, key=lambda i: (ranking[i], i)), need)
            shortfall = remaining * car.efficiency
            if remaining > 0:
                allocate(car, sorted(after, key=lambda i: (ranking[i], i)), remaining)
        extra = max(0.0, car.extra_kwh) / max(car.efficiency, 0.01)
        if extra > 0 and car.value_price is not None:
            cheap = [i for i in before if ranking[i] <= car.value_price]
            allocate(car, sorted(cheap, key=lambda i: (ranking[i], i)), extra)
        return shortfall

    def one_stretch(car: CarNeed, usable: list[int], before: list[int], need: float) -> bool:
        """Charge what the scattered plan would, in the cheapest unbroken stretch.

        Falls back (returns ``False``) when no stretch before the deadline
        delivers it. Whether the stretch is worth it is decided for the whole
        plan, battery included, in ``make_plan``.
        """
        saved = [dict(slot) for slot in per_slot]
        saved_limited = dict(limited[car.car_id])
        shortfall = scattered(car, usable, before, need)
        mine = [(i, p.get(car.car_id, 0.0)) for i, p in enumerate(per_slot) if car.car_id in p]
        per_slot[:] = saved
        limited[car.car_id] = saved_limited
        energy = sum(power for _, power in mine) * SLOT_HOURS
        if shortfall > 1e-6 or energy <= 1e-6:
            return False
        allowed = set(before)
        best: tuple[float, list[tuple[int, float, float | None]]] | None = None
        for start in before:
            stretch = []
            index = start
            while index in allowed:
                stretch.append(index)
                index += 1
            placed, rest = place(car, stretch, energy)
            if rest > 1e-6:
                continue
            cost = cost_of(placed)
            if best is None or cost < best[0] - 1e-9:
                best = (cost, placed)
        if best is None:
            return False
        commit(car, best[1])
        return True

    for car in cars:
        schedule = CarSchedule(car.car_id)
        need = max(0.0, car.energy_needed_kwh) / max(car.efficiency, 0.01)
        usable = [
            i
            for i in range(count)
            if car.available_from is None or prices[i].start >= floor_slot(car.available_from)
        ]
        before = [i for i in usable if car.deadline is None or prices[i].start < car.deadline]
        if need > 0 and car.asap:
            schedule.shortfall_kwh = allocate(car, usable, need) * car.efficiency
        elif not (car.one_stretch and one_stretch(car, usable, before, need)):
            schedule.shortfall_kwh = scattered(car, usable, before, need)
        for index in range(count):
            power = per_slot[index].get(car.car_id)
            if power:
                schedule.energy_kwh += power * SLOT_HOURS
                schedule.cost += power * SLOT_HOURS * prices[index].buy
                schedule.slots.append(prices[index].start)
                if index in limited[car.car_id]:
                    schedule.limited_kw[prices[index].start] = limited[car.car_id][index]
        schedules[car.car_id] = schedule
    return per_slot, schedules


@dataclass(frozen=True, slots=True)
class SlotLoad:
    """Loads and grid limits of one slot, as the battery model needs them."""

    net: float
    """Expected grid power without the battery: house plus cars minus solar."""

    net_high: float
    """The same with the cautious house load."""

    house_net: float
    """House load minus solar, without cars."""

    charge_cap: float
    """Highest battery charge power the grid connection allows."""

    discharge_cap: float
    """Highest battery discharge power the grid connection allows."""


def slot_loads(
    site: SiteSpec,
    load: Sequence[float],
    load_high: Sequence[float],
    pv: Sequence[float],
    car_kw: Sequence[float],
    car_phase_kw: Sequence[float],
) -> list[SlotLoad]:
    """Work out the per-slot loads and the battery's grid limits."""
    result = []
    for index in range(len(load)):
        net = load[index] + car_kw[index] - pv[index]
        net_high = load_high[index] + car_kw[index] - pv[index]
        if site.battery_phase is None:
            charge_cap = site.max_import_kw - net_high
            discharge_cap = site.max_import_kw + net
        else:
            per_phase = car_phase_kw[index] - pv[index]
            charge_cap = site.phase_limit_kw - load_high[index] / site.phases - per_phase
            discharge_cap = site.phase_limit_kw + load[index] / site.phases + per_phase
        if site.import_limit_kw is not None:
            charge_cap = min(charge_cap, site.import_limit_kw - net)
        if site.export_limit_kw is not None:
            discharge_cap = min(discharge_cap, site.export_limit_kw + net_high)
        result.append(
            SlotLoad(
                net=net,
                net_high=net_high,
                house_net=load[index] - pv[index],
                charge_cap=max(0.0, charge_cap),
                discharge_cap=max(0.0, discharge_cap),
            )
        )
    return result


@dataclass(frozen=True, slots=True)
class _Step:
    battery_kw: float
    level: float
    grid_kw: float
    cost: float


class _BatteryModel:
    """Simulates one slot of battery operation."""

    def __init__(self, battery: BatterySpec, site: SiteSpec) -> None:
        self.battery = battery
        self.site = site

    def step(
        self,
        intent: BatteryIntent,
        level: float,
        slot: SlotLoad,
        price: PriceSlot,
    ) -> _Step:
        battery = self.battery
        dt = SLOT_HOURS
        room = max(0.0, battery.max_kwh - level) / (battery.charge_efficiency * dt)
        available = max(0.0, level - battery.min_kwh) * battery.discharge_efficiency / dt
        max_charge = min(battery.max_charge_kw, room)
        max_discharge = min(battery.max_discharge_kw, available)
        surplus_charge = min(max(-slot.net, 0.0), max_charge)
        used_net = slot.net
        if intent in (BatteryIntent.SELF_USE, BatteryIntent.AUTO):
            house = slot.house_net
            power = -min(house, max_discharge, slot.discharge_cap) if house > 0 else surplus_charge
        elif intent is BatteryIntent.IDLE:
            power = surplus_charge
        elif intent is BatteryIntent.GRID_CHARGE:
            power = max(min(max_charge, slot.charge_cap), surplus_charge)
        else:  # EXPORT
            used_net = slot.net_high
            power = -min(max_discharge, slot.discharge_cap)
        if power >= 0:
            new_level = level + power * battery.charge_efficiency * dt
        else:
            new_level = level + power / battery.discharge_efficiency * dt
        grid = used_net + power
        blocked = grid < 0 and not self.site.export_allowed
        grid_cost = 0.0 if blocked else _slot_cost(grid, price)
        wear = -power * dt * battery.wear_cost if power < 0 else 0.0
        return _Step(power, new_level, grid, grid_cost + wear)


RESERVE_CHEAP_SHARE = 0.25
"""Slots among the cheapest quarter of the horizon count as "the next cheap hours"."""


def house_reserve(
    prices: Sequence[PriceSlot], loads: Sequence[SlotLoad], battery: BatterySpec, share: float
) -> list[float]:
    """Stored energy that selling must leave in the battery, per slot.

    ``share`` of what the house is cautiously expected to need from the battery
    from the next slot until the next cheap slot, on top of the minimum level.
    """
    count = len(prices)
    if share <= 0 or not count:
        return [0.0] * count
    cheap = percentile([p.buy for p in prices], RESERVE_CHEAP_SHARE)
    reserve = [0.0] * count
    need = 0.0
    for index in range(count - 1, -1, -1):
        reserve[index] = battery.min_kwh + share * need
        if prices[index].buy <= cheap:
            need = 0.0
        else:
            house = max(0.0, loads[index].net_high - (loads[index].net - loads[index].house_net))
            need += house * SLOT_HOURS / max(battery.discharge_efficiency, 0.01)
    return reserve


def _interpolate(levels: Sequence[float], values: Sequence[float], level: float) -> float:
    """Linear interpolation of the value function between grid points."""
    if level <= levels[0]:
        return values[0]
    if level >= levels[-1]:
        return values[-1]
    index = bisect_left(levels, level)
    low_level, high_level = levels[index - 1], levels[index]
    weight = (level - low_level) / (high_level - low_level)
    return values[index - 1] * (1 - weight) + values[index] * weight


class BatteryPolicy:
    """The best battery intent for any slot and any stored energy.

    Built by dynamic programming over the price horizon. Following it from a
    level it did not expect is the same as planning again from that level.
    """

    def __init__(
        self,
        inputs: PlanInputs,
        battery: BatterySpec,
        car_kw: Sequence[float],
        steps: int = 40,
        car_phase_kw: Sequence[float] | None = None,
    ) -> None:
        """Work out the value of every stored level in every slot."""
        count = len(inputs.prices)
        self._prices = inputs.prices
        self._model = _BatteryModel(battery, inputs.site)
        self._intents = [
            intent
            for intent in DP_INTENTS
            if intent in battery.intents
            and (intent is not BatteryIntent.EXPORT or inputs.site.export_allowed)
        ] or [BatteryIntent.SELF_USE]
        low = min(battery.min_kwh, inputs.battery_kwh)
        high = max(battery.max_kwh, inputs.battery_kwh)
        if high - low < 1e-6:
            high = low + 1e-3
        self._levels = [low + (high - low) * k / steps for k in range(steps + 1)]
        final_price = (
            inputs.terminal_price
            if inputs.terminal_price is not None
            else terminal_price(inputs.prices, battery.discharge_efficiency)
        )
        self._loads = slot_loads(
            inputs.site,
            _pad(inputs.load_kw, count),
            _pad(inputs.load_kw_high, count),
            _pad(inputs.pv_kw, count),
            car_kw,
            car_phase_kw if car_phase_kw is not None else car_kw,
        )
        self._reserve = house_reserve(inputs.prices, self._loads, battery, inputs.house_reserve)
        self._tables: list[list[float]] = [[-level * final_price for level in self._levels]]
        for index in range(count - 1, -1, -1):
            following = self._tables[0]
            self._tables.insert(
                0,
                [
                    min(total for _, _, total in self._options(index, level, following))
                    for level in self._levels
                ],
            )

    def _options(
        self, index: int, level: float, following: Sequence[float]
    ) -> Iterator[tuple[BatteryIntent, _Step, float]]:
        """The allowed intents in a slot, what each does, and its cost to the end."""
        for intent in self._intents:
            step = self._model.step(intent, level, self._loads[index], self._prices[index])
            if intent is BatteryIntent.EXPORT and step.level < self._reserve[index] - 1e-6:
                continue
            yield intent, step, step.cost + _interpolate(self._levels, following, step.level)

    def choose(self, index: int, level: float) -> tuple[BatteryIntent, _Step]:
        """The best intent in a slot with ``level`` stored."""
        best_total = math.inf
        best: tuple[BatteryIntent, _Step] | None = None
        for intent, step, total in self._options(index, level, self._tables[index + 1]):
            if total < best_total - 1e-9:
                best_total = total
                best = (intent, step)
        assert best is not None
        return best


def plan_battery(
    inputs: PlanInputs,
    car_kw: Sequence[float],
    steps: int = 40,
    car_phase_kw: Sequence[float] | None = None,
) -> list[tuple[BatteryIntent, _Step]]:
    """Choose a battery intent for every slot by dynamic programming."""
    if inputs.battery is None:
        return []
    policy = BatteryPolicy(inputs, inputs.battery, car_kw, steps, car_phase_kw)
    result: list[tuple[BatteryIntent, _Step]] = []
    level = inputs.battery_kwh
    for index in range(len(inputs.prices)):
        result.append(policy.choose(index, level))
        level = result[-1][1].level
    return result


def baseline_cost(
    inputs: PlanInputs,
) -> float:
    """Cost with no battery, cars charging at full power from now."""
    count = len(inputs.prices)
    load = _pad(inputs.load_kw, count)
    pv = _pad(inputs.pv_kw, count)
    remaining = {
        car.car_id: max(0.0, car.energy_needed_kwh) / max(car.efficiency, 0.01)
        for car in inputs.cars
    }
    total = 0.0
    for index, price in enumerate(inputs.prices):
        car_load = 0.0
        for car in inputs.cars:
            energy = remaining[car.car_id]
            if energy > 0:
                power = min(car.max_kw, energy / SLOT_HOURS)
                remaining[car.car_id] = energy - power * SLOT_HOURS
                car_load += power
        grid = load[index] + car_load - pv[index]
        if grid < 0 and not inputs.site.export_allowed:
            continue
        total += _slot_cost(grid, price)
    return total


def make_plan(inputs: PlanInputs, steps: int = 40) -> Plan:
    """Run the whole planner.

    Cars that should charge in one stretch do, unless scattered slots make
    the whole plan cheaper by more than ``STRETCH_MARGIN``. With an inverter
    that can charge the battery alongside the car, the battery takes the cheap
    slots the car leaves, so the two cost about the same; with a small
    inverter the battery may need the car's gaps.
    """
    plan = _make_plan(inputs, steps)
    if not any(car.one_stretch for car in inputs.cars):
        return plan
    scattered = _make_plan(
        replace(inputs, cars=[replace(car, one_stretch=False) for car in inputs.cars]), steps
    )
    if _net(scattered) < _net(plan) - STRETCH_MARGIN:
        return scattered
    return plan


def _net(plan: Plan) -> float:
    return plan.cost - plan.stored_value_change


def _make_plan(inputs: PlanInputs, steps: int) -> Plan:
    """One planner run with the cars as given.

    Cars are scheduled over every price slot, estimated ones included, so a car
    that leaves after the published prices can wait for cheaper hours. The
    battery and the plan itself cover the published prices only.
    """
    full = len(inputs.prices)
    car_load = _pad(inputs.load_kw, full)
    car_load_high = _pad(inputs.load_kw_high, full)
    car_pv = _pad(inputs.pv_kw, full)
    rank = None
    if inputs.car_solar and inputs.cars:
        rank = solar_car_prices(
            inputs.prices, car_load, car_pv, max(car.max_kw for car in inputs.cars)
        )
    all_slots, schedules = schedule_cars(
        inputs.cars, inputs.prices, car_load_high, inputs.site, rank
    )
    count = inputs.known_count
    if count < full:
        inputs = replace(
            inputs,
            prices=inputs.prices[:count],
            load_kw=car_load[:count],
            load_kw_high=car_load_high[:count],
            pv_kw=car_pv[:count],
        )
    load = _pad(inputs.load_kw, count)
    pv = _pad(inputs.pv_kw, count)
    car_slots = all_slots[:count]
    car_kw = [sum(slot.values()) for slot in car_slots]
    phases = {car.car_id: _car_phases(car, inputs.site) for car in inputs.cars}
    car_phase = [phase_car_kw(slot, phases) for slot in car_slots]
    battery_steps = plan_battery(inputs, car_kw, steps, car_phase)
    slots: list[PlanSlot] = []
    total = 0.0
    for index, price in enumerate(inputs.prices):
        slot = PlanSlot(
            start=price.start,
            buy=price.buy,
            sell=price.sell,
            load_kw=load[index],
            pv_kw=pv[index],
            car_kw=dict(car_slots[index]),
        )
        if battery_steps:
            intent, step = battery_steps[index]
            slot.battery_intent = intent
            slot.battery_kw = step.battery_kw
            slot.battery_kwh_end = step.level
            slot.grid_kw = step.grid_kw
            slot.cost = step.cost
        else:
            slot.grid_kw = load[index] + car_kw[index] - pv[index]
            if slot.grid_kw < 0 and not inputs.site.export_allowed:
                slot.cost = 0.0
            else:
                slot.cost = _slot_cost(slot.grid_kw, price)
        total += slot.cost
        slots.append(slot)
    stored_change = 0.0
    if inputs.battery is not None and battery_steps:
        value = (
            inputs.terminal_price
            if inputs.terminal_price is not None
            else terminal_price(inputs.prices, inputs.battery.discharge_efficiency)
        )
        stored_change = (battery_steps[-1][1].level - inputs.battery_kwh) * value
    return Plan(
        created=inputs.now,
        slots=slots,
        cars=schedules,
        cost=total,
        baseline_cost=baseline_cost(inputs),
        stored_value_change=stored_change,
    )
