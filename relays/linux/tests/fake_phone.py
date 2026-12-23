"""Speaks ANCS at the byte level, like an iPhone, and answers in small pieces."""

import asyncio
import random
import struct
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from custodian_relay.session import WriteError


@dataclass(eq=False)
class Alert:
    app: str
    title: str
    message: str = ""
    label: str = "Clear"
    category: int = 0
    date: str = field(default_factory=lambda: datetime.now().strftime("%Y%m%dT%H%M%S"))


class FakePhone:
    def __init__(self, mtu: int = 20) -> None:
        self.mtu = mtu
        self.alerts: list[Alert] = []
        self.uids: dict[int, Alert] = {}
        self.actions: list[str] = []
        self.subscriptions = 0
        self.source: Callable[[bytes], None] | None = None
        self.data: Callable[[bytes], None] | None = None
        self.intercept: Callable[[bytes], bool] | None = None  # Raise WriteError, or return True for no answer.

    def add(self, alert: Alert) -> Alert:
        self.alerts.append(alert)
        if self.source:
            self._announce(alert, 0)
        return alert

    def change(self, alert: Alert, title: str) -> None:
        alert.title = title
        self._send(1, alert, 0)

    def repeat(self, alert: Alert) -> None:
        self._send(0, alert, 4)

    def remove(self, alert: Alert) -> None:
        self.alerts.remove(alert)
        if alert in self.uids.values():
            self.uids.pop(self._send(2, alert, 0))

    def _announce(self, alert: Alert, flags: int) -> None:
        self.uids[self.next_uid] = alert
        self.next_uid += 1
        self._send(0, alert, flags)

    def _send(self, kind: int, alert: Alert, flags: int) -> int:
        uid = next(u for u, a in self.uids.items() if a is alert)
        if self.source:
            self.source(struct.pack("<BBBBI", kind, flags | (16 if alert.label else 0), alert.category, 1, uid))
        return uid

    def start(self, source: Callable[[bytes], None], data: Callable[[bytes], None]) -> None:
        self.subscriptions += 1
        self.source, self.data, self.uids = source, data, {}
        self.next_uid = random.randrange(2**31)  # UIDs only mean something within a session.
        for alert in self.alerts:
            self._announce(alert, 4)

    def stop(self) -> None:
        self.source = self.data = None

    def write(self, command: bytes) -> None:
        if self.intercept and self.intercept(command):
            return
        if command[0] == 1:
            name = b"App " + command[1:-2]
            return self._answer(command[:-1] + struct.pack("<BH", 0, len(name)) + name)
        uid = struct.unpack_from("<I", command, 1)[0]
        if uid not in self.uids:
            raise WriteError(0xA2)
        alert = self.uids[uid]
        if command[0] == 2:
            self.actions.append(f"{command[5]}:{alert.title}")
            return self.remove(alert)
        out, at = command[:5], 5
        values = {0: alert.app, 1: alert.title, 3: alert.message, 5: alert.date, 7: alert.label}
        while at < len(command):
            i, limit = command[at], 65535
            at += 1
            if i in (1, 2, 3):
                limit = struct.unpack_from("<H", command, at)[0]
                at += 2
            value = values.get(i, "").encode()[:limit]
            out += struct.pack("<BH", i, len(value)) + value
        self._answer(out)

    def _answer(self, data: bytes) -> None:
        for at in range(0, len(data), self.mtu):
            asyncio.get_running_loop().call_soon(lambda part=data[at : at + self.mtu]: self.data and self.data(part))


class FakeLink:
    """Connects a Session straight to a FakePhone, without BlueZ."""

    peer_id, name, rssi = "aabbccddeeff", "Fake iPhone", -50

    def __init__(self, phone: FakePhone) -> None:
        self.phone = phone

    async def subscribe(self, on_source: Callable[[bytes], None], on_data: Callable[[bytes], None]) -> None:
        self.phone.start(on_source, on_data)

    async def unsubscribe(self) -> None:
        self.phone.stop()

    async def write(self, command: bytes) -> None:
        self.phone.write(command)
        await asyncio.sleep(0)

    async def utc_offset(self) -> int | None:
        return round(datetime.now().astimezone().utcoffset().total_seconds() / 60)
