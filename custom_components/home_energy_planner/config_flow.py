"""Config, options, reconfigure and subentry flows."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er, selector
from homeassistant.util import dt as dt_util
import probatio

from .const import (
    BATTERY_MODE_SELECT,
    BATTERY_NONE,
    BATTERY_PHASE_ALL,
    CAR_INTEGRATED,
    CAR_MANUAL,
    CONF_ASK_RETURN_KM,
    CONF_BATTERY_BUSY_STATES,
    CONF_BATTERY_CAPACITY_KWH,
    CONF_BATTERY_CONTROLLER_SWITCH,
    CONF_BATTERY_CYCLES,
    CONF_BATTERY_EOL,
    CONF_BATTERY_MAX_CHARGE_KW,
    CONF_BATTERY_MAX_DISCHARGE_KW,
    CONF_BATTERY_MAX_SOC,
    CONF_BATTERY_MIN_SOC,
    CONF_BATTERY_PHASE,
    CONF_BATTERY_PRICE,
    CONF_BATTERY_SELECT,
    CONF_BATTERY_SOC_SENSOR,
    CONF_BATTERY_STATUS_SENSOR,
    CONF_BATTERY_STRATEGY,
    CONF_BATTERY_TYPE,
    CONF_BOOTSTRAP_DAYS,
    CONF_BOOTSTRAP_END,
    CONF_BOOTSTRAP_MAX_KW,
    CONF_BOOTSTRAP_SENSORS,
    CONF_BUY_PRICE_SENSOR,
    CONF_CALENDAR,
    CONF_CAR_AMPS_ENTITY,
    CONF_CAR_ARRIVAL,
    CONF_CAR_CAPACITY_KWH,
    CONF_CAR_CHARGE_SWITCH,
    CONF_CAR_CHARGER,
    CONF_CAR_CONSUMPTION,
    CONF_CAR_DEFAULT_DEPARTURE,
    CONF_CAR_DEFAULT_ENERGY,
    CONF_CAR_DEFAULT_TARGET,
    CONF_CAR_EFFICIENCY,
    CONF_CAR_FAR_KM,
    CONF_CAR_KIND,
    CONF_CAR_LIMIT_ENTITY,
    CONF_CAR_ONE_STRETCH,
    CONF_CAR_PLUGGED_SENSOR,
    CONF_CAR_POLL_MINUTES,
    CONF_CAR_REMINDER,
    CONF_CAR_SOC_SENSOR,
    CONF_CAR_SOLAR,
    CONF_CAR_TRACKER,
    CONF_CAR_UPDATE_BUTTON,
    CONF_CHARGE_EFFICIENCY,
    CONF_CHARGER_CHARGING_STATES,
    CONF_CHARGER_CONNECTED_STATES,
    CONF_CHARGER_MAX_AMPS,
    CONF_CHARGER_MIN_AMPS,
    CONF_CHARGER_PHASES,
    CONF_CHARGER_PLUGGED_SENSOR,
    CONF_CHARGER_POWER_SENSOR,
    CONF_CHARGER_STATE_SENSOR,
    CONF_CHARGER_SWITCH,
    CONF_FUSE_A,
    CONF_GRID_POWER_SENSOR,
    CONF_GUEST_MODE_ENTITY,
    CONF_GUESTS_ENTITY,
    CONF_HOLIDAY_CALENDAR,
    CONF_HORIZON_HOURS,
    CONF_HOUSE_RESERVE,
    CONF_IDENTIFY_MINUTES,
    CONF_IMPORT_LIMIT_KW,
    CONF_KEYWORDS,
    CONF_LEADS,
    CONF_LOAD_INCLUDES_CARS,
    CONF_LOAD_POWER_SENSOR,
    CONF_MIN_SWITCH_MINUTES,
    CONF_MODE_GRID_CHARGE,
    CONF_MODE_SELF_USE,
    CONF_NAME_GROUPS,
    CONF_NOTIFY_DEVICE,
    CONF_NOTIFY_PRIORITY,
    CONF_NOTIFY_SERVICE,
    CONF_NOTIFY_WHEN,
    CONF_OVERRIDE_MIN_GAIN,
    CONF_PERSONS,
    CONF_PHASE_CURRENT_SENSORS,
    CONF_PHASES,
    CONF_PLACES,
    CONF_PRICE_AREA,
    CONF_PRICE_FORECAST,
    CONF_PV_POWER_SENSOR,
    CONF_RETURN_TIME,
    CONF_SELL_FEE,
    CONF_SOLAR_FORECAST_FIELD,
    CONF_SOLAR_FORECAST_SENSORS,
    CONF_SPOT_PRICE_SENSOR,
    CONF_UNKNOWN_CAR_ACTION,
    CONF_UNKNOWN_CAR_DEPARTURE,
    CONF_UNKNOWN_CAR_ENERGY,
    CONF_VACATION_ENTITY,
    CONF_VALUE_CHEAP_END,
    CONF_VALUE_CHEAP_START,
    CONF_VALUE_DAYS,
    CONF_VOLTAGE,
    CONF_WATCHDOG_ENABLED,
    CONF_WATCHDOG_HARD_FACTOR,
    CONF_WATCHDOG_LIMIT_A,
    CONF_WATCHDOG_READINGS,
    CONF_WATCHDOG_RESUME_A,
    CONF_WATCHDOG_RESUME_MINUTES,
    CONF_WATCHDOG_THROTTLE,
    CONF_WEAR_COST_OVERRIDE,
    CONF_WEATHER_ENTITY,
    DEFAULT_CAR_CONSUMPTION,
    DEFAULT_CAR_MINIMUM,
    DEFAULT_OPTIONS,
    DOMAIN,
    MODE_KEYS,
    NOTIFY_ALWAYS,
    NOTIFY_HOME,
    PRICE_AREAS,
    PRICE_FORECAST_RECENT,
    PRICE_FORECAST_WEATHER,
    STRATEGY_BATTERY_LEADS,
    STRATEGY_PLANNER,
    SUBENTRY_AWAY_CALENDAR,
    SUBENTRY_CAR,
    SUBENTRY_CHARGER,
    SUBENTRY_NOTIFY,
    UNKNOWN_NOW,
    UNKNOWN_OFF,
    UNKNOWN_SMART,
)
from .inputs import series_from_entities
from .planner.series import floor_slot
from .planner.trips import parse_groups
from .sources import trip_words

CONF_CONFIRM = "confirm"
MIN_PRICE_SLOTS = 4


# --------------------------------------------------------------------- selectors


def _entity(
    domain: str | list[str],
    device_class: str | list[str] | None = None,
    multiple: bool = False,
) -> selector.EntitySelector:
    config = selector.EntitySelectorConfig(domain=domain, multiple=multiple)
    if device_class is not None:
        config = selector.EntitySelectorConfig(
            domain=domain, device_class=device_class, multiple=multiple
        )
    return selector.EntitySelector(config)


def _number(
    minimum: float,
    maximum: float,
    step: float = 1,
    unit: str | None = None,
) -> selector.NumberSelector:
    config = selector.NumberSelectorConfig(
        min=minimum, max=maximum, step=step, mode=selector.NumberSelectorMode.BOX
    )
    if unit is not None:
        config["unit_of_measurement"] = unit
    return selector.NumberSelector(config)


def _choice(
    options: list[str], key: str, custom: bool = False, multiple: bool = False
) -> selector.SelectSelector:
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=options,
            translation_key=key,
            custom_value=custom,
            multiple=multiple,
            mode=selector.SelectSelectorMode.DROPDOWN,
        )
    )


def _opt(key: str, defaults: dict[str, Any]) -> probatio.Optional:
    """Optional field that shows its current value when there is one."""
    value = defaults.get(key)
    if value in (None, "", []):
        return probatio.Optional(key)
    return probatio.Optional(key, description={"suggested_value": value})


def _req(key: str, defaults: dict[str, Any], default: Any = None) -> probatio.Required:
    value = defaults.get(key, default)
    if value is None:
        return probatio.Required(key)
    return probatio.Required(key, default=value)


def _clean(data: dict[str, Any]) -> dict[str, Any]:
    """Drop empty optional values."""
    return {k: v for k, v in data.items() if v not in (None, "", [])}


# --------------------------------------------------------------------- schemas

BATTERY_OPTIONAL_KEYS = (
    CONF_BATTERY_CONTROLLER_SWITCH,
    CONF_BATTERY_STATUS_SENSOR,
    CONF_BATTERY_BUSY_STATES,
)


def site_schema(d: dict[str, Any]) -> probatio.Schema:
    """Grid connection."""
    return probatio.Schema(
        {
            _req(CONF_NAME, d, "Home Energy Planner"): selector.TextSelector(),
            _req(CONF_PHASES, d, "3"): _choice(["1", "3"], "phases"),
            _req(CONF_FUSE_A, d, 25): _number(6, 200, 1, "A"),
            _req(CONF_VOLTAGE, d, 230): _number(100, 400, 1, "V"),
            _req(CONF_PHASE_CURRENT_SENSORS, d): _entity("sensor", "current", multiple=True),
            _opt(CONF_IMPORT_LIMIT_KW, d): _number(0, 100, 0.01, "kW"),
        }
    )


def price_schema(d: dict[str, Any]) -> probatio.Schema:
    """Price sensors."""
    return probatio.Schema(
        {
            _req(CONF_BUY_PRICE_SENSOR, d): _entity("sensor"),
            _opt(CONF_SPOT_PRICE_SENSOR, d): _entity("sensor"),
        }
    )


def power_schema(d: dict[str, Any]) -> probatio.Schema:
    """Power sensors."""
    return probatio.Schema(
        {
            _req(CONF_LOAD_POWER_SENSOR, d): _entity("sensor", "power"),
            _req(CONF_LOAD_INCLUDES_CARS, d, True): selector.BooleanSelector(),
            _opt(CONF_PV_POWER_SENSOR, d): _entity("sensor", "power"),
            _opt(CONF_GRID_POWER_SENSOR, d): _entity("sensor", "power"),
        }
    )


def battery_type_schema(d: dict[str, Any]) -> probatio.Schema:
    """Kind of battery control."""
    return probatio.Schema(
        {
            _req(CONF_BATTERY_TYPE, d, BATTERY_NONE): _choice(
                [BATTERY_NONE, BATTERY_MODE_SELECT], "battery_type"
            )
        }
    )


def battery_schema(d: dict[str, Any]) -> probatio.Schema:
    """Battery entities and limits."""
    return probatio.Schema(
        {
            _req(CONF_BATTERY_SELECT, d): _entity(["select", "input_select"]),
            _req(CONF_BATTERY_SOC_SENSOR, d): _entity("sensor", "battery"),
            _opt(CONF_BATTERY_CONTROLLER_SWITCH, d): _entity(["switch", "input_boolean"]),
            _opt(CONF_BATTERY_STATUS_SENSOR, d): _entity("sensor"),
            _opt(CONF_BATTERY_BUSY_STATES, d): selector.TextSelector(
                selector.TextSelectorConfig(multiple=True)
            ),
            _req(CONF_BATTERY_CAPACITY_KWH, d): _number(0.5, 500, 0.01, "kWh"),
            _req(CONF_BATTERY_MIN_SOC, d, 15): _number(0, 100, 1, "%"),
            _req(CONF_BATTERY_MAX_SOC, d, 90): _number(0, 100, 1, "%"),
            _req(CONF_BATTERY_MAX_CHARGE_KW, d, 3.0): _number(0.1, 100, 0.01, "kW"),
            _req(CONF_BATTERY_MAX_DISCHARGE_KW, d, 3.0): _number(0.1, 100, 0.01, "kW"),
            _req(CONF_BATTERY_PHASE, d, BATTERY_PHASE_ALL): _choice(
                [BATTERY_PHASE_ALL, "1", "2", "3"], "battery_phase"
            ),
        }
    )


def battery_modes_schema(d: dict[str, Any], options: list[str]) -> probatio.Schema:
    """Map planner intents to the select's options."""
    fields: dict[Any, Any] = {}
    for key in MODE_KEYS:
        fields[_opt(key, d)] = selector.SelectSelector(
            selector.SelectSelectorConfig(options=options, custom_value=True)
        )
    return probatio.Schema(fields)


