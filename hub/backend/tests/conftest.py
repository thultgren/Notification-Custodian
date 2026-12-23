import asyncio
import contextlib
import time

import httpx
import pytest
import uvicorn

from custodian import engine
from custodian.app import create_app
from custodian.config import Settings
from custodian.sim import SimPhone, SimRelay

PASSWORD = "correct horse battery"


class LiveHub:
    """A real hub on a real port, with a signed-in browser."""

    def __init__(self, data_dir):
        self.settings = Settings(data_dir=data_dir, secret_key="x" * 32)
        self.client = None
        self.relays = []

    async def start(self):
        self.app = create_app(self.settings)
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=0, log_level="warning"))
        self.task = asyncio.create_task(self.server.serve())
        while not self.server.started:
            await asyncio.sleep(0.01)
        self.url = f"http://127.0.0.1:{self.server.servers[0].sockets[0].getsockname()[1]}"
        cookies = self.client.cookies if self.client else None
        headers = self.client.headers if self.client else None
        self.client = httpx.AsyncClient(base_url=self.url, cookies=cookies, headers=headers)

    async def stop(self):
        for relay in self.relays:
            with contextlib.suppress(Exception):
                await relay.stop()
        self.relays.clear()
        await self.client.aclose()
        self.server.should_exit = True
        await self.task

    @property
    def hub(self):
        return self.app.state.hub

    async def setup(self, live=True, **options):
        body = {"username": "me", "password": PASSWORD, "timezone": "America/New_York", **options}
        me = (await self.client.post("/api/setup", json=body)).raise_for_status().json()
        self.client.headers["X-CSRF-Token"] = me["csrf_token"]
        if live:
            await self.call("PATCH", "/settings", json={"global_dry_run": False})

    async def call(self, method, path, **kwargs):
        response = await self.client.request(method, f"/api{path}", **kwargs)
        assert response.is_success, f"{response.status_code} {response.text}"
        return response.json() if response.content else None

    async def pair(self):
        code = (await self.call("POST", "/pairing-codes"))["code"]
        body = {"code": code, "name": "Test relay", "relay_type": "simulated"}
        return (await self.call("POST", "/pair", json=body))["token"]

    async def relay(self, *phones, claim=True, **options):
        relay = SimRelay(self.url, await self.pair(), list(phones), **options)
        await relay.start()
        self.relays.append(relay)
        if claim:
            for phone in phones:
                await self.claim(relay, phone)
        return relay

    async def claim(self, relay, phone):
        relays = await until(lambda: self.call("GET", "/relays"), lambda r: any(x["peers"] for x in r[-1:]))
        phone_id = getattr(phone, "hub_id", None)
        if phone_id is None:
            body = {"name": phone.name, "timezone": str(phone.zone)}
            phone_id = phone.hub_id = (await self.call("POST", "/phones", json=body))["id"]
        link = {"relay_id": relays[-1]["id"], "peer_id": phone.peer_id, "phone_id": phone_id}
        await self.call("PUT", "/phone-links", json=link)
        relay.hub_id = relays[-1]["id"]

        def synced():
            return [
                s for k, s in self.hub.book.sessions.items() if k.relay_id == relay.hub_id and s.snapshot != "running"
            ]

        await until(synced)

    async def alerts(self, count=None):
        if count is None:
            return await self.call("GET", "/alerts")
        return await until(lambda: self.call("GET", "/alerts"), lambda a: len(a) == count)

    async def rule(self, action, conditions=(), **extra):
        match = {"conditions": list(conditions), **extra.pop("match", {})}
        body = {"name": action, "action": action, "match": match, **extra}
        return await self.call("POST", "/rules", json=body)


async def until(get, check=bool, seconds=5.0):
    """Waits for a condition instead of sleeping for a fixed time."""
    deadline = time.monotonic() + seconds
    while True:
        value = get()
        if asyncio.iscoroutine(value):
            value = await value
        if check(value):
            return value
        assert time.monotonic() < deadline, f"Timed out. Last value: {value}"
        await asyncio.sleep(0.02)


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(engine, "ACK_TIMEOUT", 0.2)
    monkeypatch.setattr(engine, "DISMISS_SPACING", 0.0)


@pytest.fixture
async def live(tmp_path, fast):
    hub = LiveHub(tmp_path)
    await hub.start()
    yield hub
    await hub.stop()


@pytest.fixture
def phone():
    return SimPhone()
