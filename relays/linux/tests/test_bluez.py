"""The BlueZ code against a fake BlueZ on a private D-Bus."""

import asyncio
import shutil
import socket
import time

import pytest
from dbus_fast import BusType, DBusError, PropertyAccess, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.service import ServiceInterface, dbus_method, dbus_property
from fake_phone import Alert, FakePhone

from custodian_relay import ancs, bluez
from custodian_relay.hub import Relay
from custodian_relay.session import Timing, WriteError

pytestmark = pytest.mark.skipif(not shutil.which("dbus-daemon"), reason="needs dbus-daemon")
ADAPTER = "/org/bluez/hci0"
DEVICE = f"{ADAPTER}/dev_AA_BB_CC_DD_EE_FF"


class Adapter(ServiceInterface):
    def __init__(self):
        super().__init__("org.bluez.Adapter1")

    @dbus_property(access=PropertyAccess.READ)
    def Powered(self) -> "b":
        return True


class Advertising(ServiceInterface):
    def __init__(self):
        super().__init__("org.bluez.LEAdvertisingManager1")
        self.registered = []

    @dbus_method()
    def RegisterAdvertisement(self, path: "o", options: "a{sv}"):
        self.registered.append(path)


class Agents(ServiceInterface):
    def __init__(self):
        super().__init__("org.bluez.AgentManager1")

    @dbus_method()
    def RegisterAgent(self, path: "o", capability: "s"): ...

    @dbus_method()
    def RequestDefaultAgent(self, path: "o"): ...


class Device(ServiceInterface):
    def __init__(self, paired=True):
        super().__init__("org.bluez.Device1")
        self.paired, self.connected, self.trusted = paired, True, False

    @dbus_property(access=PropertyAccess.READ)
    def Address(self) -> "s":
        return "AA:BB:CC:DD:EE:FF"

    @dbus_property(access=PropertyAccess.READ)
    def Alias(self) -> "s":
        return "Fake iPhone"

    @dbus_property(access=PropertyAccess.READ)
    def Connected(self) -> "b":
        return self.connected

    @dbus_property(access=PropertyAccess.READ)
    def ServicesResolved(self) -> "b":
        return self.connected

    @dbus_property(access=PropertyAccess.READ)
    def Paired(self) -> "b":
        return self.paired

    @dbus_property()
    def Trusted(self) -> "b":
        return self.trusted

    @Trusted.setter
    def Trusted(self, value: "b"):
        self.trusted = value

    @dbus_method()
    def Pair(self):
        self.paired = True
        self.emit_properties_changed({"Paired": True})

    def set_connected(self, value):
        self.connected = value
        self.emit_properties_changed({"Connected": value, "ServicesResolved": value})


class Characteristic(ServiceInterface):
    def __init__(self, uuid, phone, value=b""):
        super().__init__("org.bluez.GattCharacteristic1")
        self.uuid, self.phone, self.value, self.ours, self.busy = uuid, phone, value, None, 0

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> "s":
        return self.uuid

    @dbus_method()
    def ReadValue(self, options: "a{sv}") -> "ay":
        return self.value

    @dbus_method()
    def WriteValue(self, value: "ay", options: "a{sv}"):
        assert options["type"].value == "request"
        try:
            self.phone.write(bytes(value))
        except WriteError as e:
            raise DBusError("org.bluez.Error.Failed", f"Operation failed with ATT error: 0x{e.code:02x}") from None

    @dbus_method()
    def AcquireNotify(self, options: "a{sv}") -> "hq":
        if self.busy:  # BlueZ does this while it cleans up the last subscription.
            self.busy -= 1
            raise DBusError("org.bluez.Error.NotPermitted", "Notify acquired")
        self.busy = 2
        self.ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        if self.uuid == ancs.NOTIFICATION_SOURCE:
            asyncio.get_running_loop().call_soon(self.phone.start, self.send, self.data.send)
        return [theirs.detach(), 23]

    def send(self, data):
        try:
            self.ours.send(data)
        except OSError:
            pass  # The relay closed its end.


