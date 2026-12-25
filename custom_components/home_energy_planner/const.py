"""Constants for Home Energy Planner."""

from __future__ import annotations

from typing import Final

from homeassistant.const import Platform

DOMAIN: Final = "home_energy_planner"
STORAGE_VERSION: Final = 1

PLATFORMS: Final = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.DATETIME,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TIME,
]

# Subentry types
SUBENTRY_CAR: Final = "car"
SUBENTRY_CHARGER: Final = "charger"
SUBENTRY_NOTIFY: Final = "notify_target"
SUBENTRY_AWAY_CALENDAR: Final = "away_calendar"

# Site
CONF_PHASES: Final = "phases"
CONF_FUSE_A: Final = "fuse_a"
CONF_VOLTAGE: Final = "voltage"
CONF_PHASE_CURRENT_SENSORS: Final = "phase_current_sensors"
CONF_IMPORT_LIMIT_KW: Final = "import_limit_kw"

# Prices
CONF_BUY_PRICE_SENSOR: Final = "buy_price_sensor"
CONF_SPOT_PRICE_SENSOR: Final = "spot_price_sensor"

# Power
CONF_LOAD_POWER_SENSOR: Final = "load_power_sensor"
CONF_PV_POWER_SENSOR: Final = "pv_power_sensor"
CONF_GRID_POWER_SENSOR: Final = "grid_power_sensor"
CONF_LOAD_INCLUDES_CARS: Final = "load_includes_cars"
CONF_BOOTSTRAP_SENSORS: Final = "bootstrap_sensors"
CONF_BOOTSTRAP_DAYS: Final = "bootstrap_days"
CONF_BOOTSTRAP_END: Final = "bootstrap_end"
CONF_BOOTSTRAP_MAX_KW: Final = "bootstrap_max_kw"

# Battery
CONF_BATTERY_TYPE: Final = "battery_type"
BATTERY_NONE: Final = "none"
BATTERY_MODE_SELECT: Final = "mode_select"
CONF_BATTERY_SELECT: Final = "battery_select"
CONF_BATTERY_SOC_SENSOR: Final = "battery_soc_sensor"
CONF_BATTERY_CONTROLLER_SWITCH: Final = "battery_controller_switch"
CONF_BATTERY_STATUS_SENSOR: Final = "battery_status_sensor"
CONF_BATTERY_BUSY_STATES: Final = "battery_busy_states"
CONF_BATTERY_CAPACITY_KWH: Final = "battery_capacity_kwh"
CONF_BATTERY_MIN_SOC: Final = "battery_min_soc"
CONF_BATTERY_MAX_SOC: Final = "battery_max_soc"
CONF_BATTERY_MAX_CHARGE_KW: Final = "battery_max_charge_kw"
CONF_BATTERY_MAX_DISCHARGE_KW: Final = "battery_max_discharge_kw"
CONF_BATTERY_PHASE: Final = "battery_phase"
BATTERY_PHASE_ALL: Final = "all"
CONF_MODE_AUTO: Final = "mode_auto"
CONF_MODE_SELF_USE: Final = "mode_self_use"
CONF_MODE_GRID_CHARGE: Final = "mode_grid_charge"
CONF_MODE_EXPORT: Final = "mode_export"
CONF_MODE_IDLE: Final = "mode_idle"
MODE_KEYS: Final = (
    CONF_MODE_AUTO,
    CONF_MODE_SELF_USE,
    CONF_MODE_GRID_CHARGE,
    CONF_MODE_EXPORT,
    CONF_MODE_IDLE,
)

# Solar
CONF_SOLAR_FORECAST_SENSORS: Final = "solar_forecast_sensors"
CONF_SOLAR_FORECAST_FIELD: Final = "solar_forecast_field"
CONF_WEATHER_ENTITY: Final = "weather_entity"

# Household
CONF_PERSONS: Final = "persons"
CONF_GUESTS_ENTITY: Final = "guests_entity"
CONF_VACATION_ENTITY: Final = "vacation_entity"
CONF_GUEST_MODE_ENTITY: Final = "guest_mode_entity"
CONF_HOLIDAY_CALENDAR: Final = "holiday_calendar"
CONF_PLACES: Final = "places"
CONF_CALENDAR: Final = "calendar"
CONF_KEYWORDS: Final = "keywords"

