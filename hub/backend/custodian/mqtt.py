"""Publishes alerts to an MQTT broker, for people who turn it on. The hub takes no commands from MQTT."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import aiomqtt

from .alerts import Alert
from .privacy import Effective
from .providers import host_is_private

log = logging.getLogger("custodian")
RETRY_SECONDS = 30


class Publisher:
    def __init__(self, url: str, prefix: str) -> None:
        self.url, self.prefix = url, prefix
        # If the broker is away for long, the oldest messages are lost. Text never waits on disk.
        self._queue: asyncio.Queue[tuple[str, str, bool]] = asyncio.Queue(maxsize=500)
        self._counts: dict[str, int | None] = {}

    def _put(self, username: str, name: str, payload: str, retain: bool = False) -> None:
        if self._queue.full():
            self._queue.get_nowait()
        self._queue.put_nowait((f"{self.prefix}/{quote(username, safe='')}/{name}", payload, retain))

    def alert(self, username: str, phone: str, alert: Alert, privacy: Effective, event: str) -> None:
        if privacy.storage == "none":
            return
        body: dict[str, Any] = {
            "event": event, "id": alert.id, "phone": phone, "app_id": alert.app_id, "app_name": alert.app_name,
            "category": alert.category, "created_at": alert.created_at.isoformat(),
        }  # fmt: skip
        if event == "cleared":
            body["resolution"] = alert.resolution
        elif privacy.storage == "full":
            body |= {"title": alert.title, "subtitle": alert.subtitle, "message": alert.message}
        self._put(username, "event", json.dumps(body, ensure_ascii=False))

    def count(self, username: str, count: int | None) -> None:
        """None removes the saved count, for someone who turned MQTT off."""
        if count is None and username not in self._counts:
            return
        if self._counts.get(username) != count:
            self._counts[username] = count
            self._put(username, "count", "" if count is None else str(count), retain=True)

    async def run(self) -> None:
        parts = urlsplit(self.url)
        secure = parts.scheme == "mqtts"
        while True:
            try:
                if not secure and not await host_is_private(self.url):
                    raise ConnectionError("Use mqtts:// for a broker that isn't on your own network")
                async with aiomqtt.Client(
                    parts.hostname or "", parts.port or (8883 if secure else 1883),
                    username=unquote(parts.username) if parts.username else None,
                    password=unquote(parts.password) if parts.password else None,
                    tls_params=aiomqtt.TLSParameters() if secure else None,
                ) as client:  # fmt: skip
                    log.info("Connected to the MQTT broker")
                    while True:
                        topic, payload, retain = await self._queue.get()
                        await client.publish(topic, payload, qos=1, retain=retain)
            except (aiomqtt.MqttError, OSError) as e:
                log.warning("MQTT: %s. Trying again in %d seconds", e, RETRY_SECONDS)
            await asyncio.sleep(RETRY_SECONDS)
