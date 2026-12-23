"""Shadow accounting: what the full planner would have cost, next to what happened.

Every finished 15 minute slot is booked twice:

* actual: the energy that went through the grid meter (or, without a grid
  sensor, an estimate from the house load, cars, solar and the change in the
  battery level), priced at that slot's buy or sell price;
* planner: a simulated battery that follows the full planner's choice for the
  slot, with the load, cars and solar that actually happened.

The two batteries drift apart, so the stored energy is valued too: a strategy
that ends with more in the battery has not spent that money for nothing.
Battery wear is left out on both sides; this counts money paid and received.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from .models import SLOT_HOURS, BatteryIntent, BatterySpec, PriceSlot, SiteSpec
from .optimizer import _BatteryModel, _slot_cost, slot_loads

KEEP_DAYS = 60


@dataclass(slots=True)
class ShadowState:
    """Running totals; stored between restarts."""

    since: str | None = None
    actual_start_kwh: float = 0.0
    planner_start_kwh: float = 0.0
    planner_kwh: float | None = None
    actual_kwh: float | None = None
    actual_cost: float = 0.0
    planner_cost: float = 0.0
    slots: int = 0
    estimated_slots: int = 0
    """Slots whose actual grid energy was estimated, not metered."""

    days: dict[str, list[float]] = field(default_factory=dict)
    """Local date: [actual cost, planner cost]."""

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> ShadowState:
        """Read back a stored state, ignoring unknown keys."""
        if not data:
            return cls()
        return cls(**{k: v for k, v in data.items() if k in cls.__slots__})

    def as_dict(self) -> dict[str, Any]:
        """For storage."""
        return asdict(self)


def battery_grid_kw(
    battery: BatterySpec, start_kwh: float, end_kwh: float, hours: float = SLOT_HOURS
) -> float:
    """Grid-side battery power that moved the stored energy from start to end."""
    change = end_kwh - start_kwh
    if change >= 0:
        return change / battery.charge_efficiency / hours
    return change * battery.discharge_efficiency / hours


class ShadowTracker:
    """Books the actual cost and the full planner's cost slot by slot."""

    def __init__(self, data: dict[str, Any] | None = None) -> None:
        """Continue from stored totals."""
        self.state = ShadowState.from_dict(data)

    def reset(self, now: datetime, battery_kwh: float) -> None:
        """Start counting again from ``now``."""
        self.state = ShadowState(
            since=now.isoformat(),
            actual_start_kwh=battery_kwh,
            planner_start_kwh=battery_kwh,
            planner_kwh=battery_kwh,
            actual_kwh=battery_kwh,
        )

    def record(
        self,
        *,
        start: datetime,
        day: str,
        price: PriceSlot,
        intent: BatteryIntent | None,
        battery: BatterySpec,
        site: SiteSpec,
        load_kw: float,
        pv_kw: float,
        car_kw: float,
        car_phase_kw: float,
        grid_kw: float | None,
        battery_start_kwh: float,
        battery_end_kwh: float,
    ) -> None:
        """Book one finished slot.

        ``grid_kw`` is the metered average grid power (positive when buying);
        ``None`` estimates it from the loads and the battery level change.
        """
        state = self.state
        if state.planner_kwh is None or state.since is None:
            self.reset(start, battery_start_kwh)
            state = self.state
        if grid_kw is None:
            grid_kw = (
                load_kw
                + car_kw
                - pv_kw
                + battery_grid_kw(battery, battery_start_kwh, battery_end_kwh)
            )
            state.estimated_slots += 1
        actual = _slot_cost(grid_kw, price)
        if grid_kw < 0 and not site.export_allowed:
            actual = 0.0
        loads = slot_loads(site, [load_kw], [load_kw], [pv_kw], [car_kw], [car_phase_kw])
        assert state.planner_kwh is not None
        step = _BatteryModel(battery, site).step(
            intent or BatteryIntent.SELF_USE, state.planner_kwh, loads[0], price
        )
        planner = (
            0.0 if step.grid_kw < 0 and not site.export_allowed else _slot_cost(step.grid_kw, price)
        )
        state.planner_kwh = step.level
        state.actual_kwh = battery_end_kwh
        state.actual_cost += actual
        state.planner_cost += planner
        state.slots += 1
        totals = state.days.setdefault(day, [0.0, 0.0])
        totals[0] += actual
        totals[1] += planner
        for old in sorted(state.days)[:-KEEP_DAYS]:
            del state.days[old]

    def summary(self, value_per_kwh: float) -> dict[str, Any]:
        """Totals, with the difference in stored energy valued at ``value_per_kwh``.

        ``planner_advantage`` is what the full planner would have saved over
        what actually happened; negative means the actual control did better.
        """
        state = self.state
        actual_change = (state.actual_kwh or 0.0) - state.actual_start_kwh
        planner_change = (state.planner_kwh or 0.0) - state.planner_start_kwh
        actual = state.actual_cost - actual_change * value_per_kwh
        planner = state.planner_cost - planner_change * value_per_kwh
        return {
            "since": state.since,
            "slots": state.slots,
            "estimated_slots": state.estimated_slots,
            "actual_cost": round(state.actual_cost, 2),
            "planner_cost": round(state.planner_cost, 2),
            "actual_battery_kwh": None if state.actual_kwh is None else round(state.actual_kwh, 2),
            "planner_battery_kwh": None
            if state.planner_kwh is None
            else round(state.planner_kwh, 2),
            "stored_value_per_kwh": round(value_per_kwh, 3),
            "planner_advantage": round(actual - planner, 2),
            "days": {
                day: {"actual": round(a, 2), "planner": round(p, 2)}
                for day, (a, p) in sorted(state.days.items())[-7:]
            },
        }