def solar_schema(d: dict[str, Any]) -> probatio.Schema:
    """Solar forecast."""
    return probatio.Schema(
        {
            _opt(CONF_SOLAR_FORECAST_SENSORS, d): _entity("sensor", multiple=True),
            _opt(CONF_SOLAR_FORECAST_FIELD, d): _choice(
                ["pv_estimate", "pv_estimate10", "pv_estimate90"], "forecast_field", custom=True
            ),
            _opt(CONF_WEATHER_ENTITY, d): _entity("weather"),
        }
    )


def household_schema(d: dict[str, Any]) -> probatio.Schema:
    """People and modes."""
    return probatio.Schema(
        {
            _opt(CONF_PERSONS, d): _entity("person", multiple=True),
            _opt(CONF_GUESTS_ENTITY, d): _entity(["binary_sensor", "input_boolean"]),
            _opt(CONF_VACATION_ENTITY, d): _entity(["input_boolean", "binary_sensor", "switch"]),
            _opt(CONF_GUEST_MODE_ENTITY, d): _entity(["input_boolean", "binary_sensor", "switch"]),
            _opt(CONF_HOLIDAY_CALENDAR, d): _entity("calendar"),
        }
    )


def validate_prices(hass: HomeAssistant, data: dict[str, Any]) -> dict[str, str]:
    """Check that the price sensor publishes a usable forecast."""
    errors: dict[str, str] = {}
    sensor = data.get(CONF_BUY_PRICE_SENSOR)
    if not sensor or hass.states.get(sensor) is None:
        errors[CONF_BUY_PRICE_SENSOR] = "entity_not_found"
        return errors
    now = floor_slot(dt_util.utcnow())
    series = series_from_entities(hass, [sensor])
    ahead = [i for i in series if i.end > now]
    covered = sum((i.end - max(i.start, now) for i in ahead), timedelta())
    if covered < timedelta(minutes=15 * MIN_PRICE_SLOTS):
        errors[CONF_BUY_PRICE_SENSOR] = "no_price_forecast"
    spot = data.get(CONF_SPOT_PRICE_SENSOR)
    if spot and not series_from_entities(hass, [spot]):
        errors[CONF_SPOT_PRICE_SENSOR] = "no_price_forecast"
    return errors


