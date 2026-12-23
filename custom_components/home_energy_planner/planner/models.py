"""Data models shared by the planner modules."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

SLOT_MINUTES = 15
SLOT = timedelta(minutes=SLOT_MINUTES)
SLOT_HOURS = SLOT_MINUTES / 60


class BatteryIntent(StrEnum):
    """What the planner wants the battery to do in a slot.

    The battery adapter maps each intent to whatever the hardware offers.
    """

    AUTO = "auto"
    """Hand the battery back to its own controller."""

    SELF_USE = "self_use"
    """Cover house load from the battery, store solar surplus, no grid trade."""

    GRID_CHARGE = "grid_charge"
    """Charge from the grid as fast as the import limits allow."""

    EXPORT = "export"
    """Discharge at full power and sell what the house does not use."""

    IDLE = "idle"
    """Hold the charge level: no discharge, solar surplus may still charge."""


@dataclass(frozen=True, slots=True)
class PriceSlot:
    """Prices for one 15 minute slot, in currency per kWh."""

    start: datetime
    buy: float
    sell: float | None = None
    estimated: bool = False
    """Beyond the published prices: estimated from recent days, used for cars only."""


@dataclass(frozen=True, slots=True)
class SiteSpec:
    """The grid connection."""

    phases: int = 3
    fuse_a: float = 25.0
    voltage: float = 230.0
    fuse_margin: float = 0.95
    """Fraction of the fuse rating the planner may schedule up to."""

    import_limit_kw: float | None = None
    """Total import cap enforced by the inverter when it grid charges."""

    export_allowed: bool = True
    export_limit_kw: float | None = None
    battery_phase: int | None = None
    """Phase a single-phase battery inverter is on; ``None`` when it uses all phases."""

    @property
    def phase_limit_kw(self) -> float:
        """Power the planner may schedule on one phase."""
        return self.fuse_a * self.voltage * self.fuse_margin / 1000

    @property
    def max_import_kw(self) -> float:
        """Total import the planner may schedule, summed over all phases."""
        return self.phases * self.phase_limit_kw


@dataclass(frozen=True, slots=True)
class BatterySpec:
    """A home battery as the planner sees it."""

    capacity_kwh: float
    min_soc: float = 0.15
    max_soc: float = 0.90
    max_charge_kw: float = 3.0
    max_discharge_kw: float = 3.0
    charge_efficiency: float = 0.95
    discharge_efficiency: float = 0.95
    wear_cost: float = 0.0
    """Cost per kWh discharged, for capacity lost to cycling."""

    intents: frozenset[BatteryIntent] = field(
        default_factory=lambda: frozenset(
            {
                BatteryIntent.SELF_USE,
                BatteryIntent.GRID_CHARGE,
                BatteryIntent.EXPORT,
            }
        )
    )

    @property
    def min_kwh(self) -> float:
        """Lowest allowed stored energy."""
        return self.capacity_kwh * self.min_soc

    @property
    def max_kwh(self) -> float:
        """Highest allowed stored energy."""
        return self.capacity_kwh * self.max_soc


@dataclass(frozen=True, slots=True)
class CarNeed:
    """What one car needs from the planner."""

    car_id: str
    energy_needed_kwh: float
    """Energy that must be in the car by the deadline."""

    deadline: datetime | None
    max_kw: float
    extra_kwh: float = 0.0
    """Energy the car may take beyond the need, if cheap enough."""

    value_price: float | None = None
    """Highest buy price worth paying for the extra energy."""

    min_kw: float = 0.0
    efficiency: float = 0.9
    """Fraction of grid energy that ends up in the car battery."""

    phases: int = 3
    """Phases the car charges on."""

    asap: bool = False
    """Charge as soon as possible, whatever the price ("charge now")."""

    available_from: datetime | None = None
    """Earliest start: the expected plug-in time of a car that is not plugged in yet."""

    expected: bool = False
    """Planned ahead for a car that is not plugged in yet; nothing is switched for it."""

    one_stretch: bool = False
    """Charge in one unbroken stretch instead of the cheapest scattered slots.

    The battery then charges before or after the car instead of in its gaps.
    """


@dataclass(frozen=True, slots=True)
class PlanInputs:
    """Everything the planner needs for one run."""

    now: datetime
    prices: list[PriceSlot]
    load_kw: list[float]
    """Expected house load per slot, without cars."""

    load_kw_high: list[float]
    """Cautious (high) house load per slot, used for export decisions."""

    pv_kw: list[float]
    site: SiteSpec
    battery: BatterySpec | None = None
    battery_kwh: float = 0.0
    cars: list[CarNeed] = field(default_factory=list)
    terminal_price: float | None = None
    """Value of one stored kWh at the end of the horizon."""

    car_solar: bool = False
    """Let cars prefer slots with expected solar surplus."""

    house_reserve: float = 0.0
    """Share (0 to 1) of the cautious house need until the next cheap hours that
    selling must leave in the battery."""

    @property
    def known_count(self) -> int:
        """Slots with published prices; estimated slots follow them."""
        return sum(1 for price in self.prices if not price.estimated)


@dataclass(slots=True)
class PlanSlot:
    """The plan for one slot."""

    start: datetime
    buy: float
    sell: float | None
    load_kw: float
    pv_kw: float
    battery_intent: BatteryIntent | None = None
    battery_kw: float = 0.0
    """Positive when charging, negative when discharging."""

    battery_kwh_end: float | None = None
    car_kw: dict[str, float] = field(default_factory=dict)
    grid_kw: float = 0.0
    cost: float = 0.0


@dataclass(slots=True)
class CarSchedule:
    """The planned charging of one car."""

    car_id: str
    energy_kwh: float = 0.0
    """Grid energy planned for the car."""

    shortfall_kwh: float = 0.0
    """Need that cannot be met before the deadline."""

    cost: float = 0.0
    slots: list[datetime] = field(default_factory=list)
    limited_kw: dict[datetime, float] = field(default_factory=dict)
    """Slots where the fuse leaves less than the car's full power, and that power."""

    @property
    def first_start(self) -> datetime | None:
        """When charging starts."""
        return self.slots[0] if self.slots else None


@dataclass(slots=True)
class Plan:
    """The result of a planner run."""

    created: datetime
    slots: list[PlanSlot]
    cars: dict[str, CarSchedule]
    cost: float
    baseline_cost: float
    """Cost of the same horizon with no battery and cars charged at once."""

    stored_value_change: float = 0.0
    """Value of the change in stored battery energy over the horizon."""

    @property
    def savings(self) -> float:
        """How much the plan saves compared to the baseline.

        Energy left in (or taken from) the battery is counted at its value, so
        a plan that just drains the battery does not look like a saving.
        """
        return self.baseline_cost - (self.cost - self.stored_value_change)

    def slot_at(self, when: datetime) -> PlanSlot | None:
        """Return the slot that contains a moment."""
        for slot in self.slots:
            if slot.start <= when < slot.start + SLOT:
                return slot
        return None
