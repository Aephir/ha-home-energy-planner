"""Actionable phone notifications.

* Every notification has a tag per topic, so a newer one replaces the older.
* Warnings and errors use their own tags, separate from ordinary ones.
* When someone answers on one phone, the same tag is cleared on every other
  phone, so nobody acts on an outdated question.
* Alerts (the fuse watchdog, for example) always go to the priority phones,
  or to every phone when none is marked as priority.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import logging

from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .const import ACTION_PREFIX, NOTIFY_HOME
from .inputs import is_on

_LOGGER = logging.getLogger(__name__)

ACTION_EVENT = "mobile_app_notification_action"
REPLY = "reply"
"""A button that asks for typed text. The handler gets ``reply:<text>``."""

type ActionHandler = Callable[[str, str], Awaitable[None]]
"""Called with (topic, choice)."""


@dataclass(frozen=True, slots=True)
class NotifyTarget:
    """One phone."""

    service: str
    """Notify service name without the domain, e.g. ``mobile_app_pixel``."""

    tracker: str | None
    when: str
    priority: bool = False
    """Gets every alert, always. When any phone has priority, only those get alerts."""


class Notifier:
    """Sends, replaces and clears notifications."""

    def __init__(self, hass: HomeAssistant, entry_key: str) -> None:
        self.hass = hass
        self.entry_key = entry_key
        self.targets: list[NotifyTarget] = []
        self._handlers: dict[str, ActionHandler] = {}
        self.active: set[str] = set()
        """Tags currently shown on phones (kept across restarts by the coordinator)."""
        self.on_change: Callable[[], None] | None = None
        self._unsub: CALLBACK_TYPE | None = None

    def tag(self, topic: str, alert: bool = False) -> str:
        """Notification tag for a topic."""
        kind = "alert" if alert else "info"
        return f"hep_{self.entry_key}_{kind}_{topic}"

    def action_id(self, topic: str, choice: str) -> str:
        """Action identifier sent with a button."""
        return f"{ACTION_PREFIX}|{self.entry_key}|{topic}|{choice}"

    @callback
    def async_start(self) -> None:
        """Listen for button presses."""
        self._unsub = self.hass.bus.async_listen(ACTION_EVENT, self._handle_event)

    @callback
    def async_stop(self) -> None:
        """Stop listening."""
        if self._unsub:
            self._unsub()
            self._unsub = None

    def register(self, prefix: str, handler: ActionHandler) -> None:
        """Handle answers for topics starting with ``prefix``."""
        self._handlers[prefix] = handler

    def _recipients(self, alert: bool) -> list[NotifyTarget]:
        """Phones for a notification.

        Alerts go to the priority phones, or to every phone when none has
        priority, regardless of where the phone is. Routine notifications go to
        every phone, except "only when home" phones that are away.
        """
        if alert:
            priority = [target for target in self.targets if target.priority]
            return priority or list(self.targets)
        return [
            target
            for target in self.targets
            if not (
                target.when == NOTIFY_HOME
                and target.tracker
                and is_on(self.hass, target.tracker) is False
            )
        ]

    async def _call(self, target: NotifyTarget, data: dict[str, object]) -> None:
        try:
            await self.hass.services.async_call("notify", target.service, data, blocking=True)
        except HomeAssistantError as err:
            _LOGGER.warning("Notification to %s failed: %s", target.service, err)

    async def async_send(
        self,
        topic: str,
        title: str,
        message: str,
        actions: list[tuple[str, str]] | None = None,
        alert: bool = False,
    ) -> None:
        """Send (or replace) the notification for a topic."""
        tag = self.tag(topic, alert)
        payload: dict[str, object] = {"tag": tag}
        if actions:
            payload["actions"] = [
                {
                    "action": self.action_id(topic, choice),
                    "title": label,
                    **({"behavior": "textInput"} if choice == REPLY else {}),
                }
                for choice, label in actions
            ]
        if alert:
            payload["group"] = f"hep_{self.entry_key}_alerts"
            payload["push"] = {"interruption-level": "time-sensitive"}  # iOS
            payload["priority"] = "high"  # Android
            payload["ttl"] = 0
        self._mark(tag, True)
        await asyncio.gather(
            *(
                self._call(target, {"title": title, "message": message, "data": payload})
                for target in self._recipients(alert)
            )
        )

    def _mark(self, tag: str, shown: bool) -> None:
        if shown == (tag in self.active):
            return
        if shown:
            self.active.add(tag)
        else:
            self.active.discard(tag)
        if self.on_change is not None:
            self.on_change()

    async def async_clear(self, topic: str, alert: bool = False) -> None:
        """Remove a topic's notification from every phone."""
        tag = self.tag(topic, alert)
        if tag not in self.active:
            return
        self._mark(tag, False)
        await asyncio.gather(
            *(
                self._call(target, {"message": "clear_notification", "data": {"tag": tag}})
                for target in self.targets
            )
        )

    async def _handle_event(self, event: Event) -> None:
        action = str(event.data.get("action", ""))
        parts = action.split("|")
        if len(parts) != 4 or parts[0] != ACTION_PREFIX or parts[1] != self.entry_key:
            return
        topic, choice = parts[2], parts[3]
        if choice == REPLY:
            choice = f"{REPLY}:{event.data.get('reply_text') or ''}"
        await self.async_clear(topic)
        for prefix, handler in self._handlers.items():
            if topic.startswith(prefix):
                await handler(topic, choice)
                return