def select_options(hass: HomeAssistant, entity_id: str | None) -> list[str]:
    """Options of a select entity."""
    state = hass.states.get(entity_id) if entity_id else None
    if state is None:
        return []
    return [str(o) for o in state.attributes.get("options", [])]


# --------------------------------------------------------------------- main flow


class _SetupSteps:
    """Steps shared by the user and reconfigure flows."""

    hass: HomeAssistant
    _data: dict[str, Any]

    async def _finish(self) -> ConfigFlowResult:
        raise NotImplementedError

    def _show(
        self, step_id: str, schema: probatio.Schema, errors: dict[str, str] | None = None
    ) -> ConfigFlowResult:
        raise NotImplementedError

    async def async_step_site(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Grid connection."""
        errors: dict[str, str] = {}
        if user_input is not None:
            phases = int(user_input[CONF_PHASES])
            if len(user_input[CONF_PHASE_CURRENT_SENSORS]) != phases:
                errors[CONF_PHASE_CURRENT_SENSORS] = "phase_count"
            else:
                self._data.update(user_input)
                self._data[CONF_PHASES] = str(phases)
                self._data.pop(CONF_IMPORT_LIMIT_KW, None)
                self._data.update(_clean(user_input))
                return await self.async_step_prices()
        return self._show("site", site_schema(self._data), errors)

    async def async_step_prices(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Price sensors."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = validate_prices(self.hass, user_input)
            if not errors:
                self._data.pop(CONF_SPOT_PRICE_SENSOR, None)
                self._data.update(_clean(user_input))
                return await self.async_step_power()
        return self._show("prices", price_schema(self._data), errors)

    async def async_step_power(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Power sensors."""
        if user_input is not None:
            self._data.pop(CONF_PV_POWER_SENSOR, None)
            self._data.pop(CONF_GRID_POWER_SENSOR, None)
            self._data.update(_clean(user_input))
            return await self.async_step_battery_type()
        return self._show("power", power_schema(self._data))

    async def async_step_battery_type(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Kind of battery control."""
        if user_input is not None:
            self._data.update(user_input)
            if user_input[CONF_BATTERY_TYPE] == BATTERY_MODE_SELECT:
                return await self.async_step_battery()
            return await self.async_step_solar()
        return self._show("battery_type", battery_type_schema(self._data))

    async def async_step_battery(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Battery entities."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input[CONF_BATTERY_MIN_SOC] >= user_input[CONF_BATTERY_MAX_SOC]:
                errors[CONF_BATTERY_MAX_SOC] = "soc_range"
            elif not select_options(self.hass, user_input[CONF_BATTERY_SELECT]):
                errors[CONF_BATTERY_SELECT] = "no_options"
            else:
                for key in BATTERY_OPTIONAL_KEYS:
                    self._data.pop(key, None)
                self._data.update(_clean(user_input))
                return await self.async_step_battery_modes()
        return self._show("battery", battery_schema(self._data), errors)

    async def async_step_battery_modes(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Map intents to the select's options."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if not (user_input.get(CONF_MODE_SELF_USE) or user_input.get(CONF_MODE_GRID_CHARGE)):
                errors["base"] = "need_modes"
            else:
                for key in MODE_KEYS:
                    self._data.pop(key, None)
                self._data.update(_clean(user_input))
                return await self.async_step_solar()
        options = select_options(self.hass, self._data.get(CONF_BATTERY_SELECT))
        return self._show("battery_modes", battery_modes_schema(self._data, options), errors)

    async def async_step_solar(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Solar forecast."""
        if user_input is not None:
            for key in (
                CONF_SOLAR_FORECAST_SENSORS,
                CONF_SOLAR_FORECAST_FIELD,
                CONF_WEATHER_ENTITY,
            ):
                self._data.pop(key, None)
            self._data.update(_clean(user_input))
            return await self.async_step_household()
        return self._show("solar", solar_schema(self._data))

    async def async_step_household(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """People and modes."""
        if user_input is not None:
            for key in (
                CONF_PERSONS,
                CONF_GUESTS_ENTITY,
                CONF_VACATION_ENTITY,
                CONF_GUEST_MODE_ENTITY,
                CONF_HOLIDAY_CALENDAR,
            ):
                self._data.pop(key, None)
            self._data.update(_clean(user_input))
            return await self._finish()
        return self._show("household", household_schema(self._data))


class HepConfigFlow(_SetupSteps, ConfigFlow, domain=DOMAIN):
    """Set up Home Energy Planner."""

    VERSION = 1

    def __init__(self) -> None:
        """Start empty."""
        self._data: dict[str, Any] = {}
        self._reconfigure = False

    def _show(
        self, step_id: str, schema: probatio.Schema, errors: dict[str, str] | None = None
    ) -> ConfigFlowResult:
        return self.async_show_form(step_id=step_id, data_schema=schema, errors=errors or {})

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Start: one planner per Home Assistant."""
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        return await self.async_step_site(user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the setup, for example after swapping hardware."""
        entry = self._get_reconfigure_entry()
        self._data = dict(entry.data)
        self._data.setdefault(CONF_NAME, entry.title)
        self._reconfigure = True
        return await self.async_step_site()

    async def _finish(self) -> ConfigFlowResult:
        title = str(self._data.get(CONF_NAME) or "Home Energy Planner")
        if self._data.get(CONF_BATTERY_TYPE) != BATTERY_MODE_SELECT:
            for key in (
                CONF_BATTERY_SELECT,
                CONF_BATTERY_SOC_SENSOR,
                *BATTERY_OPTIONAL_KEYS,
                *MODE_KEYS,
            ):
                self._data.pop(key, None)
        if self._reconfigure:
            return self.async_update_reload_and_abort(
                self._get_reconfigure_entry(), title=title, data=self._data
            )
        return self.async_create_entry(title=title, data=self._data, options={})

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> HepOptionsFlow:
        """Options."""
        return HepOptionsFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Cars, chargers, phones and away calendars."""
        return {
            SUBENTRY_CHARGER: ChargerSubentryFlow,
            SUBENTRY_CAR: CarSubentryFlow,
            SUBENTRY_NOTIFY: NotifySubentryFlow,
            SUBENTRY_AWAY_CALENDAR: AwayCalendarSubentryFlow,
        }


# --------------------------------------------------------------------- options


class HepOptionsFlow(OptionsFlow):
    """Tuning, grouped in a menu."""

    def _current(self) -> dict[str, Any]:
        return {**DEFAULT_OPTIONS, **self.config_entry.options}

    def _save(self, user_input: dict[str, Any], keys: tuple[str, ...]) -> ConfigFlowResult:
        options = dict(self.config_entry.options)
        for key in keys:
            options.pop(key, None)
        options.update(_clean(user_input))
        return self.async_create_entry(data=options)

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Menu."""
        return self.async_show_menu(
            step_id="init",
            menu_options=["costs", "cars", "trips", "control", "watchdog", "history"],
        )

    async def async_step_costs(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Selling fee and battery wear."""
        keys = (
            CONF_SELL_FEE,
            CONF_BATTERY_PRICE,
            CONF_BATTERY_CYCLES,
            CONF_BATTERY_EOL,
            CONF_WEAR_COST_OVERRIDE,
            CONF_CHARGE_EFFICIENCY,
            CONF_HOUSE_RESERVE,
        )
        if user_input is not None:
            return self._save(user_input, keys)
        d = self._current()
        schema = probatio.Schema(
            {
                _req(CONF_SELL_FEE, d): _number(-10, 10, 0.001),
                _req(CONF_BATTERY_PRICE, d): _number(0, 10_000_000, 1),
                _req(CONF_BATTERY_CYCLES, d): _number(100, 50000, 1),
                _req(CONF_BATTERY_EOL, d): _number(10, 99, 1, "%"),
                _opt(CONF_WEAR_COST_OVERRIDE, d): _number(0, 10, 0.001),
                _req(CONF_CHARGE_EFFICIENCY, d): _number(50, 100, 1, "%"),
                _req(CONF_HOUSE_RESERVE, d): _number(0, 100, 1, "%"),
            }
        )
        return self.async_show_form(step_id="costs", data_schema=schema)

    async def async_step_cars(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Car charging behaviour."""
        keys = (
            CONF_VALUE_CHEAP_START,
            CONF_VALUE_CHEAP_END,
            CONF_VALUE_DAYS,
            CONF_CAR_POLL_MINUTES,
            CONF_UNKNOWN_CAR_ACTION,
            CONF_UNKNOWN_CAR_ENERGY,
            CONF_UNKNOWN_CAR_DEPARTURE,
            CONF_IDENTIFY_MINUTES,
            CONF_CAR_SOLAR,
            CONF_CAR_ARRIVAL,
            CONF_CAR_FAR_KM,
            CONF_CAR_REMINDER,
            CONF_CAR_ONE_STRETCH,
            CONF_PRICE_FORECAST,
            CONF_PRICE_AREA,
        )
        if user_input is not None:
            return self._save(user_input, keys)
        d = self._current()
        d[CONF_PRICE_AREA] = str(d[CONF_PRICE_AREA]).lower()  # accept DK1 and DK2 in capitals
        schema = probatio.Schema(
            {
                _req(CONF_VALUE_CHEAP_START, d): _number(1, 100, 1, "%"),
                _req(CONF_VALUE_CHEAP_END, d): _number(0, 100, 1, "%"),
                _req(CONF_VALUE_DAYS, d): _number(1, 60, 1),
                _req(CONF_CAR_POLL_MINUTES, d): _number(5, 1440, 1, "min"),
                _req(CONF_UNKNOWN_CAR_ACTION, d): _choice(
                    [UNKNOWN_SMART, UNKNOWN_NOW, UNKNOWN_OFF], "unknown_car_action"
                ),
                _req(CONF_UNKNOWN_CAR_ENERGY, d): _number(0, 200, 1, "kWh"),
                _req(CONF_UNKNOWN_CAR_DEPARTURE, d): selector.TimeSelector(),
                _req(CONF_IDENTIFY_MINUTES, d): _number(0, 60, 1, "min"),
                _req(CONF_CAR_SOLAR, d): selector.BooleanSelector(),
                _req(CONF_CAR_ARRIVAL, d): selector.TimeSelector(),
                _req(CONF_CAR_FAR_KM, d): _number(0, 5000, 1, "km"),
                _req(CONF_CAR_REMINDER, d): selector.BooleanSelector(),
                _req(CONF_CAR_ONE_STRETCH, d): selector.BooleanSelector(),
                _req(CONF_PRICE_FORECAST, d): _choice(
                    [PRICE_FORECAST_WEATHER, PRICE_FORECAST_RECENT], "price_forecast"
                ),
                _req(CONF_PRICE_AREA, d): _choice(list(PRICE_AREAS), "price_area"),
            }
        )
        return self.async_show_form(step_id="cars", data_schema=schema)

    async def async_step_trips(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Who trips in the calendars are about, and the return."""
        keys = (CONF_LEADS, CONF_NAME_GROUPS, CONF_RETURN_TIME, CONF_ASK_RETURN_KM)
        errors: dict[str, str] = {}
        d = self._current()
        if user_input is not None:
            names = {}
            for person in self.config_entry.data.get(CONF_PERSONS) or []:
                state = self.hass.states.get(person)
                names[person] = state.name if state else person.partition(".")[2]
            try:
                parse_groups(user_input.get(CONF_NAME_GROUPS) or [], names)
            except ValueError:
                errors[CONF_NAME_GROUPS] = "invalid_group"
                d = {**d, **user_input}
            else:
                return self._save(user_input, keys)
        schema = probatio.Schema(
            {
                _opt(CONF_LEADS, d): _entity("person", multiple=True),
                _opt(CONF_NAME_GROUPS, d): selector.TextSelector(
                    selector.TextSelectorConfig(multiple=True)
                ),
                _req(CONF_RETURN_TIME, d): selector.TimeSelector(),
                _req(CONF_ASK_RETURN_KM, d): _number(0, 5000, 10, "km"),
            }
        )
        return self.async_show_form(step_id="trips", data_schema=schema, errors=errors)

    async def async_step_control(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Who controls the battery, switching limits and horizon."""
        keys = (
            CONF_BATTERY_STRATEGY,
            CONF_OVERRIDE_MIN_GAIN,
            CONF_MIN_SWITCH_MINUTES,
            CONF_HORIZON_HOURS,
        )
        if user_input is not None:
            return self._save(user_input, keys)
        d = self._current()
        schema = probatio.Schema(
            {
                _req(CONF_BATTERY_STRATEGY, d): _choice(
                    [STRATEGY_PLANNER, STRATEGY_BATTERY_LEADS], "battery_strategy"
                ),
                _req(CONF_OVERRIDE_MIN_GAIN, d): _number(0, 1000, 0.5),
                _req(CONF_MIN_SWITCH_MINUTES, d): _number(0, 120, 1, "min"),
                _req(CONF_HORIZON_HOURS, d): _number(6, 72, 1, "h"),
            }
        )
        return self.async_show_form(step_id="control", data_schema=schema)

    async def async_step_watchdog(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Fuse watchdog. Disabling needs an explicit confirmation."""
        keys = (
            CONF_WATCHDOG_ENABLED,
            CONF_WATCHDOG_LIMIT_A,
            CONF_WATCHDOG_READINGS,
            CONF_WATCHDOG_HARD_FACTOR,
            CONF_WATCHDOG_RESUME_A,
            CONF_WATCHDOG_RESUME_MINUTES,
            CONF_WATCHDOG_THROTTLE,
        )
        errors: dict[str, str] = {}
        if user_input is not None:
            confirm = user_input.pop(CONF_CONFIRM, False)
            if not user_input[CONF_WATCHDOG_ENABLED] and not confirm:
                errors[CONF_CONFIRM] = "confirm_required"
            else:
                return self._save(user_input, keys)
        d = self._current()
        schema = probatio.Schema(
            {
                _req(CONF_WATCHDOG_ENABLED, d): selector.BooleanSelector(),
                probatio.Optional(CONF_CONFIRM, default=False): selector.BooleanSelector(),
                _opt(CONF_WATCHDOG_LIMIT_A, d): _number(1, 200, 0.5, "A"),
                _req(CONF_WATCHDOG_READINGS, d): _number(1, 10, 1),
                _req(CONF_WATCHDOG_HARD_FACTOR, d): _number(1, 3, 0.05),
                _opt(CONF_WATCHDOG_RESUME_A, d): _number(1, 200, 0.5, "A"),
                _req(CONF_WATCHDOG_RESUME_MINUTES, d): _number(0, 120, 1, "min"),
                _req(CONF_WATCHDOG_THROTTLE, d): selector.BooleanSelector(),
            }
        )
        return self.async_show_form(step_id="watchdog", data_schema=schema, errors=errors)

    async def async_step_history(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Seed the load profile from long-term statistics."""
        keys = (
            CONF_BOOTSTRAP_SENSORS,
            CONF_BOOTSTRAP_DAYS,
            CONF_BOOTSTRAP_END,
            CONF_BOOTSTRAP_MAX_KW,
        )
        if user_input is not None:
            return self._save(user_input, keys)
        d = self._current()
        schema = probatio.Schema(
            {
                _opt(CONF_BOOTSTRAP_SENSORS, d): _entity("sensor", "power", multiple=True),
                _req(CONF_BOOTSTRAP_DAYS, d): _number(1, 730, 1, "d"),
                _opt(CONF_BOOTSTRAP_END, d): selector.DateSelector(),
                _req(CONF_BOOTSTRAP_MAX_KW, d): _number(0.5, 100, 0.1, "kW"),
            }
        )
        return self.async_show_form(step_id="history", data_schema=schema)


# --------------------------------------------------------------------- subentries


class _SimpleSubentryFlow(ConfigSubentryFlow):
    """Single-form subentry with add and reconfigure."""

    def _schema(self, defaults: dict[str, Any]) -> probatio.Schema:
        raise NotImplementedError

    def _validate(self, user_input: dict[str, Any]) -> dict[str, str]:
        return {}

    def _prepare(self, user_input: dict[str, Any]) -> dict[str, Any]:
        return _clean(user_input)

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Add."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = self._validate(user_input)
            if not errors:
                data = self._prepare(user_input)
                return self.async_create_entry(title=str(data.pop(CONF_NAME)), data=data)
        return self.async_show_form(
            step_id="user", data_schema=self._schema(user_input or {}), errors=errors
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Change."""
        subentry = self._get_reconfigure_subentry()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = self._validate(user_input)
            if not errors:
                data = self._prepare(user_input)
                title = str(data.pop(CONF_NAME))
                return self.async_update_and_abort(
                    self._get_entry(), subentry, title=title, data=data
                )
        defaults = {**subentry.data, CONF_NAME: subentry.title}
        return self.async_show_form(
            step_id="reconfigure", data_schema=self._schema(user_input or defaults), errors=errors
        )


class ChargerSubentryFlow(ConfigSubentryFlow):
    """Add or change a charger; the second step maps its states."""

    def __init__(self) -> None:
        """Start empty."""
        self._data: dict[str, Any] = {}
        self._title = ""

    def _schema(self, d: dict[str, Any]) -> probatio.Schema:
        return probatio.Schema(
            {
                _req(CONF_NAME, d): selector.TextSelector(),
                _req(CONF_CHARGER_SWITCH, d): _entity(["switch", "input_boolean"]),
                _opt(CONF_CHARGER_PLUGGED_SENSOR, d): _entity("binary_sensor", "plug"),
                _opt(CONF_CHARGER_STATE_SENSOR, d): _entity(["sensor", "binary_sensor"]),
                _opt(CONF_CHARGER_POWER_SENSOR, d): _entity("sensor", "power"),
                _req(CONF_CHARGER_PHASES, d, "3"): _choice(["1", "3"], "phases"),
                _req(CONF_CHARGER_MAX_AMPS, d, 16): _number(6, 80, 1, "A"),
                _req(CONF_CHARGER_MIN_AMPS, d, 6): _number(1, 32, 1, "A"),
            }
        )

    def _states_schema(self, d: dict[str, Any]) -> probatio.Schema:
        sensor = self._data.get(CONF_CHARGER_STATE_SENSOR)
        state = self.hass.states.get(sensor) if sensor else None
        options: list[str] = []
        if state is not None:
            options = [str(o) for o in state.attributes.get("options", [])]
            if state.state not in options:
                options.append(state.state)
        config = selector.SelectSelectorConfig(options=options, multiple=True, custom_value=True)
        return probatio.Schema(
            {
                _req(CONF_CHARGER_CONNECTED_STATES, d, []): selector.SelectSelector(config),
                _req(CONF_CHARGER_CHARGING_STATES, d, []): selector.SelectSelector(config),
            }
        )

    async def _first(
        self, user_input: dict[str, Any] | None, step_id: str, defaults: dict[str, Any]
    ) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None and not (
            user_input.get(CONF_CHARGER_PLUGGED_SENSOR) or user_input.get(CONF_CHARGER_STATE_SENSOR)
        ):
            errors["base"] = "need_plug_or_state"
            defaults = user_input
        elif user_input is not None:
            data = _clean(user_input)
            self._title = str(data.pop(CONF_NAME))
            kept = {
                k: v
                for k, v in self._data.items()
                if k in (CONF_CHARGER_CONNECTED_STATES, CONF_CHARGER_CHARGING_STATES)
            }
            self._data = {**data, **kept}
            if data.get(CONF_CHARGER_STATE_SENSOR):
                return await self.async_step_states()
            return await self._done()
        return self.async_show_form(
            step_id=step_id, data_schema=self._schema(defaults), errors=errors
        )

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Charger entities."""
        return await self._first(user_input, "user", {})

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Change a charger."""
        subentry = self._get_reconfigure_subentry()
        if user_input is None:
            self._data = dict(subentry.data)
        return await self._first(
            user_input, "reconfigure", {**subentry.data, CONF_NAME: subentry.title}
        )

    async def async_step_states(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Which states mean connected and charging."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if (
                not user_input[CONF_CHARGER_CONNECTED_STATES]
                and not user_input[CONF_CHARGER_CHARGING_STATES]
            ):
                errors["base"] = "need_states"
            else:
                self._data.update(user_input)
                return await self._done()
        return self.async_show_form(
            step_id="states", data_schema=self._states_schema(self._data), errors=errors
        )

    async def _done(self) -> SubentryFlowResult:
        if self.source == "reconfigure":
            return self.async_update_and_abort(
                self._get_entry(),
                self._get_reconfigure_subentry(),
                title=self._title,
                data=self._data,
            )
        return self.async_create_entry(title=self._title, data=self._data)


class CarSubentryFlow(ConfigSubentryFlow):
    """Add or change a car."""

    def __init__(self) -> None:
        """Start empty."""
        self._kind = CAR_INTEGRATED

    def _chargers(self) -> list[selector.SelectOptionDict]:
        entry = self._get_entry()
        return [
            selector.SelectOptionDict(value=sub.subentry_id, label=sub.title)
            for sub in entry.subentries.values()
            if sub.subentry_type == SUBENTRY_CHARGER
        ]

    def _schema(self, d: dict[str, Any]) -> probatio.Schema:
        fields: dict[Any, Any] = {_req(CONF_NAME, d): selector.TextSelector()}
        if self._kind == CAR_INTEGRATED:
            fields.update(
                {
                    _req(CONF_CAR_SOC_SENSOR, d): _entity("sensor", "battery"),
                    _req(CONF_CAR_PLUGGED_SENSOR, d): _entity("binary_sensor"),
                    _opt(CONF_CAR_TRACKER, d): _entity(["device_tracker", "binary_sensor"]),
                    _opt(CONF_CAR_LIMIT_ENTITY, d): _entity(["number", "input_number", "sensor"]),
                    _opt(CONF_CAR_AMPS_ENTITY, d): _entity(["number", "input_number"]),
                    _opt(CONF_CAR_CHARGE_SWITCH, d): _entity(["switch", "input_boolean"]),
                    _opt(CONF_CAR_UPDATE_BUTTON, d): _entity(["button", "input_button"]),
                    _req(CONF_CAR_DEFAULT_TARGET, d, DEFAULT_CAR_MINIMUM): _number(0, 100, 1, "%"),
                    _req(CONF_CAR_CONSUMPTION, d, DEFAULT_CAR_CONSUMPTION): _number(
                        5, 60, 0.1, "kWh/100 km"
                    ),
                }
            )
        else:
            fields[_req(CONF_CAR_DEFAULT_ENERGY, d, 20)] = _number(0, 200, 1, "kWh")
        fields.update(
            {
                _req(CONF_CAR_CAPACITY_KWH, d, 60): _number(1, 250, 0.1, "kWh"),
                _req(CONF_CAR_EFFICIENCY, d, 90): _number(50, 100, 1, "%"),
                _req(CONF_CAR_DEFAULT_DEPARTURE, d, "07:00:00"): selector.TimeSelector(),
            }
        )
        chargers = self._chargers()
        if chargers:
            fields[_opt(CONF_CAR_CHARGER, d)] = selector.SelectSelector(
                selector.SelectSelectorConfig(options=chargers)
            )
        return probatio.Schema(fields)

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Choose integrated or manual."""
        if user_input is not None:
            self._kind = user_input[CONF_CAR_KIND]
            return await self.async_step_details()
        schema = probatio.Schema(
            {
                probatio.Required(CONF_CAR_KIND, default=CAR_INTEGRATED): _choice(
                    [CAR_INTEGRATED, CAR_MANUAL], "car_kind"
                )
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema)

    async def async_step_details(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Car entities and defaults."""
        if user_input is not None:
            data = _clean(user_input)
            title = str(data.pop(CONF_NAME))
            data[CONF_CAR_KIND] = self._kind
            return self.async_create_entry(title=title, data=data)
        return self.async_show_form(step_id="details", data_schema=self._schema({}))

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Change a car."""
        subentry = self._get_reconfigure_subentry()
        self._kind = str(subentry.data.get(CONF_CAR_KIND, CAR_INTEGRATED))
        if user_input is not None:
            data = _clean(user_input)
            title = str(data.pop(CONF_NAME))
            data[CONF_CAR_KIND] = self._kind
            return self.async_update_and_abort(self._get_entry(), subentry, title=title, data=data)
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self._schema({**subentry.data, CONF_NAME: subentry.title}),
        )


class NotifySubentryFlow(_SimpleSubentryFlow):
    """A phone that gets notifications."""

    def _schema(self, d: dict[str, Any]) -> probatio.Schema:
        return probatio.Schema(
            {
                _req(CONF_NOTIFY_DEVICE, d): selector.DeviceSelector(
                    selector.DeviceSelectorConfig(integration="mobile_app")
                ),
                _req(CONF_NOTIFY_WHEN, d, NOTIFY_ALWAYS): _choice(
                    [NOTIFY_ALWAYS, NOTIFY_HOME], "notify_when"
                ),
                _req(CONF_NOTIFY_PRIORITY, d, False): selector.BooleanSelector(),
            }
        )

    def _target(self, device_id: str) -> tuple[str, str | None, str] | None:
        device = dr.async_get(self.hass).async_get(device_id)
        if device is None:
            return None
        from homeassistant.util import slugify  # noqa: PLC0415

        service = f"mobile_app_{slugify(device.name or '')}"
        if not self.hass.services.has_service("notify", service):
            return None
        tracker = next(
            (
                e.entity_id
                for e in er.async_entries_for_device(er.async_get(self.hass), device_id)
                if e.domain == "device_tracker"
            ),
            None,
        )
        return service, tracker, device.name_by_user or device.name or service

    def _validate(self, user_input: dict[str, Any]) -> dict[str, str]:
        if self._target(user_input[CONF_NOTIFY_DEVICE]) is None:
            return {CONF_NOTIFY_DEVICE: "no_notify_service"}
        return {}

    def _prepare(self, user_input: dict[str, Any]) -> dict[str, Any]:
        target = self._target(user_input[CONF_NOTIFY_DEVICE])
        assert target is not None
        service, tracker, name = target
        data: dict[str, Any] = {
            CONF_NAME: name,
            CONF_NOTIFY_DEVICE: user_input[CONF_NOTIFY_DEVICE],
            CONF_NOTIFY_SERVICE: service,
            CONF_NOTIFY_WHEN: user_input[CONF_NOTIFY_WHEN],
            CONF_NOTIFY_PRIORITY: bool(user_input.get(CONF_NOTIFY_PRIORITY, False)),
        }
        if tracker:
            data["tracker"] = tracker
        return data


class AwayCalendarSubentryFlow(_SimpleSubentryFlow):
    """A calendar whose events hint that some people are away."""

    def _schema(self, d: dict[str, Any]) -> probatio.Schema:
        words = {CONF_KEYWORDS: trip_words(d.get(CONF_KEYWORDS))}
        places = {
            CONF_PLACES: d.get(CONF_PLACES, bool(words[CONF_KEYWORDS]) or CONF_CALENDAR not in d)
        }
        return probatio.Schema(
            {
                _req(CONF_NAME, d): selector.TextSelector(),
                _req(CONF_CALENDAR, d): _entity("calendar"),
                _opt(CONF_PERSONS, d): _entity("person", multiple=True),
                _req(CONF_PLACES, places): selector.BooleanSelector(),
                _opt(CONF_KEYWORDS, words): selector.TextSelector(
                    selector.TextSelectorConfig(multiple=True)
                ),
            }
        )

    def _prepare(self, user_input: dict[str, Any]) -> dict[str, Any]:
        return _clean({**user_input, CONF_KEYWORDS: trip_words(user_input.get(CONF_KEYWORDS))})
