"""Each relay's real code against the real hub. Only the Bluetooth layer is fake."""

import asyncio
import shutil
from datetime import timedelta
from pathlib import Path

import pytest
from conftest import until

RELAYS = Path(__file__).parents[3] / "relays"


def windows(_):
    project = RELAYS / "windows/tests/Relay.EndToEnd"
    build = [["dotnet", "build", str(project), "-v", "quiet", "--nologo"]]
    return "dotnet", build, ["dotnet", str(project / "bin/Debug/net10.0/Relay.EndToEnd.dll")]


def esp32(folder):
    source = RELAYS / "esp32/test_host"
    build = [["cmake", "-S", str(source), "-B", str(folder)], ["cmake", "--build", str(folder), "-j4"]]
    return "cmake", build, [str(folder / "relay_with_hub")]


def linux(_):
    source = RELAYS / "linux"
    run = ["uv", "run", "--quiet", "--project", str(source)]
    return "uv", [[*run, "true"]], [*run, "python", str(source / "tests/relay_with_hub.py")]


class Relay:
    def __init__(self, process):
        self.process, self.lines = process, []
        self.reader = asyncio.create_task(self._read())

    async def _read(self):
        async for line in self.process.stdout:
            self.lines.append(line.decode().strip())

    def tell(self, *parts):
        self.process.stdin.write(("|".join(parts) + "\n").encode())

    async def stop(self):
        if self.process.returncode is None:
            self.process.stdin.close()
            await asyncio.wait_for(self.process.wait(), 10)
        await self.reader


@pytest.fixture(params=[windows, esp32, linux], ids=lambda p: p.__name__)
async def relay(live, request, tmp_path):
    tool, build, command = request.param(tmp_path / "build")
    if not shutil.which(tool):
        pytest.skip(f"needs {tool}")
    for step in build:
        process = await asyncio.create_subprocess_exec(*step, stdout=asyncio.subprocess.PIPE)
        output, _ = await process.communicate()
        assert process.returncode == 0, output.decode()
    await live.setup(history_enabled=True)
    code = (await live.call("POST", "/pairing-codes"))["code"]
    process = await asyncio.create_subprocess_exec(
        *command, live.url, code, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE
    )
    relay = Relay(process)
    relay.type = request.param.__name__
    yield relay
    await relay.stop()


async def test_relay_with_the_hub(live, relay, monkeypatch):
    monkeypatch.setattr("custodian.alerts.ABSENCE_GRACE", timedelta())
    long_text = "Ünïcode 🍜 " * 100
    relay.tell("add", "com.fitnow.loseit", "Log dinner", long_text, "Clear", "0")
    relay.tell("add", "com.apple.mobilephone", "Mom", "", "Decline", "1")
    peers = (await until(lambda: live.call("GET", "/relays"), lambda r: r and r[0]["peers"], 15))[0]
    assert peers["relay_type"] == relay.type and peers["peers"][0]["name"] == "Fake iPhone"
    assert await live.alerts() == []  # Nobody has claimed this phone.

    body = {"name": "Mine", "timezone": "UTC"}
    phone_id = (await live.call("POST", "/phones", json=body))["id"]
    link = {"relay_id": peers["id"], "peer_id": "aabbccddeeff", "phone_id": phone_id}
    await live.call("PUT", "/phone-links", json=link)
    by_app = {a["app_id"]: a for a in await live.alerts(2)}
    dinner = by_app["com.fitnow.loseit"]
    assert dinner["app_name"] == "App com.fitnow.loseit"
    assert long_text.startswith(dinner["message"]) and 500 < len(dinner["message"].encode()) <= 512

    # A rule dismisses one alert and leaves the call alone.
    await live.rule("dismiss_now")
    assert [a["app_id"] for a in await live.alerts(1)] == ["com.apple.mobilephone"]
    relay.tell("actions")
    await until(lambda: "actions 1:Log dinner" in relay.lines)

    # The phone leaves, an alert is cleared, one arrives, and the phone comes back.
    relay.tell("leave")
    await until(live.alerts, lambda a: not a[0]["reachable"])
    relay.tell("clear", "Mom")
    relay.tell("add", "com.example.mail", "New mail", "", "Delete", "6")
    relay.tell("return")
    await until(live.alerts, lambda a: [x["title"] for x in a] == ["New mail"])

    # A revoked relay stops for good.
    await live.call("DELETE", f"/relays/{peers['id']}")
    await until(lambda: any("Pair it again" in line for line in relay.lines))
