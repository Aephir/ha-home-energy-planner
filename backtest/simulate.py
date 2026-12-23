"""Replay recorded history through the planner.

At every replanning step the planner only sees what it would have seen live:
prices published so far (day-ahead prices appear at a set local hour), a load
profile learned from the past, and the solar forecast (or, without one, the
actual production). The first slots of each plan are then executed against the
actual load and production.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from custom_components.home_energy_planner.planner.context import day_kind
from custom_components.home_energy_planner.planner.load_forecast import (
    LoadContext,
    LoadModel,
    Occupancy,
)
from custom_components.home_energy_planner.planner.models import (
    SLOT,
    SLOT_HOURS,
    BatteryIntent,
    BatterySpec,
    CarNeed,
    PlanInputs,
    PriceSlot,
    SiteSpec,
)
from custom_components.home_energy_planner.planner.optimizer import (
    SlotLoad,
    _BatteryModel,
    _slot_cost,
    make_plan,
    slot_loads,
)
from custom_components.home_energy_planner.planner.prices import (
    build_price_slots,
    car_value_price,
    sell_price,
    terminal_price,
)
from custom_components.home_energy_planner.planner.series import (
    floor_slot,
    parse_series,
    resample,
    slot_starts,
)


@dataclass(slots=True)
class Session:
    """One stay of a car at the charger."""

    arrive: datetime
    depart: datetime
    soc: float
    target: float


@dataclass(slots=True)
class CarSpec:
    """A car in the scenario."""

    car_id: str
    capacity_kwh: float
    max_kw: float
    efficiency: float
    limit: float
    sessions: list[Session]


@dataclass(slots=True)
class Scenario:
    """Everything one backtest needs."""

    tz: ZoneInfo
    site: SiteSpec
    battery: BatterySpec | None
    start_soc: float
    sell_fee: float
    publish_hour: int
    starts: list[datetime]
    buy: list[float | None]
    spot: list[float | None] | None
    load: list[float]
    pv: list[float]
    pv_forecast: list[float] | None
    cars: list[CarSpec]


@dataclass(slots=True)
class Result:
    """Cost of one strategy over the scenario."""

    name: str
    cost: float = 0.0
    import_kwh: float = 0.0
    export_kwh: float = 0.0
    shortfall_kwh: float = 0.0
    end_kwh: float = 0.0
    adjusted_cost: float = 0.0
    """Cost with the change in stored energy valued at a typical cheap price."""

    modes: dict[str, int] = field(default_factory=dict)


def _dt(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError(f"Time without time zone: {value}")
    return parsed


def _filled(values: list[float | None]) -> list[float]:
    out: list[float] = []
    last = 0.0
    for value in values:
        last = last if value is None else value
        out.append(last)
    return out


def load_scenario(data: dict[str, Any]) -> Scenario:
    """Build a scenario from the JSON format described in backtest/README.md."""
    tz = ZoneInfo(data.get("timezone", "UTC"))
    series = data["series"]
    buy_raw = parse_series(series["buy"])
    if not buy_raw:
        raise ValueError("No buy prices")
    first = floor_slot(buy_raw[0].start)
    last = buy_raw[-1].end
    count = int((last - first) / SLOT)
    starts = slot_starts(first, count)
    spot = resample(parse_series(series["spot"]), starts) if series.get("spot") else None
    pv_forecast = (
        _filled(resample(parse_series(series["pv_forecast"]), starts))
        if series.get("pv_forecast")
        else None
    )
    site_data = data.get("site", {})
    site = SiteSpec(
        phases=int(site_data.get("phases", 3)),
        fuse_a=float(site_data.get("fuse_a", 25)),
        voltage=float(site_data.get("voltage", 230)),
        export_allowed=bool(site_data.get("export_allowed", True)),
    )
    battery: BatterySpec | None = None
    start_soc = 0.0
    if bat := data.get("battery"):
        efficiency = float(bat.get("round_trip_efficiency", 0.9)) ** 0.5
        battery = BatterySpec(
            capacity_kwh=float(bat["capacity_kwh"]),
            min_soc=float(bat.get("min_soc", 0.15)),
            max_soc=float(bat.get("max_soc", 0.9)),
            max_charge_kw=float(bat.get("max_charge_kw", 3)),
            max_discharge_kw=float(bat.get("max_discharge_kw", 3)),
            charge_efficiency=efficiency,
            discharge_efficiency=efficiency,
            wear_cost=float(bat.get("wear_cost", 0)),
            intents=frozenset(
                BatteryIntent(i)
                for i in bat.get("intents", ["self_use", "grid_charge", "export", "idle"])
            ),
        )
        start_soc = float(bat.get("start_soc", 0.5))
    cars = [
        CarSpec(
            car_id=str(car["id"]),
            capacity_kwh=float(car["capacity_kwh"]),
            max_kw=float(car.get("max_kw", 11)),
            efficiency=float(car.get("efficiency", 0.9)),
            limit=float(car.get("limit", 90)),
            sessions=[
                Session(_dt(s["arrive"]), _dt(s["depart"]), float(s["soc"]), float(s["target"]))
                for s in car.get("sessions", [])
            ],
        )
        for car in data.get("cars", [])
    ]
    return Scenario(
        tz=tz,
        site=site,
        battery=battery,
        start_soc=start_soc,
        sell_fee=float(data.get("sell_fee", 0.0)),
        publish_hour=int(data.get("day_ahead_publish_hour", 13)),
        starts=starts,
        buy=resample(buy_raw, starts),
        spot=spot,
        load=_filled(resample(parse_series(series["load"]), starts)),
        pv=_filled(resample(parse_series(series.get("pv", [])), starts))
        if series.get("pv")
        else [0.0] * count,
        pv_forecast=pv_forecast,
        cars=cars,
    )


def _price(sc: Scenario, index: int) -> PriceSlot:
    buy = sc.buy[index] or 0.0
    spot = sc.spot[index] if sc.spot else buy
    return PriceSlot(sc.starts[index], buy, sell_price(spot, sc.sell_fee))


def _known_until(sc: Scenario, now: datetime) -> datetime:
    """End of the prices published at ``now`` (local day-ahead rule)."""
    local = now.astimezone(sc.tz)
    days = 2 if local.hour >= sc.publish_hour else 1
    end = (local + timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)
    return end.astimezone(now.tzinfo)


def _session(car: CarSpec, now: datetime) -> Session | None:
    for session in car.sessions:
        if session.arrive <= now < session.depart:
            return session
    return None


@dataclass(slots=True)
class _CarState:
    soc: float = 0.0
    session: Session | None = None


def _step_cars(
    sc: Scenario,
    now: datetime,
    states: dict[str, _CarState],
    result: Result,
) -> None:
    """Start and end sessions."""
    for car in sc.cars:
        state = states[car.car_id]
        session = _session(car, now)
        if session is not state.session:
            if state.session is not None:
                missing = max(0.0, state.session.target - state.soc) / 100 * car.capacity_kwh
                result.shortfall_kwh += missing
            state.session = session
            if session is not None:
                state.soc = session.soc


def _charge(car: CarSpec, state: _CarState, power: float) -> float:
    """Charge for one slot; returns grid power actually used."""
    room = max(0.0, car.limit - state.soc) / 100 * car.capacity_kwh
    power = min(power, car.max_kw, room / car.efficiency / SLOT_HOURS)
    state.soc += power * SLOT_HOURS * car.efficiency / car.capacity_kwh * 100
    return max(0.0, power)


def _settle(sc: Scenario, index: int, grid: float, result: Result) -> None:
    price = _price(sc, index)
    if grid < 0 and not sc.site.export_allowed:
        grid = 0.0
    result.cost += _slot_cost(grid, price)
    if grid >= 0:
        result.import_kwh += grid * SLOT_HOURS
    else:
        result.export_kwh -= grid * SLOT_HOURS


def _slot_load(sc: Scenario, index: int, car_kw: float) -> SlotLoad:
    """Loads of one slot as they actually happened."""
    load, pv = [sc.load[index]], [sc.pv[index]]
    return slot_loads(sc.site, load, load, pv, [car_kw], [car_kw])[0]


def run_baseline(sc: Scenario, *, battery_self_use: bool) -> Result:
    """Cars charge at once; battery unused or in self use."""
    name = "self_use" if battery_self_use else "no_battery"
    result = Result(name)
    states = {car.car_id: _CarState() for car in sc.cars}
    battery = sc.battery if battery_self_use else None
    model = _BatteryModel(battery, sc.site) if battery else None
    # Without a battery the stored energy stays where it started.
    level = sc.battery.capacity_kwh * sc.start_soc if sc.battery else 0.0
    for index, now in enumerate(sc.starts):
        if sc.buy[index] is None:
            continue
        _step_cars(sc, now, states, result)
        car_kw = 0.0
        for car in sc.cars:
            state = states[car.car_id]
            if state.session is not None and state.soc < state.session.target:
                car_kw += _charge(car, state, car.max_kw)
        net = sc.load[index] + car_kw - sc.pv[index]
        if model is not None:
            step = model.step(
                BatteryIntent.SELF_USE, level, _slot_load(sc, index, car_kw), _price(sc, index)
            )
            level = step.level
            net = step.grid_kw
        _settle(sc, index, net, result)
    _step_cars(sc, sc.starts[-1] + SLOT, states, result)
    result.end_kwh = level
    return result


def run_planner(
    sc: Scenario,
    *,
    replan_minutes: int = 60,
    warmup_days: int = 7,
    oracle_load: bool = False,
    steps: int = 40,
    house_reserve: float = 0.0,
) -> Result:
    """Follow the planner's plan, replanning every ``replan_minutes``."""
    result = Result("planner")
    states = {car.car_id: _CarState() for car in sc.cars}
    battery = sc.battery
    model = _BatteryModel(battery, sc.site) if battery else None
    level = battery.capacity_kwh * sc.start_soc if battery else 0.0
    load_model = LoadModel()
    history: list[float] = []
    plan = None
    every = max(1, replan_minutes // 15)
    begin = sc.starts[0]
    for index, now in enumerate(sc.starts):
        buy = sc.buy[index]
        if buy is None:
            continue
        local = now.astimezone(sc.tz)
        context = LoadContext(day_kind(local, ()), Occupancy.HOME)
        _step_cars(sc, now, states, result)
        if now - begin < timedelta(days=warmup_days) and not oracle_load:
            # Learn only, run as the self-use baseline would.
            plan = None
        elif plan is None or index % every == 0:
            plan = _make_plan(
                sc, index, level, states, load_model, history, oracle_load, steps, house_reserve
            )
        slot = plan.slot_at(now) if plan else None
        car_kw = 0.0
        for car in sc.cars:
            state = states[car.car_id]
            if state.session is None:
                continue
            if slot is None:
                wanted = car.max_kw if state.soc < state.session.target else 0.0
            else:
                wanted = slot.car_kw.get(car.car_id, 0.0)
            car_kw += _charge(car, state, wanted)
        net = sc.load[index] + car_kw - sc.pv[index]
        intent = BatteryIntent.SELF_USE
        if slot is not None and slot.battery_intent is not None:
            intent = slot.battery_intent
        if model is not None:
            result.modes[intent.value] = result.modes.get(intent.value, 0) + 1
            step = model.step(intent, level, _slot_load(sc, index, car_kw), _price(sc, index))
            level = step.level
            net = step.grid_kw
            if battery is not None and step.battery_kw < 0:
                result.cost += -step.battery_kw * SLOT_HOURS * battery.wear_cost
        _settle(sc, index, net, result)
        load_model.update(local, sc.load[index], context)
        history.append(buy)
    _step_cars(sc, sc.starts[-1] + SLOT, states, result)
    result.end_kwh = level
    return result


def _make_plan(
    sc: Scenario,
    index: int,
    level: float,
    states: dict[str, _CarState],
    load_model: LoadModel,
    history: list[float],
    oracle_load: bool,
    steps: int,
    house_reserve: float = 0.0,
) -> Any:
    now = sc.starts[index]
    end = _known_until(sc, now)
    stop = index
    while stop < len(sc.starts) and sc.starts[stop] < end and sc.buy[stop] is not None:
        stop += 1
    window = range(index, stop)
    starts = [sc.starts[i] for i in window]
    prices = build_price_slots(
        starts,
        [sc.buy[i] for i in window],
        [sc.spot[i] for i in window] if sc.spot else [sc.buy[i] for i in window],
        sc.sell_fee,
    )
    if oracle_load:
        load = [sc.load[i] for i in window]
        high = load
    else:
        contexts = [LoadContext(day_kind(s.astimezone(sc.tz), ()), Occupancy.HOME) for s in starts]
        load, high = load_model.forecast([s.astimezone(sc.tz) for s in starts], contexts)
    pv_source = sc.pv_forecast or sc.pv
    pv = [pv_source[i] for i in window]
    needs: list[CarNeed] = []
    for car in sc.cars:
        state = states[car.car_id]
        if state.session is None:
            continue
        need = max(0.0, state.session.target - state.soc) / 100 * car.capacity_kwh
        extra = max(0.0, car.limit - max(state.soc, state.session.target)) / 100 * car.capacity_kwh
        needs.append(
            CarNeed(
                car_id=car.car_id,
                energy_needed_kwh=need,
                deadline=state.session.depart,
                max_kw=car.max_kw,
                extra_kwh=extra,
                value_price=car_value_price(history[-14 * 96 :], state.soc / 100),
                efficiency=car.efficiency,
            )
        )
    inputs = PlanInputs(
        now=now,
        prices=prices,
        load_kw=load,
        load_kw_high=high,
        pv_kw=pv,
        site=sc.site,
        battery=sc.battery,
        battery_kwh=level,
        cars=needs,
        house_reserve=house_reserve,
    )
    return make_plan(inputs, steps=steps)


def finish(sc: Scenario, results: list[Result]) -> None:
    """Value the stored energy at the end the same way for every strategy."""
    battery = sc.battery
    if battery is None:
        for result in results:
            result.adjusted_cost = result.cost
        return
    slots = [_price(sc, i) for i, b in enumerate(sc.buy) if b is not None]
    value = terminal_price(slots, battery.discharge_efficiency)
    start = battery.capacity_kwh * sc.start_soc
    for result in results:
        result.adjusted_cost = result.cost - (result.end_kwh - start) * value
