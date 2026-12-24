"""The controller acting on the plan, notifications and the fuse watchdog."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import Context, HomeAssistant, ServiceCall
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.home_energy_planner.const import (
    CONF_IDENTIFY_MINUTES,
    EVENT_ACTION,
)
from custom_components.home_energy_planner.coordinator import HepCoordinator
from custom_components.home_energy_planner.planner.models import BatteryIntent

from .conftest import (
    AUTOPILOT,
    BATTERY_SELECT,
    CAR_AMPS,
    CAR_PLUGGED,
    CHARGER_SWITCH,
    GUEST_ID,
    MODES,
    set_charger,
    set_phases,
)

ACTION = "mobile_app_notification_action"


def coordinator_of(entry: MockConfigEntry) -> HepCoordinator:
    coordinator: HepCoordinator = entry.runtime_data
    return coordinator


async def refresh(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await coordinator_of(entry).async_refresh()
    await hass.async_block_till_done()


def tags(calls: list[ServiceCall]) -> list[str]:
    return [str(c.data["data"]["tag"]) for c in calls]


async def answer(hass: HomeAssistant, entry: MockConfigEntry, topic: str, choice: str) -> None:
    hass.bus.async_fire(ACTION, {"action": f"HEP|{entry.entry_id[:8]}|{topic}|{choice}"})
    await hass.async_block_till_done()


async def turn(hass: HomeAssistant, entity_id: str, on: bool) -> None:
    await hass.services.async_call(
        entity_id.split(".", maxsplit=1)[0],
        "turn_on" if on else "turn_off",
        {ATTR_ENTITY_ID: entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()


async def plug_in_family_car(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    set_charger(hass, "connected")
    hass.states.async_set(CAR_PLUGGED, "on")
    await hass.async_block_till_done()
    await refresh(hass, entry)


async def test_shadow_mode_changes_nothing(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry()
    await plug_in_family_car(hass, entry)
    await hass.services.async_call(
        "select",
        "select_option",
        {ATTR_ENTITY_ID: "select.family_car_charge_mode", "option": "charge_now"},
        blocking=True,
    )
    await refresh(hass, entry)
    assert hass.states.get(BATTERY_SELECT).state == "Automatic"  # type: ignore[union-attr]
    assert hass.states.get(AUTOPILOT).state == "on"  # type: ignore[union-attr]
    assert hass.states.get(CHARGER_SWITCH).state == "off"  # type: ignore[union-attr]
    action = hass.states.get("sensor.energy_next_action")
    assert action is not None
    assert "Driveway: on" in action.attributes["would_do"]
    assert not notify_calls


async def test_takeover_and_undo(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry()
    events = async_capture_events(hass, EVENT_ACTION)
    await turn(hass, "switch.energy_automatic_control", True)
    await refresh(hass, entry)
    assert hass.states.get(AUTOPILOT).state == "off"  # type: ignore[union-attr]
    mode = hass.states.get(BATTERY_SELECT).state  # type: ignore[union-attr]
    assert mode in MODES
    takeover = [c for c in notify_calls if "takeover" in c.data["data"]["tag"]]
    assert takeover
    assert takeover[0].data["data"]["actions"][0]["title"] == "Undo"
    assert any(e.data["type"] == "battery_takeover" for e in events)

    await answer(hass, entry, "takeover", "revert")
    assert hass.states.get(AUTOPILOT).state == "on"  # type: ignore[union-attr]
    assert hass.states.get(BATTERY_SELECT).state == "Automatic"  # type: ignore[union-attr]
    battery_switch = hass.states.get("switch.energy_battery_automatic_battery_control")
    assert battery_switch is not None
    assert battery_switch.state == "off"
    assert notify_calls[-1].data["message"] == "clear_notification"


async def test_car_recognised_and_charge_now(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    entry = await setup_entry()
    await turn(hass, "switch.energy_automatic_control", True)
    await plug_in_family_car(hass, entry)
    car = hass.states.get("sensor.driveway_car")
    assert car is not None
    assert car.state == "Family car"
    at_charger = hass.states.get("binary_sensor.family_car_at_charger")
    assert at_charger is not None
    assert at_charger.state == "on"
    await hass.services.async_call(
        "select",
        "select_option",
        {ATTR_ENTITY_ID: "select.family_car_charge_mode", "option": "charge_now"},
        blocking=True,
    )
    await refresh(hass, entry)
    assert hass.states.get(CHARGER_SWITCH).state == "on"  # type: ignore[union-attr]

    await hass.services.async_call(
        "select",
        "select_option",
        {ATTR_ENTITY_ID: "select.family_car_charge_mode", "option": "off"},
        blocking=True,
    )
    coordinator_of(entry).chargers["charger1"].last_switch = dt_util.utcnow() - timedelta(minutes=5)
    await refresh(hass, entry)
    assert hass.states.get(CHARGER_SWITCH).state == "off"  # type: ignore[union-attr]

    set_charger(hass, "disconnected")
    hass.states.async_set(CAR_PLUGGED, "off")
    await refresh(hass, entry)
    car = hass.states.get("sensor.driveway_car")
    assert car is not None
    assert car.state == "unknown"


async def test_unknown_car_is_asked_for(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry(options={CONF_IDENTIFY_MINUTES: 0})
    set_charger(hass, "connected")
    await refresh(hass, entry)
    await refresh(hass, entry)
    asks = [c for c in notify_calls if "identify_charger1" in c.data["data"]["tag"]]
    assert asks
    choices = [a["action"].split("|")[-1] for a in asks[-1].data["data"]["actions"]]
    assert GUEST_ID in choices
    assert "charge_now" in choices
    car = hass.states.get("sensor.driveway_car")
    assert car is not None
    assert car.state == "unknown"

    await answer(hass, entry, "identify_charger1", GUEST_ID)
    car = hass.states.get("sensor.driveway_car")
    assert car is not None
    assert car.state == "Guest car"


async def test_manual_override(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry()
    await turn(hass, "switch.energy_automatic_control", True)
    await plug_in_family_car(hass, entry)
    await turn(hass, CHARGER_SWITCH, True)
    override = hass.states.get("binary_sensor.driveway_manual_override")
    assert override is not None
    assert override.state == "on"
    assert any("override_charger1" in t for t in tags(notify_calls))

    await answer(hass, entry, "override_charger1", "auto")
    override = hass.states.get("binary_sensor.driveway_manual_override")
    assert override is not None
    assert override.state == "off"


async def test_own_changes_are_not_overrides(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    entry = await setup_entry()
    coordinator = coordinator_of(entry)
    await plug_in_family_car(hass, entry)
    await hass.services.async_call(
        "input_boolean",
        "turn_on",
        {ATTR_ENTITY_ID: CHARGER_SWITCH},
        blocking=True,
        context=coordinator.contexts.new(),
    )
    await hass.async_block_till_done()
    assert not coordinator.controller.override_active("charger1", dt_util.utcnow())
    assert not coordinator.contexts.is_ours(Context())


async def test_watchdog_throttles_then_stops(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry()
    events = async_capture_events(hass, EVENT_ACTION)
    await plug_in_family_car(hass, entry)
    await turn(hass, CHARGER_SWITCH, True)
    set_charger(hass, "charging")
    await hass.async_block_till_done()

    # Above the limit on two readings: lower the car's current.
    for second, amps in ((3, 30), (6, 30.5)):
        set_phases(hass, amps)
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=second))
        await hass.async_block_till_done()
    car_amps = float(hass.states.get(CAR_AMPS).state)  # type: ignore[union-attr]
    assert car_amps == 9  # 16 A minus 5.5 A over the limit minus 1 A margin
    assert any("alert_fuse" in t for t in tags(notify_calls))
    assert any(e.data["type"] == "watchdog" for e in events)

    # Far above the limit: stop at once.
    set_phases(hass, 40)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=9))
    await hass.async_block_till_done()
    assert hass.states.get(CHARGER_SWITCH).state == "off"  # type: ignore[union-attr]
    await refresh(hass, entry)
    overload = hass.states.get("binary_sensor.energy_fuse_overload")
    assert overload is not None
    assert overload.state == "on"


async def test_watchdog_resumes_after_stop(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry()
    coordinator = coordinator_of(entry)
    await plug_in_family_car(hass, entry)
    await turn(hass, CHARGER_SWITCH, True)
    set_charger(hass, "charging")
    await hass.async_block_till_done()
    controller = coordinator.controller
    start = dt_util.utcnow()
    set_phases(hass, 40)
    await controller.async_check_fuse(start)
    await hass.async_block_till_done()
    assert hass.states.get(CHARGER_SWITCH).state == "off"  # type: ignore[union-attr]
    set_charger(hass, "connected")
    set_phases(hass, 10)
    await controller.async_check_fuse(start + timedelta(minutes=1))
    await controller.async_check_fuse(start + timedelta(minutes=7))
    await hass.async_block_till_done()
    assert not controller.guard.active
    assert notify_calls[-1].data["message"] == "clear_notification"


async def test_watchdog_alerts_without_car(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry()
    controller = coordinator_of(entry).controller
    set_phases(hass, 30)
    now = dt_util.utcnow()
    await controller.async_check_fuse(now)
    await controller.async_check_fuse(now + timedelta(seconds=5))
    await hass.async_block_till_done()
    assert any("alert_fuse_house" in t for t in tags(notify_calls))


async def test_watchdog_disabled_does_nothing(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    entry = await setup_entry(options={"watchdog_enabled": False})
    coordinator = coordinator_of(entry)
    await plug_in_family_car(hass, entry)
    await turn(hass, CHARGER_SWITCH, True)
    set_charger(hass, "charging")
    set_phases(hass, 60)
    await coordinator.controller.async_check_fuse(dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get(CHARGER_SWITCH).state == "on"  # type: ignore[union-attr]


async def test_watchdog_stops_battery_grid_charging_first(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry()
    coordinator = coordinator_of(entry)
    await turn(hass, "switch.energy_automatic_control", True)
    await plug_in_family_car(hass, entry)
    await turn(hass, CHARGER_SWITCH, True)
    set_charger(hass, "charging")
    await hass.services.async_call(
        "input_select",
        "select_option",
        {ATTR_ENTITY_ID: BATTERY_SELECT, "option": "Charge now"},
        blocking=True,
        context=coordinator.contexts.new(),
    )
    await hass.async_block_till_done()
    controller = coordinator.controller
    now = dt_util.utcnow()
    set_phases(hass, 30)
    await controller.async_check_fuse(now)
    await controller.async_check_fuse(now + timedelta(seconds=5))
    await hass.async_block_till_done()
    assert hass.states.get(BATTERY_SELECT).state == "Use battery now"  # type: ignore[union-attr]
    assert hass.states.get(CHARGER_SWITCH).state == "on"  # type: ignore[union-attr]
    assert float(hass.states.get(CAR_AMPS).state) == 16  # type: ignore[union-attr]
    assert controller.battery_held
    assert any("alert_fuse" in t for t in tags(notify_calls))

    # Grid charging stays blocked until the current has been low for a while.
    set_phases(hass, 10)
    await controller.async_check_fuse(now + timedelta(minutes=1))
    await controller.async_check_fuse(now + timedelta(minutes=7))
    assert not controller.battery_held


async def test_ev_smart_charging_conflict(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    registry = er.async_get(hass)
    other = registry.async_get_or_create(
        "switch",
        "ev_smart_charging",
        "abc.switch.smartchargingactivated",
        translation_key="smart_charging_activated",
    )
    hass.states.async_set(other.entity_id, "on")
    entry = await setup_entry()
    await refresh(hass, entry)
    assert not any("conflict" in t for t in tags(notify_calls))  # shadow mode: no warning

    await turn(hass, "switch.energy_automatic_control", True)
    turn_off = async_mock_service(hass, "switch", "turn_off")
    turn_on = async_mock_service(hass, "switch", "turn_on")
    await refresh(hass, entry)
    assert any("alert_conflict" in t for t in tags(notify_calls))
    await answer(hass, entry, "conflict", "turn_off")
    assert turn_off[-1].data[ATTR_ENTITY_ID] == other.entity_id
    undo = notify_calls[-1]
    assert undo.data["data"]["actions"][0]["title"] == "Undo"
    await answer(hass, entry, "conflict", "undo")
    assert turn_on[-1].data[ATTR_ENTITY_ID] == other.entity_id


async def test_manual_battery_change_is_respected(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry()
    coordinator = coordinator_of(entry)
    await turn(hass, "switch.energy_automatic_control", True)
    await refresh(hass, entry)
    planned = hass.states.get(BATTERY_SELECT).state  # type: ignore[union-attr]
    manual = "Sell now" if planned != "Sell now" else "Charge now"
    await hass.services.async_call(
        "input_select",
        "select_option",
        {ATTR_ENTITY_ID: BATTERY_SELECT, "option": manual},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert any("battery_override" in t for t in tags(notify_calls))
    await refresh(hass, entry)
    assert hass.states.get(BATTERY_SELECT).state == manual  # type: ignore[union-attr]
    assert "battery: manual" in coordinator.data.would_do

    await answer(hass, entry, "battery_override", "auto")
    assert coordinator.state.battery_manual_until is None
    await refresh(hass, entry)
    assert hass.states.get(BATTERY_SELECT).state == planned  # type: ignore[union-attr]


async def _planned_charging(hass: HomeAssistant, entry: MockConfigEntry) -> HepCoordinator:
    """Put the planner in control with the battery charging from the grid."""
    coordinator = coordinator_of(entry)
    await turn(hass, "switch.energy_automatic_control", True)
    controller = coordinator.controller
    controller._battery_intent = lambda now: (BatteryIntent.GRID_CHARGE, True)  # type: ignore[method-assign]
    await refresh(hass, entry)
    assert hass.states.get(BATTERY_SELECT).state == "Charge now"  # type: ignore[union-attr]
    return coordinator


async def _battery_reports(
    hass: HomeAssistant, option: str, context: Context | None = None
) -> None:
    """The battery reports a mode without a command from Home Assistant."""
    state = hass.states.get(BATTERY_SELECT)
    assert state is not None
    hass.states.async_set(BATTERY_SELECT, option, state.attributes, context=context or Context())
    await hass.async_block_till_done()


async def test_battery_going_back_to_automatic_by_itself_is_corrected(
    hass: HomeAssistant,
    setup_entry: Callable[..., Any],
    notify_calls: list[ServiceCall],
    freezer: Any,
) -> None:
    entry = await setup_entry()
    coordinator = await _planned_charging(hass, entry)
    freezer.tick(timedelta(hours=2))
    await _battery_reports(hass, "Automatic")
    await refresh(hass, entry)
    assert hass.states.get(BATTERY_SELECT).state == "Charge now"  # type: ignore[union-attr]
    assert coordinator.state.battery_manual_until is None
    assert not any("battery_override" in t for t in tags(notify_calls))


async def test_battery_that_keeps_resetting_gets_its_own_mode_and_an_alert(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry()
    coordinator = await _planned_charging(hass, entry)
    for _ in range(3):
        await _battery_reports(hass, "Automatic")
        await refresh(hass, entry)
        assert hass.states.get(BATTERY_SELECT).state == "Charge now"  # type: ignore[union-attr]
    await _battery_reports(hass, "Automatic")
    await refresh(hass, entry)
    assert hass.states.get(BATTERY_SELECT).state == "Automatic"  # type: ignore[union-attr]
    assert hass.states.get(AUTOPILOT).state == "on"  # type: ignore[union-attr]
    assert "battery: manual" in coordinator.data.would_do
    assert sum("battery_reset" in t for t in tags(notify_calls)) == 1

    await answer(hass, entry, "battery_reset", "auto")
    await refresh(hass, entry)
    assert hass.states.get(BATTERY_SELECT).state == "Charge now"  # type: ignore[union-attr]


async def test_battery_resets_far_apart_do_not_add_up(
    hass: HomeAssistant, setup_entry: Callable[..., Any], freezer: Any
) -> None:
    entry = await setup_entry()
    coordinator = await _planned_charging(hass, entry)
    for _ in range(5):
        freezer.tick(timedelta(minutes=50))
        await _battery_reports(hass, "Automatic")
        await refresh(hass, entry)
        assert hass.states.get(BATTERY_SELECT).state == "Charge now"  # type: ignore[union-attr]
    assert coordinator.state.battery_manual_until is None


async def test_battery_offline_for_a_moment_is_not_a_manual_change(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry()
    coordinator = await _planned_charging(hass, entry)
    for option in ("unavailable", "unknown", "Charge now"):
        await _battery_reports(hass, option)
    await refresh(hass, entry)
    assert coordinator.state.battery_manual_until is None
    assert not any("battery_override" in t for t in tags(notify_calls))

    # Another mode after the outage was chosen by someone.
    for option in ("unavailable", "Sell now"):
        await _battery_reports(hass, option)
    await refresh(hass, entry)
    assert hass.states.get(BATTERY_SELECT).state == "Sell now"  # type: ignore[union-attr]
    assert "battery: manual" in coordinator.data.would_do


async def test_automatic_chosen_by_a_person_is_respected(
    hass: HomeAssistant, setup_entry: Callable[..., Any], notify_calls: list[ServiceCall]
) -> None:
    entry = await setup_entry()
    coordinator = await _planned_charging(hass, entry)
    await _battery_reports(hass, "Automatic", Context(user_id="someone"))
    await refresh(hass, entry)
    assert hass.states.get(BATTERY_SELECT).state == "Automatic"  # type: ignore[union-attr]
    assert "battery: manual" in coordinator.data.would_do
    assert any("battery_override" in t for t in tags(notify_calls))


async def test_fuse_room_lowers_car_current(
    hass: HomeAssistant, setup_entry: Callable[..., Any]
) -> None:
    entry = await setup_entry()
    coordinator = coordinator_of(entry)
    await turn(hass, "switch.energy_automatic_control", True)
    await plug_in_family_car(hass, entry)
    set_charger(hass, "charging")
    await hass.async_block_till_done()
    plan = coordinator.plan
    assert plan is not None
    slot = plan.slot_at(dt_util.utcnow())
    assert slot is not None
    schedule = plan.cars["car1"]
    controller = coordinator.controller
    # The fuse leaves 5 kW in this slot: 5000 / (3 x 230) = 7 A.
    schedule.limited_kw[slot.start] = 5.0
    await controller._async_planned_amps(dt_util.utcnow())
    await hass.async_block_till_done()
    assert float(hass.states.get(CAR_AMPS).state) == 7  # type: ignore[union-attr]

    # Room again: the car's own setting comes back.
    schedule.limited_kw.clear()
    await controller._async_planned_amps(dt_util.utcnow())
    await hass.async_block_till_done()
    assert float(hass.states.get(CAR_AMPS).state) == 16  # type: ignore[union-attr]
