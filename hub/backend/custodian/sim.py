"""A pretend iPhone and relay, for tests and demos without Bluetooth."""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed


@dataclass(eq=False)
class SimAlert:
    app_id: str
    title: str
    message: str = ""
    subtitle: str = ""
    app_name: str = ""
    category: int = 0
    negative_label: str | None = "Clear"
    date: str = ""


@dataclass
class SimPhone:
    peer_id: str = field(default_factory=lambda: secrets.token_hex(6))
    name: str = "Pretend iPhone"
    zone: ZoneInfo = field(default_factory=lambda: ZoneInfo("America/New_York"))
    alerts: list[SimAlert] = field(default_factory=list)
    relays: list[SimRelay] = field(default_factory=list)

    @property
    def utc_offset_minutes(self) -> int:
        offset = datetime.now(self.zone).utcoffset()
        assert offset is not None
        return int(offset.total_seconds() // 60)

    async def add(self, alert: SimAlert, age: timedelta = timedelta()) -> SimAlert:
        alert.date = alert.date or (datetime.now(self.zone) - age).strftime("%Y%m%dT%H%M%S")
        self.alerts.append(alert)
        for relay in self.relays:
            await relay.announce(self, alert, "added")
        return alert

    async def modify(self, alert: SimAlert, **changes: str) -> None:
        for name, value in changes.items():
            setattr(alert, name, value)
        for relay in self.relays:
            await relay.announce(self, alert, "modified")

    async def remove(self, alert: SimAlert) -> None:
        self.alerts.remove(alert)
        for relay in self.relays:
            await relay.announce_removed(self, alert)


@dataclass
class SimSession:
    id: str
    next_uid: int
    uids: dict[int, SimAlert] = field(default_factory=dict)


class SimRelay:
    def __init__(self, hub_url: str, token: str, phones: list[SimPhone], rssi: int = -60) -> None:
        self.url = hub_url.replace("http", "ws", 1).rstrip("/") + "/ws/relay"
        self.token, self.phones, self.rssi = token, phones, rssi
        self.sessions: dict[str, SimSession] = {}
        self.socket: ClientConnection | None = None
        self.dismissals: list[tuple[str, str]] = []
        self.resyncs = 0
        self.refuse_with: str | None = None  # Answer dismissals with this status.
        self.silent = False  # Ignore dismissals.
        self.confirm = True  # Remove the alert after a dismissal.
        self.close_code: int | None = None
        self._reader: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self.socket = await connect(self.url, additional_headers={"Authorization": f"Bearer {self.token}"})
        await self.send(
            type="relay.hello", protocol_version=1, relay_type="simulated", firmware_version="sim",
            max_peers=4, peers=[self._peer(phone) for phone in self.phones],
        )  # fmt: skip
        await self.socket.recv()
        for phone in self.phones:
            phone.relays.append(self)
            await self.snapshot(phone)
        self._reader = asyncio.create_task(self._read())

    async def stop(self) -> None:
        for phone in self.phones:
            if self in phone.relays:
                phone.relays.remove(self)
        self.sessions.clear()
        if self.socket:
            await self.socket.close()
        if self._reader:
            await self._reader

    async def send(self, **message: object) -> None:
        assert self.socket
        await self.socket.send(json.dumps(message))

    def _peer(self, phone: SimPhone) -> dict[str, object]:
        return {
            "peer_id": phone.peer_id, "name": phone.name, "rssi": self.rssi,
            "utc_offset_minutes": phone.utc_offset_minutes,
        }  # fmt: skip

    async def snapshot(self, phone: SimPhone, complete: bool = True) -> None:
        # IDs start somewhere new each time, because ANCS only promises them within a session.
        session = self.sessions[phone.peer_id] = SimSession(secrets.token_hex(8), random.randrange(1, 1 << 30))
        await self.send(type="snapshot.begin", peer_id=phone.peer_id, session_id=session.id)
        for alert in list(phone.alerts):
            await self.announce(phone, alert, "added", pre_existing=True)
        await self.send(type="snapshot.end", peer_id=phone.peer_id, session_id=session.id, complete=complete)

    async def announce(self, phone: SimPhone, alert: SimAlert, event: str, pre_existing: bool = False) -> None:
        session = self.sessions[phone.peer_id]
        uid = next((u for u, a in session.uids.items() if a is alert), None)
        if uid is None:
            uid = session.next_uid
            session.next_uid += 1
            session.uids[uid] = alert
        flags = ["negative_action"] if alert.negative_label else []
        await self.send(
            type="ancs.event", peer_id=phone.peer_id, session_id=session.id, uid=uid, event=event,
            flags=flags + (["pre_existing"] if pre_existing else []), category=alert.category, app_id=alert.app_id,
            app_name=alert.app_name, title=alert.title, subtitle=alert.subtitle, message=alert.message,
            date=alert.date, negative_label=alert.negative_label,
        )  # fmt: skip

    async def announce_removed(self, phone: SimPhone, alert: SimAlert) -> None:
        session = self.sessions[phone.peer_id]
        for uid in [u for u, a in session.uids.items() if a is alert]:
            del session.uids[uid]
            await self.send(type="ancs.event", peer_id=phone.peer_id, session_id=session.id, uid=uid, event="removed")

    async def _read(self) -> None:
        assert self.socket
        try:
            async for raw in self.socket:
                message = json.loads(raw)
                match message["type"]:
                    case "ping":
                        await self.send(type="pong")
                    case "cmd.resync":
                        self.resyncs += 1
                        await self.snapshot(next(p for p in self.phones if p.peer_id == message["peer_id"]))
                    case "cmd.dismiss" if not self.silent:
                        await self._dismiss(message)
        except ConnectionClosed:
            pass
        self.close_code = self.socket.close_code

    async def _dismiss(self, command: dict[str, object]) -> None:
        phone = next(p for p in self.phones if p.peer_id == command["peer_id"])
        session = self.sessions[phone.peer_id]
        alert = session.uids.get(command["uid"])  # type: ignore[arg-type]
        if self.refuse_with:
            status = self.refuse_with
        elif command["session_id"] != session.id:
            status = "stale_session"
        elif alert is None:
            status = "uid_gone"
        elif alert.negative_label != command["expected_label"]:
            status = "label_not_allowed"
        else:
            status = "ok"
        await self.send(type="cmd.ack", cmd_id=command["cmd_id"], status=status)
        if status == "ok" and alert:
            self.dismissals.append((alert.app_id, alert.title))
            if self.confirm:
                await phone.remove(alert)


DEMO = [
    SimAlert("com.fitnow.loseit", "Time to log dinner", "Don't forget to log your dinner!", app_name="Lose It!"),
    SimAlert("com.espn.ScoreCenter", "Final: Bills 31, Jets 17", "See the box score", app_name="ESPN", category=7),
    SimAlert("com.cnn.iphone", "Breaking news", "Senate passes budget bill", app_name="CNN", category=7),
    SimAlert("com.apple.MobileSMS", "Sam", "Are we still on for 7?", app_name="Messages", category=4),
    SimAlert("com.google.Authenticator", "Your code is 123456", app_name="Authenticator"),
    SimAlert("com.apple.mobilephone", "Mom", "Missed call", app_name="Phone", category=2),
]


async def demo(hub_url: str, code: str) -> None:
    async with httpx.AsyncClient(base_url=hub_url) as client:
        answer = await client.post(
            "/api/pair", json={"code": code, "name": "Simulated relay", "relay_type": "simulated"}
        )
        if answer.is_error:
            raise SystemExit(f"Pairing failed: {answer.json()['detail']}")
    phone = SimPhone()
    for i, alert in enumerate(DEMO):
        await phone.add(alert, age=timedelta(minutes=7 * i))
    relay = SimRelay(hub_url, answer.json()["token"], [phone])
    await relay.start()
    print("Connected. Open Relays in the hub to claim the pretend iPhone. Press Ctrl+C to stop.")
    count = 0
    while relay._reader and not relay._reader.done():
        await asyncio.sleep(15)
        await relay.send(type="ping")
        if len(phone.alerts) < 20:
            count += 1
            source = DEMO[count % len(DEMO)]
            await phone.add(
                SimAlert(
                    source.app_id, source.title, f"{source.message} (#{count})", app_name=source.app_name,
                    category=source.category,
                )
            )  # fmt: skip
    print(f"The hub closed the connection ({relay.close_code}).")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("code", help="A pairing code from the hub's Relays page")
    parser.add_argument("--hub", default="http://127.0.0.1:8080")
    args = parser.parse_args()
    try:
        asyncio.run(demo(args.hub, args.code))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