# Car subentry
CONF_CAR_KIND: Final = "kind"
CAR_INTEGRATED: Final = "integrated"
CAR_MANUAL: Final = "manual"
CONF_CAR_SOC_SENSOR: Final = "soc_sensor"
CONF_CAR_PLUGGED_SENSOR: Final = "plugged_sensor"
CONF_CAR_TRACKER: Final = "tracker"
CONF_CAR_LIMIT_ENTITY: Final = "limit_entity"
CONF_CAR_AMPS_ENTITY: Final = "amps_entity"
CONF_CAR_UPDATE_BUTTON: Final = "update_button"
CONF_CAR_CHARGE_SWITCH: Final = "charge_switch"
CONF_CAR_CAPACITY_KWH: Final = "capacity_kwh"
CONF_CAR_EFFICIENCY: Final = "efficiency"
CONF_CAR_DEFAULT_TARGET: Final = "default_target"
CONF_CAR_DEFAULT_ENERGY: Final = "default_energy_kwh"
CONF_CAR_DEFAULT_DEPARTURE: Final = "default_departure"
CONF_CAR_CHARGER: Final = "charger"
CONF_CAR_CONSUMPTION: Final = "consumption_kwh_100km"
DEFAULT_CAR_CONSUMPTION: Final = 18.0
DEFAULT_CAR_MINIMUM: Final = 50

# Charger subentry
CONF_CHARGER_SWITCH: Final = "switch"
CONF_CHARGER_STATE_SENSOR: Final = "state_sensor"
CONF_CHARGER_PLUGGED_SENSOR: Final = "plugged_sensor"
CONF_CHARGER_CONNECTED_STATES: Final = "connected_states"
CONF_CHARGER_CHARGING_STATES: Final = "charging_states"
CONF_CHARGER_POWER_SENSOR: Final = "power_sensor"
CONF_CHARGER_PHASES: Final = "phases"
CONF_CHARGER_MAX_AMPS: Final = "max_amps"
CONF_CHARGER_MIN_AMPS: Final = "min_amps"

# Notify subentry
CONF_NOTIFY_DEVICE: Final = "device_id"
CONF_NOTIFY_SERVICE: Final = "service"
CONF_NOTIFY_WHEN: Final = "when"
CONF_NOTIFY_PRIORITY: Final = "priority"
NOTIFY_ALWAYS: Final = "always"
NOTIFY_HOME: Final = "home"

# Options
CONF_SELL_FEE: Final = "sell_fee"
CONF_BATTERY_PRICE: Final = "battery_price"
CONF_BATTERY_CYCLES: Final = "battery_cycles"
CONF_BATTERY_EOL: Final = "battery_end_of_life"
CONF_WEAR_COST_OVERRIDE: Final = "wear_cost_override"
CONF_CHARGE_EFFICIENCY: Final = "battery_charge_efficiency"
CONF_VALUE_CHEAP_START: Final = "value_cheap_start"
CONF_VALUE_CHEAP_END: Final = "value_cheap_end"
CONF_VALUE_DAYS: Final = "value_days"
CONF_WATCHDOG_ENABLED: Final = "watchdog_enabled"
CONF_WATCHDOG_LIMIT_A: Final = "watchdog_limit_a"
CONF_WATCHDOG_READINGS: Final = "watchdog_readings"
CONF_WATCHDOG_HARD_FACTOR: Final = "watchdog_hard_factor"
CONF_WATCHDOG_RESUME_A: Final = "watchdog_resume_a"
CONF_WATCHDOG_RESUME_MINUTES: Final = "watchdog_resume_minutes"
CONF_WATCHDOG_THROTTLE: Final = "watchdog_throttle"
CONF_MIN_SWITCH_MINUTES: Final = "min_switch_minutes"
CONF_CAR_POLL_MINUTES: Final = "car_poll_minutes"
CONF_UNKNOWN_CAR_ACTION: Final = "unknown_car_action"
CONF_UNKNOWN_CAR_ENERGY: Final = "unknown_car_energy_kwh"
CONF_UNKNOWN_CAR_DEPARTURE: Final = "unknown_car_departure"
CONF_IDENTIFY_MINUTES: Final = "identify_minutes"
CONF_HORIZON_HOURS: Final = "horizon_hours"
CONF_CAR_SOLAR: Final = "car_solar"
CONF_HOUSE_RESERVE: Final = "house_reserve"
CONF_CAR_ARRIVAL: Final = "car_arrival"
CONF_CAR_FAR_KM: Final = "car_far_km"
CONF_CAR_REMINDER: Final = "car_reminder"
CONF_LEADS: Final = "leads"
CONF_NAME_GROUPS: Final = "name_groups"
CONF_RETURN_TIME: Final = "return_time"
CONF_ASK_RETURN_KM: Final = "ask_return_km"
CONF_CAR_ONE_STRETCH: Final = "car_one_stretch"
CONF_PRICE_FORECAST: Final = "price_forecast"
CONF_PRICE_AREA: Final = "price_area"
PRICE_FORECAST_WEATHER: Final = "weather"
PRICE_FORECAST_RECENT: Final = "recent"
PRICE_AREA_NONE: Final = "none"
PRICE_AREAS: Final = (PRICE_AREA_NONE, "dk1", "dk2")