@pytest.fixture
async def world(monkeypatch):
    daemon = await asyncio.create_subprocess_exec(
        "dbus-daemon", "--session", "--nofork", "--print-address", stdout=asyncio.subprocess.PIPE
    )
    address = (await daemon.stdout.readline()).decode().strip()
    monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", address)
    bus = await MessageBus(bus_type=BusType.SYSTEM, negotiate_unix_fd=True).connect()

    class World:
        phone, advertising, device = FakePhone(), Advertising(), Device()

        def connect_phone(self):
            data = Characteristic(ancs.DATA_SOURCE, self.phone)
            source = Characteristic(ancs.NOTIFICATION_SOURCE, self.phone)
            source.data = data
            others = [
                Characteristic(ancs.CONTROL_POINT, self.phone),
                Characteristic(bluez.LOCAL_TIME_INFO, None, b"\xec\4"),
            ]
            for i, c in enumerate([data, source, *others]):
                bus.export(f"{DEVICE}/service0001/char{i:04x}", c)
            bus.export(DEVICE, self.device)

    world = World()
    bus.export(ADAPTER, Adapter())
    bus.export(ADAPTER, world.advertising)
    bus.export("/org/bluez", Agents())
    await bus.request_name("org.bluez")
    yield world
    bus.disconnect()
    daemon.terminate()
    await daemon.wait()


async def until(check, seconds=5):
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "Timed out"
        await asyncio.sleep(0.01)


async def test_serves_a_phone(world):
    relay = Relay("http://127.0.0.1:1", "x", Timing(quiet=0.1, dismiss_spacing=0))
    sent = []

    async def send(message):
        sent.append(message)

    relay.send, relay.socket = send, object()  # As if the hub were connected.
    system = await bluez.Bluez.open()
    task = asyncio.create_task(bluez.serve(system, relay))

    def of(kind):
        return [m for m in sent if kind in (m["type"], m.get("event"), m.get("status"))]

    for i in range(30):
        world.phone.add(Alert("com.example", f"Alert {i}", "x" * 200))
    world.connect_phone()  # The phone appears while the relay runs.
    await until(lambda: of("snapshot.end"))
    peer = of("peer.connected")[0]
    assert (peer["peer_id"], peer["name"], peer["utc_offset_minutes"]) == ("aabbccddeeff", "Fake iPhone", -240)
    assert of("snapshot.end")[0]["complete"] and len(of("added")) == 30
    assert world.advertising.registered == [bluez.Advertisement.PATH]

    first = of("added")[0]
    session = relay.sessions["aabbccddeeff"][0]
    session.dismiss("c1", first["session_id"], first["uid"], "Clear")
    await until(lambda: of("ok") and of("removed"))
    assert world.phone.actions == ["1:Alert 0"]
    # iOS says that this one is gone, and BlueZ passes the error on as text.
    second = of("added")[1]
    world.phone.uids.pop(second["uid"])
    session.dismiss("c2", second["session_id"], second["uid"], "Clear")
    await until(lambda: of("uid_gone"))

    session.resync(immediate=True)
    await until(lambda: len(of("snapshot.end")) == 2)
    assert world.phone.subscriptions == 2

    world.device.set_connected(False)
    await until(lambda: of("peer.disconnected"))
    world.device.set_connected(True)
    await until(lambda: len(of("snapshot.end")) == 3)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    system.bus.disconnect()


async def test_pairs_only_with_a_new_phone(world):
    world.device.paired = False
    system = await bluez.Bluez.open()
    said = []
    task = asyncio.create_task(bluez.add_phone(system, 5, said.append))
    await until(lambda: said)
    world.connect_phone()
    assert await task and world.device.trusted
    system.bus.disconnect()


async def test_leaves_connected_devices_alone(world):
    world.device.paired = False
    world.connect_phone()  # Something unpaired that was connected already.
    system = await bluez.Bluez.open()
    assert not await bluez.add_phone(system, 1.5, lambda _: None)
    assert not world.device.paired
    system.bus.disconnect()


async def test_advertises_for_ancs(world):
    system = await bluez.Bluez.open()
    await bluez.advertise(system)
    ad = system.bus.unique_name
    reader = await bluez.Bluez.open()
    values = (
        await reader.call(
            bluez.Advertisement.PATH, bluez.PROPERTIES, "GetAll", "s", "org.bluez.LEAdvertisement1", name=ad
        )
    )[0]
    assert values["SolicitUUIDs"] == Variant("as", [ancs.SERVICE]) and values["Type"].value == "peripheral"
    system.bus.disconnect()
    reader.bus.disconnect()
