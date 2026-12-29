"""Coordinator: gathers inputs, learns, plans, and hands the plan to control."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, time, timedelta
import logging
import math
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .adapters import Car, ModeSelectBattery, OwnContexts, SwitchCharger, parse_time_of_day
from .const import (
    BATTERY_MODE_SELECT,
    BATTERY_PHASE_ALL,
    CONF_BATTERY_CAPACITY_KWH,
    CONF_BATTERY_CYCLES,
    CONF_BATTERY_EOL,
    CONF_BATTERY_PHASE,
    CONF_BATTERY_PRICE,
    CONF_BATTERY_STRATEGY,
    CONF_BATTERY_TYPE,
    CONF_BOOTSTRAP_DAYS,
    CONF_BOOTSTRAP_END,
    CONF_BOOTSTRAP_MAX_KW,
    CONF_BOOTSTRAP_SENSORS,
    CONF_BUY_PRICE_SENSOR,
    CONF_CALENDAR,
    CONF_CAR_ARRIVAL,
    CONF_CAR_FAR_KM,
    CONF_CAR_ONE_STRETCH,
    CONF_CAR_REMINDER,
    CONF_CAR_SOLAR,
    CONF_CHARGE_EFFICIENCY,
    CONF_FUSE_A,
    CONF_GRID_POWER_SENSOR,
    CONF_GUEST_MODE_ENTITY,
    CONF_GUESTS_ENTITY,
    CONF_HOLIDAY_CALENDAR,
    CONF_HORIZON_HOURS,
    CONF_HOUSE_RESERVE,
    CONF_IMPORT_LIMIT_KW,
    CONF_KEYWORDS,
    CONF_LEADS,
    CONF_LOAD_INCLUDES_CARS,
    CONF_LOAD_POWER_SENSOR,
    CONF_NOTIFY_PRIORITY,
    CONF_NOTIFY_SERVICE,
    CONF_NOTIFY_WHEN,
    CONF_OVERRIDE_MIN_GAIN,
    CONF_PERSONS,
    CONF_PHASES,
    CONF_PLACES,
    CONF_PRICE_AREA,
    CONF_PRICE_FORECAST,
    CONF_PV_POWER_SENSOR,
    CONF_SELL_FEE,
    CONF_SOLAR_FORECAST_FIELD,
    CONF_SOLAR_FORECAST_SENSORS,
    CONF_SPOT_PRICE_SENSOR,
    CONF_UNKNOWN_CAR_DEPARTURE,
    CONF_UNKNOWN_CAR_ENERGY,
    CONF_VACATION_ENTITY,
    CONF_VALUE_CHEAP_END,
    CONF_VALUE_CHEAP_START,
    CONF_VALUE_DAYS,
    CONF_VOLTAGE,
    CONF_WEAR_COST_OVERRIDE,
    CONF_WEATHER_ENTITY,
    DEFAULT_OPTIONS,
    DOMAIN,
    MODE_NOW,
    MODE_SMART,
    NOTIFY_ALWAYS,
    PRICE_FORECAST_WEATHER,
    STRATEGY_BATTERY_LEADS,
    SUBENTRY_AWAY_CALENDAR,
    SUBENTRY_CAR,
    SUBENTRY_CHARGER,
    SUBENTRY_NOTIFY,
    TICK_SECONDS,
    UNKNOWN_NOW,
    UNKNOWN_OFF,
    unknown_hours,
)
from .health import HealthMonitor
from .inputs import float_state, is_on, power_kw, series_from_entities
from .notifications import Notifier, NotifyTarget
from .planner.arrival import ROAD_FACTOR, Arrival, expected_arrival, straight_km
from .planner.cars import need_from_energy, need_from_soc, next_departure
from .planner.context import (
    HouseholdState,
    current_context,
    day_kind,
    expected_home,
    house_back,
    slot_context,
)
from .planner.load_forecast import LoadContext, LoadModel, Occupancy
from .planner.models import (
    SLOT,
    SLOT_HOURS,
    BatteryIntent,
    BatterySpec,
    CarNeed,
    Plan,
    PlanInputs,
    PriceSlot,
    SiteSpec,
)
from .planner.optimizer import make_plan
from .planner.overrides import OverrideDecision, decide_overrides, first_intent_from
from .planner.prices import (
    ESTIMATE_DAYS,
    build_price_slots,
    car_value_price,
    estimate_prices,
    terminal_price,
)
from .planner.series import floor_slot, resample, slot_starts
from .planner.shadow import ShadowTracker
from .planner.solar import SolarCorrector, Sun, sky_of
from .planner.sun import sun_position
from .price_forecast import SCORE_DAYS, PriceForecaster
from .sources import (
    AwayCalendar,
    SourceCache,
    async_history_load,
    async_past_presence,
    async_price_history,
    async_refresh_sources,
    trip_words,
)
from .store import RuntimeState, StateStore, is_paused, parse_dt
from .trip_watch import TripWatch

if TYPE_CHECKING:
    from .control import Controller

_LOGGER = logging.getLogger(__name__)
CLOUD_EVERY = timedelta(minutes=30)

type HepConfigEntry = ConfigEntry[HepCoordinator]

UNKNOWN_CAR = "unknown"
UNKNOWN_CAR_EFFICIENCY = 0.9
REMIND_BEFORE = timedelta(minutes=60)
"""Remind to plug in a car at home this long before its planned charging."""
SOLAR_WATTS_THRESHOLD = 50.0


def _plan_key(inputs: PlanInputs) -> tuple[Any, ...]:
    """What a plan depends on, rounded so that noise does not force a new plan."""
    return (
        tuple(
            (p.start, round(p.buy, 4), None if p.sell is None else round(p.sell, 4))
            for p in inputs.prices
        ),
        tuple(round(v, 2) for v in inputs.load_kw),
        tuple(round(v, 2) for v in inputs.pv_kw),
        inputs.car_solar,
        inputs.site,
        inputs.battery,
        round(inputs.battery_kwh, 1),
        tuple(
            (
                c.car_id,
                round(c.energy_needed_kwh, 1),
                round(c.extra_kwh, 1),
                c.deadline,
                c.max_kw,
                c.value_price,
                c.asap,
                c.available_from,
            )
            for c in inputs.cars
        ),
        inputs.house_reserve,
    )


@dataclass(slots=True)
class CarView:
    """What entities show about one car."""

    car_id: str
    name: str
    at_charger: bool = False
    charger_id: str | None = None
    soc: float | None = None
    departure: datetime | None = None
    need_kwh: float = 0.0
    planned_kwh: float = 0.0
    planned_start: datetime | None = None
    planned_cost: float = 0.0
    shortfall_kwh: float = 0.0
    expected_soc: float | None = None
    charging_now: bool = False
    expected_arrival: datetime | None = None
    """When a car that is not plugged in is expected at its charger."""

    expected_level: float | None = None
    """Its expected charge level on arrival."""

    home_unplugged: bool = False


@dataclass(slots=True)
class PlannerData:
    """Snapshot shared with entities."""

    status: str = "starting"
    plan: Plan | None = None
    buy_now: float | None = None
    sell_now: float | None = None
    load_forecast_kw: float | None = None
    peak_phase_a: float | None = None
    fuse_overload: bool = False
    battery_planned: str | None = None
    battery_actual: str | None = None
    battery_mismatch: bool = False
    battery_target_soc: float | None = None
    next_action: str = "none"
    would_do: list[str] = field(default_factory=list)
    cars: dict[str, CarView] = field(default_factory=dict)
    chargers: dict[str, dict[str, Any]] = field(default_factory=dict)


class HepCoordinator(DataUpdateCoordinator[PlannerData]):
    """Central object of one config entry."""

    config_entry: HepConfigEntry
    controller: Controller

    def __init__(self, hass: HomeAssistant, entry: HepConfigEntry) -> None:
        """Set up from the config entry."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=TICK_SECONDS),
        )
        self.entry = entry
        self.config: dict[str, Any] = dict(entry.data)
        self.options: dict[str, Any] = {**DEFAULT_OPTIONS, **entry.options}
        self.store = StateStore(hass, entry.entry_id)
        self.contexts = OwnContexts()
        self.notifier = Notifier(hass, entry.entry_id[:8])
        self.sources = SourceCache()
        self.trips = TripWatch(self)
        self.battery: ModeSelectBattery | None = None
        self.cars: dict[str, Car] = {}
        self.chargers: dict[str, SwitchCharger] = {}
        self.away_calendars: list[AwayCalendar] = []
        self.load_model = LoadModel()
        self.solar_model = SolarCorrector()
        self.plan: Plan | None = None
        self.planner_device_id: str | None = None
        self._force_plan = True
        self._plan_key: tuple[Any, ...] | None = None
        self._last_plan: datetime | None = None
        self._obs_slot: datetime | None = None
        self._obs: list[tuple[float, float | None, float | None]] = []
        self._obs_cars: list[float] = []
        self._obs_grid: list[float] = []
        self._obs_battery_kwh: float | None = None
        self.overrides = OverrideDecision()
        """Where the planner overrides the battery's own controller."""
        self.shadow = ShadowTracker()
        self.override_reasons: list[str] = []
        """What Home Assistant knows that the battery does not, in words."""
        self._shadow_intent: dict[datetime, BatteryIntent] = {}
        self._price_history: dict[datetime, float] = {}
        self._solar_forecast_now: dict[datetime, float] = {}
        self._cloud_forecast: dict[datetime, float] = {}
        """Forecast cloud cover (%) per hour, from the weather entity."""
        self._cloud_at: datetime | None = None
        self._obs_cloud: list[float] = []
        self.load_high_now: float | None = None
        """Cautious house load forecast for the current slot."""
        self.forecaster: PriceForecaster | None = None
        self._forecast_running = False
        self._forecast_at: datetime | None = None
        self._reminded: set[str] = set()
        self.data = PlannerData()
        self.health = HealthMonitor(self)
        self.reloading = False
        """Set while the entry reloads, so the battery is not handed back."""
        self._build()

    # ------------------------------------------------------------------ setup

    def _build(self) -> None:
        """Create adapters from config data and subentries."""
        config = self.config
        if config.get(CONF_BATTERY_TYPE) == BATTERY_MODE_SELECT:
            self.battery = ModeSelectBattery(self.hass, config, self.contexts)
        targets: list[NotifyTarget] = []
        for subentry in self.entry.subentries.values():
            data = subentry.data
            if subentry.subentry_type == SUBENTRY_CHARGER:
                self.chargers[subentry.subentry_id] = SwitchCharger(
                    self.hass, subentry.subentry_id, subentry.title, data, self.contexts
                )
            elif subentry.subentry_type == SUBENTRY_CAR:
                self.cars[subentry.subentry_id] = Car(
                    self.hass, subentry.subentry_id, subentry.title, data, self.contexts
                )
            elif subentry.subentry_type == SUBENTRY_NOTIFY:
                targets.append(
                    NotifyTarget(
                        str(data[CONF_NOTIFY_SERVICE]),
                        data.get("tracker"),
                        str(data.get(CONF_NOTIFY_WHEN, NOTIFY_ALWAYS)),
                        bool(data.get(CONF_NOTIFY_PRIORITY, False)),
                    )
                )
            elif subentry.subentry_type == SUBENTRY_AWAY_CALENDAR:
                keywords = tuple(w.lower() for w in trip_words(data.get(CONF_KEYWORDS)))
                self.away_calendars.append(
                    AwayCalendar(
                        str(data[CONF_CALENDAR]),
                        frozenset(data.get(CONF_PERSONS, [])),
                        keywords,
                        bool(data.get(CONF_PLACES, bool(keywords))),
                    )
                )
        self.notifier.targets = targets

    @property
    def state(self) -> RuntimeState:
        """Persistent runtime state."""
        return self.store.state

    async def async_load(self) -> None:
        """Load stored state and learned models."""
        state = await self.store.async_load()
        self.load_model = LoadModel.from_dict(state.load_model)
        self.solar_model = SolarCorrector.from_dict(state.solar_model)
        self.shadow = ShadowTracker(state.shadow)
        for car_id in self.cars:
            state.car(car_id)
        self.notifier.active = set(state.notification_tags)

        def _tags_changed() -> None:
            state.notification_tags = sorted(self.notifier.active)
            self.store.async_schedule_save()

        self.notifier.on_change = _tags_changed
        await self.trips.async_setup()
        for key, value in state.price_history.items():
            moment = parse_dt(key)
            if moment is not None:
                self._price_history[moment] = float(value)
        if self.options.get(CONF_PRICE_FORECAST) == PRICE_FORECAST_WEATHER:
            forecaster = PriceForecaster(
                self.hass, str(self.options.get(CONF_PRICE_AREA)).upper(), state.price_model
            )
            if forecaster.enabled:
                self.forecaster = forecaster

    async def _async_update_forecaster(self, now: datetime) -> None:
        """Refresh the price forecast in the background."""
        forecaster = self.forecaster
        if forecaster is None:
            return
        try:
            await forecaster.async_update(now, self._price_history)
            self.state.price_model = forecaster.stored()
            self.store.async_schedule_save()
            issue_id = f"price_forecast_worse_{self.entry.entry_id}"
            if forecaster.trusted:
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            else:
                stats = forecaster.accuracy(now)
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    issue_id,
                    is_fixable=False,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key="price_forecast_worse",
                    translation_placeholders={
                        "error": f"{stats['error']:.3f}",
                        "recent": f"{stats['error_recent_days']:.3f}",
                        "days": str(SCORE_DAYS),
                    },
                )
            self.request_replan()
        finally:
            self._forecast_running = False

    def start_forecast_update(self, now: datetime) -> None:
        """Start a background refresh of the price forecast if one is due."""
        if self.forecaster is None or self._forecast_running:
            return
        if self._forecast_at is not None and now - self._forecast_at < timedelta(minutes=10):
            return
        self._forecast_running = True
        self._forecast_at = now
        self.entry.async_create_background_task(
            self.hass, self._async_update_forecaster(now), "home_energy_planner price forecast"
        )

    async def async_bootstrap(self) -> None:
        """Seed the price history and the load model from the recorder, once."""
        await self.async_seed_prices()
        state = self.state
        sensors = self.options.get(CONF_BOOTSTRAP_SENSORS) or []
        if state.bootstrapped or not sensors:
            return
        end_raw = self.options.get(CONF_BOOTSTRAP_END)
        end_date = dt_util.parse_date(str(end_raw)) if end_raw else None
        end = dt_util.start_of_local_day(end_date) if end_date else None
        rows = await async_history_load(
            self.hass, sensors, int(self.options[CONF_BOOTSTRAP_DAYS]), end
        )
        limit = float(self.options[CONF_BOOTSTRAP_MAX_KW])
        rows = [(moment, value) for moment, value in rows if value <= limit]
        if not rows:
            return
        presence, holidays = await async_past_presence(
            self.hass,
            self.config.get(CONF_PERSONS) or [],
            self.config.get(CONF_GUESTS_ENTITY),
            self.away_calendars,
            self.config.get(CONF_HOLIDAY_CALENDAR),
            rows[0][0],
            rows[-1][0] + timedelta(hours=1),
            self.trips.reader,
            self.leads,
        )
        labelled = 0
        for moment, value in rows:
            day = day_kind(moment, holidays)
            occupancy = presence.occupancy(moment + timedelta(minutes=30))
            for quarter in range(4):
                slot = moment + SLOT * quarter
                if occupancy is None:
                    self.load_model.update_general(slot, value, day)
                else:
                    self.load_model.update(slot, value, LoadContext(day, occupancy))
            labelled += occupancy is not None
        state.bootstrapped = True
        state.load_model = self.load_model.as_dict()
        self.store.async_schedule_save()
        _LOGGER.info(
            "Load profile seeded from %d hours of history, %d with known occupancy",
            len(rows),
            labelled,
        )

    # ------------------------------------------------------------- helpers

    def request_replan(self) -> None:
        """Plan again at the next refresh."""
        self._force_plan = True

    def site(self) -> SiteSpec:
        """The grid connection."""
        limit = self.config.get(CONF_IMPORT_LIMIT_KW)
        phase = str(self.config.get(CONF_BATTERY_PHASE) or BATTERY_PHASE_ALL)
        return SiteSpec(
            phases=int(self.config.get(CONF_PHASES, 3)),
            fuse_a=float(self.config.get(CONF_FUSE_A, 25)),
            voltage=float(self.config.get(CONF_VOLTAGE, 230)),
            import_limit_kw=float(limit) if limit else None,
            export_allowed=self.state.export_allowed,
            battery_phase=int(phase) if phase.isdigit() and self.battery else None,
        )

    def wear_cost(self) -> float:
        """Battery wear cost per kWh discharged."""
        override = self.options.get(CONF_WEAR_COST_OVERRIDE)
        if override not in (None, ""):
            return float(override)
        price = float(self.options.get(CONF_BATTERY_PRICE) or 0)
        capacity = float(self.config.get(CONF_BATTERY_CAPACITY_KWH) or 0)
        cycles = float(self.options.get(CONF_BATTERY_CYCLES) or 0)
        eol = float(self.options.get(CONF_BATTERY_EOL) or 70) / 100
        if price <= 0 or capacity <= 0 or cycles <= 0:
            return 0.0
        return price / capacity * (1 - eol) / cycles

    def battery_spec(self) -> BatterySpec | None:
        """Battery for the planner, if it can be planned."""
        battery = self.battery
        if battery is None or not battery.available:
            return None
        efficiency = math.sqrt(float(self.options[CONF_CHARGE_EFFICIENCY]) / 100)
        return BatterySpec(
            capacity_kwh=battery.capacity_kwh,
            min_soc=battery.min_soc,
            max_soc=battery.max_soc,
            max_charge_kw=battery.max_charge_kw,
            max_discharge_kw=battery.max_discharge_kw,
            charge_efficiency=efficiency,
            discharge_efficiency=efficiency,
            wear_cost=self.wear_cost(),
            intents=self.battery_intents,
        )

    def _household(self, now: datetime) -> HouseholdState:
        persons: list[str] = self.config.get(CONF_PERSONS) or []
        return HouseholdState(
            now=now,
            home_now={p: bool(is_on(self.hass, p)) for p in persons},
            guests_now=bool(is_on(self.hass, self.config.get(CONF_GUESTS_ENTITY))),
            vacation=bool(is_on(self.hass, self.config.get(CONF_VACATION_ENTITY))),
            guest_mode=bool(is_on(self.hass, self.config.get(CONF_GUEST_MODE_ENTITY))),
            hints=self.sources.hints,
            holidays=self.sources.holidays,
            leads=self.leads,
            travel=self.trips.travel(),
            return_at=self.trips.return_at,
        )

    @property
    def leads(self) -> frozenset[str]:
        """Residents whose absence means the house is empty."""
        return frozenset(self.options.get(CONF_LEADS) or [])

    def house_empty_by_calendar(self, now: datetime) -> bool:
        """Whether the calendars alone say that everyone is away now."""
        local = dt_util.as_local(now)
        later = local + timedelta(minutes=1)
        state = HouseholdState(
            now=local - timedelta(hours=3),
            home_now=dict.fromkeys(self.config.get(CONF_PERSONS) or [], False),
            hints=self.sources.hints,
            leads=self.leads,
        )
        return not expected_home(state, later)

    def car_power_now(self) -> float:
        """Estimated total car charging power right now."""
        total = 0.0
        for charger in self.chargers.values():
            status = charger.status()
            if status.power_kw is not None:
                total += status.power_kw
            elif status.charging:
                total += charger.max_kw
        return total

    def house_load_now(self) -> float | None:
        """House load without cars."""
        load = power_kw(self.hass, self.config.get(CONF_LOAD_POWER_SENSOR))
        if load is None:
            return None
        if self.config.get(CONF_LOAD_INCLUDES_CARS, True):
            load -= self.car_power_now()
        return max(0.0, load)

    # ------------------------------------------------------------- learning

    def _learn(self, now: datetime) -> None:
        """Average observations per slot and feed finished slots to the models."""
        slot = floor_slot(now)
        if self._obs_slot is not None and slot != self._obs_slot and self._obs:
            loads = [o[0] for o in self._obs]
            local = dt_util.as_local(self._obs_slot)
            context = current_context(self._household(local))
            self._track_usage(local, sum(loads) / len(loads), context.day)
            self.load_model.update(local, sum(loads) / len(loads), context)
            pv = [o[1] for o in self._obs if o[1] is not None]
            forecast = self._solar_forecast_now.get(self._obs_slot)
            if pv and forecast is not None:
                clouds = self._obs_cloud
                sky = sky_of(sum(clouds) / len(clouds)) if clouds else None
                self.solar_model.update(self._sun(self._obs_slot), sky, forecast, sum(pv) / len(pv))
            self.state.load_model = self.load_model.as_dict()
            self.state.solar_model = self.solar_model.as_dict()
            self._book_shadow(self._obs_slot, loads, pv)
            self.store.async_schedule_save()
            self._obs = []
        if slot != self._obs_slot:
            self._obs_cloud = []
            self._obs_cars = []
            self._obs_grid = []
            self._obs_battery_kwh = self.stored_battery_kwh()
        self._obs_slot = slot
        load = self.house_load_now()
        if load is not None:
            pv_now = power_kw(self.hass, self.config.get(CONF_PV_POWER_SENSOR))
            self._obs.append((load, pv_now, None))
            cloud = self._cloud_now()
            if cloud is not None:
                self._obs_cloud.append(cloud)
            self._obs_cars.append(self.car_power_now())
            grid = power_kw(self.hass, self.config.get(CONF_GRID_POWER_SENSOR))
            if grid is not None:
                self._obs_grid.append(grid)

    def _track_usage(self, local: datetime, load_kw: float, day: str) -> None:
        """Keep the average load per hour for every set of people at home.

        The plan does not use it. It is there to see whether who is home matters
        enough to tell apart.
        """
        persons = self.config.get(CONF_PERSONS) or []
        home = "+".join(sorted(p for p in persons if is_on(self.hass, p))) or "nobody"
        row = self.state.usage_by_people.setdefault(f"{day}|{home}|{local.hour}", [0.0, 0])
        row[1] += 1
        row[0] = round(row[0] + (load_kw - row[0]) / row[1], 4)

    def _book_shadow(self, start: datetime, loads: list[float], pv: list[float]) -> None:
        """Book a finished slot in the shadow accounting."""
        spec = self.battery_spec()
        plan = self.plan
        slot = plan.slot_at(start) if plan else None
        begin = self._obs_battery_kwh
        end = self.stored_battery_kwh()
        if spec is None or slot is None or begin is None or end is None:
            return
        cars = sum(self._obs_cars) / len(self._obs_cars) if self._obs_cars else 0.0
        site = self.site()
        intent = self._shadow_intent.pop(floor_slot(start), None) or slot.battery_intent
        self.shadow.record(
            start=start,
            day=dt_util.as_local(start).date().isoformat(),
            price=PriceSlot(slot.start, slot.buy, slot.sell),
            intent=intent,
            battery=spec,
            site=site,
            load_kw=sum(loads) / len(loads),
            pv_kw=sum(pv) / len(pv) if pv else 0.0,
            car_kw=cars,
            car_phase_kw=cars / max(1, site.phases),
            grid_kw=sum(self._obs_grid) / len(self._obs_grid) if self._obs_grid else None,
            battery_start_kwh=begin,
            battery_end_kwh=end,
        )
        self.state.shadow = self.shadow.state.as_dict()

    def shadow_summary(self) -> dict[str, Any]:
        """Actual cost next to the full planner's, for the sensor and diagnostics."""
        spec = self.battery_spec()
        prices = self.plan.slots if self.plan else []
        value = (
            terminal_price(
                [PriceSlot(s.start, s.buy, s.sell) for s in prices], spec.discharge_efficiency
            )
            if spec is not None and prices
            else 0.0
        )
        return self.shadow.summary(value)

    @property
    def battery_leads(self) -> bool:
        """Whether the battery's own controller leads, with planner overrides."""
        return self.options.get(CONF_BATTERY_STRATEGY) == STRATEGY_BATTERY_LEADS

    @property
    def battery_intents(self) -> frozenset[BatteryIntent]:
        """What the plan may ask of the battery.

        A planner in charge may also ask a battery without a hold mode to hold:
        the battery's own mode then stands in. When the battery leads, that
        would be no override at all, so it is left out.
        """
        if self.battery is None:
            return frozenset()
        if self.battery.own_mode_holds and not self.battery_leads:
            return self.battery.intents | {BatteryIntent.IDLE}
        return self.battery.intents

    # ------------------------------------------------------------- planning

    def _value_price(self, fill: float, upcoming: list[float]) -> float | None:
        """Highest price worth paying above the minimum, judged against the days around.

        The comparison takes the last few days and every known or estimated
        price ahead, so "cheap" means cheap for this stretch of weather.
        """
        cutoff = dt_util.utcnow() - timedelta(days=int(self.options[CONF_VALUE_DAYS]))
        history = [v for k, v in self._price_history.items() if k >= cutoff] + upcoming
        return car_value_price(
            history,
            fill,
            float(self.options[CONF_VALUE_CHEAP_START]) / 100,
            float(self.options[CONF_VALUE_CHEAP_END]) / 100,
        )

    def _remember_prices(self, intervals_start: list[datetime], values: list[float | None]) -> None:
        for moment, value in zip(intervals_start, values, strict=True):
            if value is not None:
                self._price_history[moment] = value
        keep = max(int(self.options[CONF_VALUE_DAYS]), ESTIMATE_DAYS) + 1
        cutoff = dt_util.utcnow() - timedelta(days=keep)
        self._price_history = {k: v for k, v in self._price_history.items() if k >= cutoff}
        self.state.price_history = {k.isoformat(): v for k, v in self._price_history.items()}

    def _solar(self, starts: list[datetime]) -> list[float]:
        sensors = self.config.get(CONF_SOLAR_FORECAST_SENSORS) or []
        if sensors:
            field_name = self.config.get(CONF_SOLAR_FORECAST_FIELD) or None
            raw = resample(series_from_entities(self.hass, sensors, field_name), starts)
            values = [v or 0.0 for v in raw]
            if values and max(values) > SOLAR_WATTS_THRESHOLD:
                values = [v / 1000 for v in values]
            self._solar_forecast_now = dict(zip(starts, values, strict=True))
            suns = [self._sun(s) for s in starts]
            skies = [self._sky_at(s) for s in starts]
            return self.solar_model.apply(suns, skies, values)
        return [0.0] * len(starts)

    def _sun(self, start: datetime) -> Sun:
        """Where the sun is in the middle of a slot, from Home Assistant's location."""
        config = self.hass.config
        return sun_position(start + SLOT / 2, config.latitude, config.longitude)

    def _cloud_now(self) -> float | None:
        """Current cloud cover (%) from the weather entity, if one is set."""
        entity = self.config.get(CONF_WEATHER_ENTITY)
        state = self.hass.states.get(entity) if entity else None
        if state is None:
            return None
        try:
            return float(state.attributes["cloud_coverage"])
        except (KeyError, TypeError, ValueError):
            return None

    def _sky_at(self, start: datetime) -> str | None:
        """Clear or cloudy for a slot; None when no weather entity is set or unknown."""
        if not self.config.get(CONF_WEATHER_ENTITY):
            return None
        hour = start.replace(minute=0, second=0, microsecond=0)
        cloud = self._cloud_forecast.get(hour)
        if cloud is None and start <= dt_util.utcnow():
            cloud = self._cloud_now()
        return sky_of(cloud)

    async def _async_update_clouds(self, now: datetime) -> None:
        """Refresh the hourly cloud cover forecast every half hour."""
        entity = self.config.get(CONF_WEATHER_ENTITY)
        if not entity or (self._cloud_at is not None and now - self._cloud_at < CLOUD_EVERY):
            return
        self._cloud_at = now
        try:
            response: Any = await self.hass.services.async_call(
                "weather",
                "get_forecasts",
                {"type": "hourly"},
                target={"entity_id": entity},
                blocking=True,
                return_response=True,
            )
            forecast = response[entity]["forecast"]
            clouds: dict[datetime, float] = {}
            for item in forecast:
                moment = dt_util.parse_datetime(str(item["datetime"]))
                if moment is not None and item.get("cloud_coverage") is not None:
                    hour = dt_util.as_utc(moment).replace(minute=0, second=0, microsecond=0)
                    clouds[hour] = float(item["cloud_coverage"])
        except (HomeAssistantError, KeyError, TypeError, ValueError) as err:
            _LOGGER.debug("No hourly cloud forecast from %s: %s", entity, err)
            return
        self._cloud_forecast = clouds

    def _estimated_prices(self, prices: list[PriceSlot], starts: list[datetime]) -> list[PriceSlot]:
        """Estimated prices for the rest of the horizon past the published ones.

        From the weather-based forecast when it is on and ready, otherwise from
        the same time on recent days.
        """
        extra = starts[len(prices) :]
        if not extra:
            return []
        if self.forecaster is not None:
            estimated = self.forecaster.estimate(extra)
            if estimated:
                return estimated
        return estimate_prices(self._price_history, extra)

    def _clear_passed_departures(self, now: datetime) -> None:
        """Forget one-off departures that have passed; the daily time applies again."""
        for car_id in self.cars:
            car_state = self.state.car(car_id)
            override = parse_dt(car_state.departure_override)
            if override is not None and override <= now:
                car_state.departure_override = None
                self.store.async_schedule_save()
                self.request_replan()

    def _arrival(self, car: Car, soc: float | None, now: datetime) -> Arrival | None:
        """Expected plug-in of a car that is not plugged in."""
        if not self.config.get(CONF_PERSONS) and is_on(
            self.hass, self.config.get(CONF_VACATION_ENTITY)
        ):
            return None  # nothing else says when the household is back
        home = is_on(self.hass, car.tracker)
        road_km: float | None = None
        state = self.hass.states.get(car.tracker) if car.tracker else None
        if state is not None:
            lat, lon = state.attributes.get("latitude"), state.attributes.get("longitude")
            if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
                road_km = ROAD_FACTOR * straight_km(
                    float(lat), float(lon), self.hass.config.latitude, self.hass.config.longitude
                )
        usual = parse_time_of_day(self.options.get(CONF_CAR_ARRIVAL)) or time(17)
        local_now = dt_util.as_local(now)
        away_until = house_back(self._household(local_now))
        return expected_arrival(
            local_now,
            home=home,
            road_km=road_km,
            soc=soc,
            capacity_kwh=car.capacity_kwh,
            consumption_kwh_km=car.consumption_kwh_km,
            usual_arrival=usual,
            far_km=float(self.options[CONF_CAR_FAR_KM]),
            away_until=dt_util.as_local(away_until) if away_until else None,
        )

    async def async_seed_prices(self) -> None:
        """Fill the price history from the recorder, once, if it is empty."""
        if self._price_history:
            return
        end = dt_util.utcnow()
        start = end - timedelta(days=ESTIMATE_DAYS + 1)
        history = await async_price_history(
            self.hass, str(self.config[CONF_BUY_PRICE_SENSOR]), start, end
        )
        if not history:
            return
        self._price_history.update(history)
        self.state.price_history = {k.isoformat(): v for k, v in self._price_history.items()}
        self.store.async_schedule_save()
        _LOGGER.info("Price history seeded with %d slots", len(history))

    def _car_needs(
        self, now: datetime, upcoming: list[float] | None = None
    ) -> tuple[list[CarNeed], dict[str, CarView]]:
        """Needs for cars at a charger, and for cars expected at their charger.

        ``upcoming`` are the known and estimated buy prices ahead, which help
        decide what counts as cheap.
        """
        upcoming = upcoming or []
        needs: list[CarNeed] = []
        views: dict[str, CarView] = {}
        local_now = dt_util.as_local(now)
        assignments = self.controller.assignments()
        busy = {c for c, a in assignments.items() if a is not None}
        for car_id, car in self.cars.items():
            car_state = self.state.car(car_id)
            status = car.status()
            view = CarView(car_id, car.name, soc=status.soc)
            charger_id = next((c for c, a in assignments.items() if a == car_id), None)
            view.at_charger = charger_id is not None
            view.charger_id = charger_id
            override = parse_dt(car_state.departure_override)
            departure_time = parse_time_of_day(car_state.departure) or car.default_departure
            views[car_id] = view
            if not car_state.automation:
                continue
            if is_paused(car_state.paused_until, now) or car_state.manual_until is not None:
                continue
            if car_state.mode not in (MODE_SMART, MODE_NOW):
                continue
            arrival: Arrival | None = None
            soc = status.soc
            if charger_id is None:
                # Not plugged in: plan ahead at its usual charger, if it has a level and
                # the charger is free.
                if car.manual or soc is None or not car.charger_id:
                    view.departure = next_departure(local_now, departure_time, override)
                    continue
                if car.charger_id in busy or car.charger_id not in self.chargers:
                    view.departure = next_departure(local_now, departure_time, override)
                    continue
                arrival = self._arrival(car, soc, now)
                if arrival is None:
                    view.departure = next_departure(local_now, departure_time, override)
                    continue
                charger_id = car.charger_id
                soc = arrival.soc
                view.expected_arrival = arrival.at
                view.expected_level = arrival.soc
                view.home_unplugged = arrival.home_now
            departure = next_departure(
                arrival.at if arrival else local_now, departure_time, override
            )
            view.departure = departure
            charger = self.chargers[charger_id]
            asap = car_state.mode == MODE_NOW and arrival is None
            deadline: datetime | None = None if asap else departure
            if not car.manual and soc is not None:
                limit = status.limit or 100.0
                target = car_state.target if car_state.target is not None else car.default_target
                value_price = self._value_price(soc / max(limit, 1), upcoming)
                need = need_from_soc(
                    car_id,
                    soc,
                    car.capacity_kwh,
                    100.0 if asap else target,
                    limit,
                    deadline,
                    charger.max_kw,
                    value_price,
                    car.efficiency,
                    charger.min_kw,
                    charger.phases,
                    asap,
                )
            else:
                energy = (
                    car_state.energy_kwh if car_state.energy_kwh is not None else car.default_energy
                )
                need = need_from_energy(
                    car_id,
                    energy,
                    deadline,
                    charger.max_kw,
                    car.efficiency,
                    charger.min_kw,
                    charger.phases,
                    asap,
                )
            if arrival is not None:
                need = replace(need, available_from=arrival.at, expected=True)
            view.need_kwh = need.energy_needed_kwh
            needs.append(need)
        for charger_id, car_id in assignments.items():
            if car_id != UNKNOWN_CAR:
                continue
            action = self.controller.unknown_action(charger_id)
            if action == UNKNOWN_OFF:
                continue
            charger = self.chargers[charger_id]
            departure_time = parse_time_of_day(self.options[CONF_UNKNOWN_CAR_DEPARTURE]) or time(7)
            asap = action == UNKNOWN_NOW
            hours = unknown_hours(action)
            energy = (
                hours * charger.max_kw * UNKNOWN_CAR_EFFICIENCY
                if hours is not None
                else float(self.options[CONF_UNKNOWN_CAR_ENERGY])
            )
            needs.append(
                need_from_energy(
                    f"{UNKNOWN_CAR}:{charger_id}",
                    energy,
                    None if asap else next_departure(local_now, departure_time),
                    charger.max_kw,
                    UNKNOWN_CAR_EFFICIENCY,
                    charger.min_kw,
                    charger.phases,
                    asap,
                )
            )
        if self.options.get(CONF_CAR_ONE_STRETCH, True):
            needs = [replace(need, one_stretch=True) for need in needs]
        return needs, views

    async def _async_make_plan(self, now: datetime) -> Plan | None:
        horizon = int(self.options[CONF_HORIZON_HOURS]) * 4
        first = floor_slot(now)
        starts = slot_starts(first, horizon)
        buy = resample(
            series_from_entities(self.hass, [self.config[CONF_BUY_PRICE_SENSOR]]), starts
        )
        spot_sensor = self.config.get(CONF_SPOT_PRICE_SENSOR)
        spot = (
            resample(series_from_entities(self.hass, [spot_sensor]), starts)
            if spot_sensor
            else None
        )
        prices = build_price_slots(starts, buy, spot, float(self.options[CONF_SELL_FEE]))
        self._remember_prices(starts, buy)
        if not prices:
            return None
        estimated = self._estimated_prices(prices, starts)
        cars, views = self._car_needs(now, [p.buy for p in prices + estimated])
        # Estimated prices only matter up to the latest car departure.
        deadlines = [c.deadline for c in cars if c.deadline is not None and not c.asap]
        latest = max(deadlines) if deadlines else None
        prices += [p for p in estimated if latest is not None and p.start < latest]
        starts = starts[: len(prices)]
        local_starts = [dt_util.as_local(s) for s in starts]
        household = self._household(dt_util.as_local(now))
        contexts: list[LoadContext] = [slot_context(household, s) for s in local_starts]
        load, load_high = self.load_model.forecast(local_starts, contexts)
        pv = self._solar(starts)
        battery = self.battery_spec()
        battery_kwh = self.battery.stored_kwh() if self.battery and battery else 0.0
        inputs = PlanInputs(
            now=now,
            prices=prices,
            load_kw=load,
            load_kw_high=load_high,
            pv_kw=pv,
            site=self.site(),
            battery=battery,
            battery_kwh=battery_kwh or 0.0,
            cars=cars,
            car_solar=bool(self.options.get(CONF_CAR_SOLAR)),
            house_reserve=float(self.options.get(CONF_HOUSE_RESERVE) or 0) / 100,
        )
        key = _plan_key(inputs)
        if self.plan is not None and key == self._plan_key:
            plan = self.plan  # nothing changed that would change the plan
        else:
            plan = await self.hass.async_add_executor_job(make_plan, inputs)
            self._plan_key = key
            await self._async_battery_decisions(inputs, plan, local_starts, contexts)
        for car_id, view in views.items():
            schedule = plan.cars.get(car_id)
            if schedule is None:
                continue
            view.planned_kwh = schedule.energy_kwh
            view.planned_start = schedule.first_start
            view.planned_cost = schedule.cost
            view.shortfall_kwh = schedule.shortfall_kwh
            car = self.cars[car_id]
            if view.soc is not None and not car.manual:
                added = schedule.energy_kwh * car.efficiency / car.capacity_kwh * 100
                view.expected_soc = min(100.0, view.soc + added)
        self.data.cars = views
        await self._async_remind(now, plan)
        self.data.load_forecast_kw = load[0] if load else None
        self.load_high_now = load_high[0] if load_high else None
        return plan

    async def _async_battery_decisions(
        self,
        inputs: PlanInputs,
        plan: Plan,
        local_starts: list[datetime],
        contexts: list[LoadContext],
    ) -> None:
        """Overrides of the battery's own controller, and the shadow battery's next move."""
        if inputs.battery is None:
            self.overrides = OverrideDecision()
            return
        reasons = []
        if any(car.energy_needed_kwh > 0 or car.extra_kwh > 0 for car in inputs.cars):
            reasons.append("planned car charging")
        if any(c.occupancy is Occupancy.AWAY for c in contexts):
            reasons.append("an empty house")
        if any(c.occupancy is Occupancy.GUESTS for c in contexts):
            reasons.append("guests")
        self.override_reasons = reasons
        if self.battery_leads:
            usual = [LoadContext(c.day, Occupancy.HOME) for c in contexts]
            typical, typical_high = self.load_model.forecast(local_starts, usual)
            previous = self.overrides
            self.overrides = await self.hass.async_add_executor_job(
                lambda: decide_overrides(
                    inputs,
                    plan,
                    typical,
                    typical_high,
                    float(self.options.get(CONF_OVERRIDE_MIN_GAIN) or 0),
                    holding=previous.active,
                )
            )
            if self.overrides.active != previous.active:
                _LOGGER.info(
                    "Battery override %s (expected gain %.2f, until %s)",
                    "starts" if self.overrides.active else "ends",
                    self.overrides.gain,
                    self.overrides.until,
                )
        else:
            self.overrides = OverrideDecision()
        level = self.shadow.state.planner_kwh
        if level is not None and plan.slots and abs(level - inputs.battery_kwh) > 0.5:
            intent = await self.hass.async_add_executor_job(first_intent_from, inputs, plan, level)
            if intent is not None:
                self._shadow_intent = {plan.slots[0].start: intent}
        else:
            self._shadow_intent = {}

    async def _async_remind(self, now: datetime, plan: Plan) -> None:
        """Ask for a car at home to be plugged in when its charging is near."""
        on = bool(self.options.get(CONF_CAR_REMINDER))
        for car_id, view in self.data.cars.items():
            schedule = plan.cars.get(car_id)
            start = schedule.first_start if schedule else None
            due = on and view.home_unplugged and start is not None and start - now <= REMIND_BEFORE
            if due and car_id not in self._reminded:
                self._reminded.add(car_id)
                local = dt_util.as_local(start) if start else None
                await self.notifier.async_send(
                    f"plug_in_{car_id}",
                    f"Plug in {view.name}",
                    f"Charging is planned from {local:%H:%M}." if local else "Charging is planned.",
                )
            elif not view.home_unplugged and car_id in self._reminded:
                self._reminded.discard(car_id)
                await self.notifier.async_clear(f"plug_in_{car_id}")

    def _summarise(self, now: datetime) -> None:
        data = self.data
        plan = self.plan
        slot = plan.slot_at(now) if plan else None
        data.plan = plan
        data.buy_now = slot.buy if slot else None
        data.sell_now = slot.sell if slot else None
        data.battery_planned = slot.battery_intent.value if slot and slot.battery_intent else None
        if slot and slot.battery_kwh_end is not None and self.battery:
            data.battery_target_soc = round(
                slot.battery_kwh_end / self.battery.capacity_kwh * 100, 1
            )
        else:
            data.battery_target_soc = None
        if self.battery:
            current = self.battery.current_intent()
            data.battery_actual = current.value if current else None
        for view in data.cars.values():
            view.charging_now = bool(slot and slot.car_kw.get(view.car_id))
        if not self.state.control:
            data.status = "shadow"
        elif is_paused(self.state.all_paused_until, now):
            data.status = "paused"
        elif plan is None:
            data.status = "no_prices"
        else:
            data.status = "active"

    # ------------------------------------------------------------- update

    async def _async_update_data(self) -> PlannerData:
        now = dt_util.utcnow()
        await async_refresh_sources(
            self.hass,
            self.sources,
            self.away_calendars,
            self.config.get(CONF_HOLIDAY_CALENDAR),
            trips=self.trips.reader,
        )
        await self.trips.async_check(now)
        self._learn(now)
        await self._async_update_clouds(now)
        self._clear_passed_departures(now)
        self.start_forecast_update(now)
        self.controller.update_assignments(now)
        slot = floor_slot(now)
        due = self._force_plan or self._last_plan is None or floor_slot(self._last_plan) != slot
        if due:
            self._force_plan = False
            self._last_plan = now
            plan = await self._async_make_plan(now)
            if plan is not None:
                self.plan = plan
                ir.async_delete_issue(self.hass, DOMAIN, f"no_prices_{self.entry.entry_id}")
            elif self.plan is None or self.plan.slot_at(now) is None:
                self.plan = None
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    f"no_prices_{self.entry.entry_id}",
                    is_fixable=False,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key="no_prices",
                    translation_placeholders={"entity": str(self.config[CONF_BUY_PRICE_SENSOR])},
                )
        self._summarise(now)
        await self.controller.async_execute(now)
        self.data.peak_phase_a = self.controller.peak_phase_a
        self.data.fuse_overload = self.controller.overload
        self.data.chargers = self.controller.charger_views()
        await self.health.async_check(now)
        return self.data

    def plan_attributes(self) -> list[dict[str, Any]]:
        """Compact plan for an entity attribute (not recorded)."""
        if self.plan is None:
            return []
        rows: list[dict[str, Any]] = []
        for slot in self.plan.slots:
            rows.append(
                {
                    "start": slot.start.isoformat(),
                    "buy": round(slot.buy, 4),
                    "sell": None if slot.sell is None else round(slot.sell, 4),
                    "battery": slot.battery_intent.value if slot.battery_intent else None,
                    "battery_kw": round(slot.battery_kw, 2),
                    "cars_kw": round(sum(slot.car_kw.values()), 2),
                    "load_kw": round(slot.load_kw, 2),
                    "pv_kw": round(slot.pv_kw, 2),
                    "grid_kw": round(slot.grid_kw, 2),
                }
            )
        return rows

    def option(self, key: str) -> Any:
        """One option with its default."""
        return self.options.get(key, DEFAULT_OPTIONS.get(key))

    def config_value(self, key: str) -> Any:
        """One config value."""
        return self.config.get(key)

    def subentry_name(self, subentry_id: str) -> str:
        """Title of a subentry."""
        sub = self.entry.subentries.get(subentry_id)
        return sub.title if sub else subentry_id

    @staticmethod
    def slot_hours() -> float:
        """Length of a slot in hours."""
        return SLOT_HOURS

    def stored_battery_kwh(self) -> float | None:
        """Energy in the battery now."""
        return self.battery.stored_kwh() if self.battery else None

    def battery_soc(self) -> float | None:
        """Battery level now."""
        return float_state(self.hass, self.battery.soc_sensor) if self.battery else None

    def describe(self) -> Mapping[str, Any]:
        """Short description for diagnostics."""
        return {
            "status": self.data.status,
            "cars": list(self.cars),
            "chargers": list(self.chargers),
            "battery": self.battery is not None,
            "load_samples": self.load_model.samples,
        }
