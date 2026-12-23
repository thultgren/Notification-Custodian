import asyncio
import json
import shutil
import socket

import aiomqtt
import pytest
from conftest import LiveHub, until

from custodian import mqtt
from custodian.sim import SimAlert


@pytest.fixture
async def broker(tmp_path):
    program = shutil.which("mosquitto") or shutil.which("mosquitto", path="/usr/sbin")
    if not program:
        pytest.skip("needs mosquitto")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    config = tmp_path / "mosquitto.conf"
    config.write_text(f"listener {port} 127.0.0.1\nallow_anonymous true\n")
    process = await asyncio.create_subprocess_exec(program, "-c", str(config), stderr=asyncio.subprocess.DEVNULL)
    yield port
    process.terminate()
    await process.wait()


async def test_mqtt_follows_the_storage_setting(broker, tmp_path, fast, phone, monkeypatch):
    monkeypatch.setattr(mqtt, "RETRY_SECONDS", 0.1)
    live = LiveHub(tmp_path / "hub")
    live.settings.mqtt_url = f"mqtt://127.0.0.1:{broker}"
    await live.start()
    got = []

    async def listen():
        while True:
            try:
                async with aiomqtt.Client("127.0.0.1", broker) as client:
                    await client.subscribe("custodian/#")
                    async for message in client.messages:
                        got.append((str(message.topic), message.payload.decode()))
            except aiomqtt.MqttError:
                await asyncio.sleep(0.05)

    listener = asyncio.create_task(listen())
    try:
        assert (await live.setup()) is None and (await live.call("GET", "/me"))["mqtt_available"]
        await live.relay(phone)
        await phone.add(SimAlert("com.example.open", "Before it was on"))
        await live.alerts(1)
        assert got == []
        for app, storage in (("some", "metadata_only"), ("secret", "none")):
            body = {"scope": "app", "key": f"com.example.{app}", "storage": storage}
            await live.call("PUT", "/privacy", json=body)
        await live.call("PATCH", "/settings", json={"mqtt_enabled": True})
        await until(lambda: ("custodian/me/count", "1") in got)
        for app in ("open", "some", "secret"):
            await phone.add(SimAlert(f"com.example.{app}", f"Title {app}"))
        await until(lambda: ("custodian/me/count", "4") in got)
        events = await until(
            lambda: [json.loads(p) for t, p in got if t == "custodian/me/event"], lambda e: len(e) == 2
        )
        assert {e["app_id"]: e.get("title") for e in events} == {
            "com.example.open": "Title open", "com.example.some": None,
        }  # fmt: skip
        await phone.remove(phone.alerts[1])
        await until(lambda: '"cleared"' in got[-1][1] or '"cleared"' in got[-2][1])
        await live.call("PATCH", "/settings", json={"mqtt_enabled": False})
        await until(lambda: ("custodian/me/count", "") in got)
        assert "Title secret" not in str(got) and "Before" not in str(got)
    finally:
        listener.cancel()
        await live.stop()
