import asyncio
import time
from datetime import UTC, datetime

import pytest
from fake_phone import Alert, FakeLink, FakePhone

from custodian_relay import ancs, hub
from custodian_relay.session import Session, Timing, WriteError

FAST = Timing(
    quiet=0.05, snapshot_limit=5, fetch_timeout=0.1, resync_interval=0.4, retry_after_failure=60, dismiss_spacing=0
)


class Rig:
    def __init__(self) -> None:
        self.phone, self.sent = FakePhone(), []
        self.task = None

    def start(self, timing: Timing = FAST) -> None:
        async def send(message: dict) -> None:
            self.sent.append(message)

        self.session = Session(FakeLink(self.phone), send, timing)
        self.task = asyncio.create_task(self.session.run())

    def of(self, kind: str) -> list[dict]:
        return [m for m in self.sent if kind in (m["type"], m.get("event"))]

    async def wait(self, kind: str, count: int = 1) -> list[dict]:
        end = time.monotonic() + 5
        while len(self.of(kind)) < count:
            assert time.monotonic() < end and not self.task.done(), f"No {kind} #{count}"
            await asyncio.sleep(0.005)
        return self.of(kind)


@pytest.fixture
async def rig():
    rig = Rig()
    yield rig
    if rig.task:
        rig.task.cancel()
        await asyncio.gather(rig.task, return_exceptions=True)


async def test_snapshot_in_order(rig):
    for i in range(20):
        rig.phone.add(Alert("com.example", f"Alert {i}", "x" * 300))
    rig.start()
    end = (await rig.wait("snapshot.end"))[0]
    assert end["complete"] and rig.sent[0]["type"] == "snapshot.begin" and rig.sent[-1] is end
    alerts = rig.of("added")
    assert [a["title"] for a in alerts] == [f"Alert {i}" for i in range(20)]
    assert {a["session_id"] for a in alerts} == {end["session_id"]}
    assert alerts[0]["app_name"] == "App com.example" and alerts[0]["flags"] == ["pre_existing", "negative_action"]


async def test_live_changes(rig):
    rig.start()
    await rig.wait("snapshot.end")
    alert = rig.phone.add(Alert("com.espn", "3rd quarter"))
    await rig.wait("added")
    rig.phone.repeat(alert)
    rig.phone.change(alert, "Final")
    assert (await rig.wait("modified"))[0]["title"] == "Final"
    rig.phone.remove(alert)
    await rig.wait("removed")
    assert len(rig.of("added")) == 1


async def test_dismisses_only_what_was_asked_for(rig):
    rig.phone.add(Alert("com.example", "Go"))
    rig.phone.add(Alert("com.apple.mobilephone", "Mom", label="Decline", category=1))
    rig.phone.add(Alert("com.example", "Stay"))
    rig.phone.add(Alert("com.example", "No action", label=""))
    rig.start()
    session = (await rig.wait("snapshot.end"))[0]["session_id"]
    go, call, stay, plain = (a["uid"] for a in rig.of("added"))
    rig.session.dismiss("1", "old", stay, "Clear")
    rig.session.dismiss("2", session, stay + 500, "Clear")
    rig.session.dismiss("3", session, stay, "Delete")
    rig.session.dismiss("4", session, call, "Decline")
    rig.session.dismiss("5", session, plain, "")
    rig.session.dismiss("6", session, go, "Clear")
    acks = await rig.wait("cmd.ack", 6)
    refused = ["label_not_allowed"] * 3
    assert [a["status"] for a in acks] == ["stale_session", "uid_gone", *refused, "ok"]
    assert rig.phone.actions == ["1:Go"]


@pytest.mark.parametrize(("code", "status"), [(0xA2, "uid_gone"), (0xA3, "error"), (None, "peer_disconnected")])
async def test_failed_dismissals(rig, code, status):
    def fail(command: bytes) -> bool:
        if command[0] == 2:
            raise WriteError(code)
        return False

    rig.phone.add(Alert("com.example", "Go"))
    rig.phone.intercept = fail
    rig.start()
    session = (await rig.wait("snapshot.end"))[0]["session_id"]
    rig.session.dismiss("c", session, rig.of("added")[0]["uid"], "Clear")
    assert (await rig.wait("cmd.ack"))[0]["status"] == status


async def test_unreadable_alert_makes_the_snapshot_incomplete(rig):
    rig.phone.add(Alert("com.example", "Lost"))
    rig.phone.add(Alert("com.example", "Fine"))
    requests = []

    def ignore(command: bytes) -> bool:
        lost = command[0] == 0 and command[1:5] == min(rig.phone.uids).to_bytes(4, "little")
        requests.extend([1] * lost)
        return lost

    rig.phone.intercept = ignore
    rig.start()
    assert not (await rig.wait("snapshot.end"))[0]["complete"]
    assert len(requests) == 3 and [a["title"] for a in rig.of("added")] == ["Fine"]


async def test_resync_is_limited_unless_immediate(rig):
    rig.start()
    await rig.wait("snapshot.end")
    for _ in range(5):
        rig.session.resync(immediate=False)
    await asyncio.sleep(0.1)
    assert rig.phone.subscriptions == 1
    await rig.wait("snapshot.end", 2)
    rig.session.resync(immediate=True)
    ends = await rig.wait("snapshot.end", 3)
    assert rig.phone.subscriptions == 3 and len({e["session_id"] for e in ends}) == 3


def test_fragments_and_text():
    ids = ancs.attributes_for(ancs.NEGATIVE)
    answer = b"\0\1\2\3\4" + b"".join(bytes([i, 2, 0]) + b"o%d" % i for i in ids)
    for size in range(1, len(answer) + 1):
        assembler = ancs.Assembler.for_alert(0x04030201, ids)
        results = [assembler.append(answer[at : at + size]) for at in range(0, len(answer), size)]
        assert results[-1][7] == b"o7" and not any(results[:-1])
    for uid, data in ((5, answer), (0x04030201, answer + b"\0")):
        with pytest.raises(ancs.BadAnswer):
            ancs.Assembler.for_alert(uid, ids).append(data)
    assert ancs.text(b"a" * 126 + "🍜".encode()[:2], 128) == "a" * 126


def test_utc_offset():
    now = datetime(2028, 3, 1, 1, 15, 3, tzinfo=UTC)
    local = bytes([0xEC, 0x07, 2, 29, 20, 15, 3])
    assert ancs.utc_offset(bytes([22, 0]), b"", now) == 330
    assert ancs.utc_offset(bytes([256 - 20, 4]), b"", now) == -240
    assert ancs.utc_offset(bytes([128, 0]), local, now) == -300
    assert ancs.utc_offset(b"", bytes(7), now) is None


def test_addresses():
    assert hub.parse_address(" 192.168.1.5:8080/ ") == "http://192.168.1.5:8080"
    for bad in ("", "ftp://x", "http://", "http://x:99999", "http://user@x"):
        with pytest.raises(hub.HubError):
            hub.parse_address(bad)
    hub.require_safe("http://100.101.1.2")
    with pytest.raises(hub.HubError):
        hub.require_safe("http://8.8.8.8")
    assert not hub.is_private("172.32.0.1") and hub.is_private("fe80::1%eth0")
