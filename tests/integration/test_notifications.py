"""Who gets which notification."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import async_mock_service

from custom_components.home_energy_planner.notifications import Notifier, NotifyTarget


async def test_alerts_go_to_priority_phones(hass: HomeAssistant) -> None:
    owner = async_mock_service(hass, "notify", "mobile_app_owner")
    other = async_mock_service(hass, "notify", "mobile_app_other")
    hass.states.async_set("device_tracker.other", "not_home")
    notifier = Notifier(hass, "abcd1234")
    notifier.targets = [
        NotifyTarget("mobile_app_owner", None, "always", priority=True),
        NotifyTarget("mobile_app_other", "device_tracker.other", "home"),
    ]
    await notifier.async_send("fuse", "Car charging stopped", "…", alert=True)
    assert len(owner) == 1
    assert other == []

    hass.states.async_set("device_tracker.other", "home")
    await notifier.async_send("plan", "Plan ready", "…")
    assert len(owner) == 2
    assert len(other) == 1


async def test_alerts_go_everywhere_without_priority(hass: HomeAssistant) -> None:
    calls = async_mock_service(hass, "notify", "mobile_app_away")
    hass.states.async_set("device_tracker.away", "not_home")
    notifier = Notifier(hass, "abcd1234")
    notifier.targets = [NotifyTarget("mobile_app_away", "device_tracker.away", "home")]
    await notifier.async_send("plan", "Plan ready", "…")
    assert calls == []
    await notifier.async_send("fuse", "Car charging stopped", "…", alert=True)
    assert len(calls) == 1