UNKNOWN_SMART: Final = "smart"
UNKNOWN_NOW: Final = "charge_now"
UNKNOWN_OFF: Final = "off"
UNKNOWN_HOURS_PREFIX: Final = "hours_"
"""Choice prefix: charge an unknown car for this many hours in the cheapest slots."""
UNKNOWN_HOURS_CHOICES: Final = (2, 5)


def unknown_hours(choice: str) -> float | None:
    """Hours of cheap charging chosen for an unknown car, if the choice is one."""
    if not choice.startswith(UNKNOWN_HOURS_PREFIX):
        return None
    try:
        hours = float(choice.removeprefix(UNKNOWN_HOURS_PREFIX))
    except ValueError:
        return None
    return hours if 0 < hours <= 24 else None


# How the battery is controlled
CONF_BATTERY_STRATEGY: Final = "battery_strategy"
STRATEGY_BATTERY_LEADS: Final = "battery_leads"
"""The battery's own controller decides; the planner overrides when its knowledge pays."""
STRATEGY_PLANNER: Final = "planner"
"""The planner decides in every slot; the battery's own mode stands in for a missing hold mode."""
CONF_OVERRIDE_MIN_GAIN: Final = "override_min_gain"

DEFAULT_OPTIONS: Final[dict[str, object]] = {
    CONF_SELL_FEE: 0.015,
    CONF_BATTERY_PRICE: 0.0,
    CONF_BATTERY_CYCLES: 6000,
    CONF_BATTERY_EOL: 70,
    CONF_CHARGE_EFFICIENCY: 90,
    CONF_VALUE_CHEAP_START: 30,
    CONF_VALUE_CHEAP_END: 5,
    CONF_VALUE_DAYS: 3,
    CONF_WATCHDOG_ENABLED: True,
    CONF_WATCHDOG_READINGS: 2,
    CONF_WATCHDOG_HARD_FACTOR: 1.4,
    CONF_WATCHDOG_RESUME_MINUTES: 5,
    CONF_WATCHDOG_THROTTLE: True,
    CONF_MIN_SWITCH_MINUTES: 15,
    CONF_CAR_POLL_MINUTES: 60,
    CONF_UNKNOWN_CAR_ACTION: UNKNOWN_SMART,
    CONF_UNKNOWN_CAR_ENERGY: 20,
    CONF_UNKNOWN_CAR_DEPARTURE: "07:00:00",
    CONF_IDENTIFY_MINUTES: 2,
    CONF_HORIZON_HOURS: 48,
    CONF_CAR_SOLAR: False,
    CONF_HOUSE_RESERVE: 0,
    CONF_CAR_ARRIVAL: "17:00:00",
    CONF_CAR_FAR_KM: 150,
    CONF_CAR_REMINDER: True,
    CONF_RETURN_TIME: "07:00:00",
    CONF_ASK_RETURN_KM: 250,
    CONF_CAR_ONE_STRETCH: True,
    CONF_PRICE_FORECAST: PRICE_FORECAST_WEATHER,
    CONF_PRICE_AREA: PRICE_AREA_NONE,
    CONF_BOOTSTRAP_DAYS: 90,
    CONF_BOOTSTRAP_MAX_KW: 6.0,
    CONF_BATTERY_STRATEGY: STRATEGY_PLANNER,
    CONF_OVERRIDE_MIN_GAIN: 0.5,
}

# Car charge modes
MODE_SMART: Final = "smart"
MODE_NOW: Final = "charge_now"
MODE_OFF: Final = "off"
MODE_MANUAL: Final = "manual"
CAR_MODES: Final = [MODE_SMART, MODE_NOW, MODE_OFF, MODE_MANUAL]

# Parts that can be paused
PART_BATTERY: Final = "battery"
PART_ALL: Final = "all"

# Events and notification ids
EVENT_ACTION: Final = f"{DOMAIN}_action"
ACTION_PREFIX: Final = "HEP"
MIN_DWELL_SECONDS: Final = 120
TICK_SECONDS: Final = 60
VERIFY_SECONDS: Final = 90
