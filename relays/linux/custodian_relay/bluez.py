"""iPhones over BlueZ, through D-Bus."""

import asyncio
import logging
import os
import re
import socket
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from dbus_fast import BusType, DBusError, Message, MessageType, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.constants import PropertyAccess
from dbus_fast.service import ServiceInterface, dbus_method, dbus_property

from . import ancs
from .hub import Relay
from .session import WriteError

log = logging.getLogger("custodian.relay")
BLUEZ = "org.bluez"
ADAPTER, DEVICE = "org.bluez.Adapter1", "org.bluez.Device1"
SERVICE, CHARACTERISTIC = "org.bluez.GattService1", "org.bluez.GattCharacteristic1"
PROPERTIES, MANAGER = "org.freedesktop.DBus.Properties", "org.freedesktop.DBus.ObjectManager"
CURRENT_TIME, LOCAL_TIME_INFO = (f"0000{i}-0000-1000-8000-00805f9b34fb" for i in ("2a2b", "2a0f"))
ATT_ERROR = re.compile(r"ATT error: 0x([0-9a-fA-F]{2})")


class Bluez:
    """A connection to BlueZ, with a copy of its objects that stays up to date."""

    def __init__(self, bus: MessageBus) -> None:
        self.bus = bus
        self.objects: dict[str, dict[str, dict[str, Any]]] = {}
        self.changed = asyncio.Event()
        self.last_fds: list[int] = []  # Sent with the latest reply.

    @classmethod
    async def open(cls) -> "Bluez":
        self = cls(await MessageBus(bus_type=BusType.SYSTEM, negotiate_unix_fd=True).connect())
        self.bus.add_message_handler(self._on_message)
        for rule in (
            f"type='signal',sender='{BLUEZ}',interface='{MANAGER}'",
            f"type='signal',sender='{BLUEZ}',interface='{PROPERTIES}',member='PropertiesChanged'",
        ):
            await self.call(
                "/org/freedesktop/DBus", "org.freedesktop.DBus", "AddMatch", "s", rule, name="org.freedesktop.DBus"
            )
        found = (await self.call("/", MANAGER, "GetManagedObjects"))[0]
        for path, interfaces in found.items():
            self._add(path, interfaces)
        return self

    async def call(
        self, path: str, interface: str, member: str, signature: str = "", *body: Any, name: str = BLUEZ
    ) -> list[Any]:
        message = Message(
            destination=name, path=path, interface=interface, member=member, signature=signature, body=list(body)
        )
        reply = await self.bus.call(message)
        if reply is None or reply.message_type == MessageType.ERROR:
            text = str(reply.body[0]) if reply and reply.body else ""
            raise DBusError(reply.error_name if reply else "org.bluez.Error.Failed", text)
        self.last_fds = reply.unix_fds
        return reply.body

    def _add(self, path: str, interfaces: dict[str, dict[str, Variant]]) -> None:
        known = self.objects.setdefault(path, {})
        for name, values in interfaces.items():
            known[name] = {key: value.value for key, value in values.items()}

    def _on_message(self, message: Message) -> None:
        if message.message_type != MessageType.SIGNAL:
            return
        if message.member == "InterfacesAdded":
            self._add(*message.body)
        elif message.member == "InterfacesRemoved":
            path, names = message.body
            for name in names:
                self.objects.get(path, {}).pop(name, None)
        elif message.member == "PropertiesChanged" and message.path in self.objects:
            interface, values, _ = message.body
            known = self.objects[message.path].setdefault(interface, {})
            known.update({key: value.value for key, value in values.items()})
        else:
            return
        self.changed.set()

    def get(self, path: str, interface: str) -> dict[str, Any]:
        return self.objects.get(path, {}).get(interface, {})

    def all(self, interface: str, under: str = "/") -> dict[str, dict[str, Any]]:
        prefix = under.rstrip("/") + "/"
        return {p: i[interface] for p, i in self.objects.items() if interface in i and p.startswith(prefix)}

    def adapter(self) -> str:
        found = sorted(self.all(ADAPTER))
        if not found:
            raise RuntimeError("No Bluetooth adapter was found")
        return found[0]


class BluezLink:
    """ANCS on one connected iPhone."""

    def __init__(self, bluez: Bluez, device: str) -> None:
        self.bluez, self.device = bluez, device
        info = bluez.get(device, DEVICE)
        self.peer_id = info["Address"].replace(":", "").lower()
        self.name = info.get("Alias") or info.get("Name") or "iPhone"
        self.rssi = info.get("RSSI")
        self.sockets: list[socket.socket] = []

    def _path(self, uuid: str) -> str | None:
        return next((p for p, c in self.bluez.all(CHARACTERISTIC, self.device).items() if c["UUID"] == uuid), None)

    @property
    def ready(self) -> bool:
        info = self.bluez.get(self.device, DEVICE)
        connected = all(info.get(key) for key in ("Connected", "Paired", "ServicesResolved"))
        needed = (ancs.NOTIFICATION_SOURCE, ancs.DATA_SOURCE, ancs.CONTROL_POINT)
        return connected and all(self._path(uuid) for uuid in needed)

    async def _listen(self, uuid: str, callback: Callable[[bytes], None]) -> None:
        """Opens a socket that carries one notification per packet.

        The other way, StartNotify, reports values as property changes. BlueZ may join those,
        which would lose alerts.
        """
        path = self._path(uuid)
        if path is None:
            raise WriteError
        for attempt in range(20):
            try:
                await self.bluez.call(path, CHARACTERISTIC, "AcquireNotify", "a{sv}", {})
                break
            except DBusError as e:
                # Straight after closing the old socket, BlueZ may still be cleaning it up.
                if attempt == 19 or not e.type.endswith(("NotPermitted", "InProgress")):
                    raise
                await asyncio.sleep(0.1)
        sock = socket.socket(fileno=self.bluez.last_fds[0])
        sock.setblocking(False)
        self.sockets.append(sock)
        loop = asyncio.get_running_loop()

        def read() -> None:
            try:
                data = sock.recv(1024)
            except BlockingIOError:
                return
            except OSError:
                data = b""
            if data:
                callback(data)
            else:
                loop.remove_reader(sock)  # The phone left. The device's properties say so too.

        loop.add_reader(sock, read)

    async def subscribe(self, on_source: Callable[[bytes], None], on_data: Callable[[bytes], None]) -> None:
        await self.unsubscribe()
        await self._listen(ancs.DATA_SOURCE, on_data)
        await self._listen(ancs.NOTIFICATION_SOURCE, on_source)

    async def unsubscribe(self) -> None:
        """Closing the sockets makes BlueZ unsubscribe."""
        for sock in self.sockets:
            asyncio.get_running_loop().remove_reader(sock)
            sock.close()
        waiting = bool(self.sockets)
        self.sockets.clear()
        paths = [self._path(uuid) for uuid in (ancs.NOTIFICATION_SOURCE, ancs.DATA_SOURCE)]
        for _ in range(20):
            if not waiting or not any(p and self.bluez.get(p, CHARACTERISTIC).get("NotifyAcquired") for p in paths):
                break
            await asyncio.sleep(0.05)

    async def write(self, command: bytes) -> None:
        path = self._path(ancs.CONTROL_POINT)
        if path is None:
            raise WriteError
        try:
            options = {"type": Variant("s", "request")}
            await self.bluez.call(path, CHARACTERISTIC, "WriteValue", "aya{sv}", command, options)
        except DBusError as e:
            found = ATT_ERROR.search(e.text)
            raise WriteError(int(found[1], 16) if found else None) from None

    async def _read(self, uuid: str) -> bytes:
        path = self._path(uuid)
        if path is None:
            return b""
        try:
            return bytes((await self.bluez.call(path, CHARACTERISTIC, "ReadValue", "a{sv}", {}))[0])
        except DBusError:
            return b""

    async def utc_offset(self) -> int | None:
        info, clock = await self._read(LOCAL_TIME_INFO), await self._read(CURRENT_TIME)
        return ancs.utc_offset(info, clock, datetime.now(UTC))


class Advertisement(ServiceInterface):
    """Asks for ANCS, which is how an iPhone finds this computer and reconnects to it."""

    PATH = "/org/custodian/advertisement"

    def __init__(self, name: str) -> None:
        super().__init__("org.bluez.LEAdvertisement1")
        self.local_name = name  # `name` is the interface's own name.

    @dbus_method()
    def Release(self) -> None: ...

    @dbus_property(access=PropertyAccess.READ)
    def Type(self) -> "s":
        return "peripheral"

    @dbus_property(access=PropertyAccess.READ)
    def SolicitUUIDs(self) -> "as":
        return [ancs.SERVICE]

    @dbus_property(access=PropertyAccess.READ)
    def LocalName(self) -> "s":
        return self.local_name

    @dbus_property(access=PropertyAccess.READ)
    def Discoverable(self) -> "b":
        return True


class Agent(ServiceInterface):
    """Accepts pairing while `add-phone` runs. The user confirms it on the iPhone."""

    PATH = "/org/custodian/agent"

    def __init__(self, show: Callable[[str], None]) -> None:
        super().__init__("org.bluez.Agent1")
        self.show = show

    @dbus_method()
    def Release(self) -> None: ...

    @dbus_method()
    def RequestConfirmation(self, device: "o", passkey: "u") -> None:
        self.show(f"Check that the iPhone shows {passkey:06d}, then choose Pair on it.")

    @dbus_method()
    def RequestAuthorization(self, device: "o") -> None: ...

    @dbus_method()
    def AuthorizeService(self, device: "o", uuid: "s") -> None: ...

    @dbus_method()
    def Cancel(self) -> None: ...


async def advertise(bluez: Bluez) -> None:
    advertisement = Advertisement(socket.gethostname()[:20])
    bluez.bus.export(Advertisement.PATH, advertisement)
    await bluez.call(
        bluez.adapter(), "org.bluez.LEAdvertisingManager1", "RegisterAdvertisement", "oa{sv}", Advertisement.PATH, {}
    )


async def serve(bluez: Bluez, relay: Relay) -> None:
    """Serves every paired iPhone whenever it is connected."""
    serving: dict[str, asyncio.Task[None]] = {}
    not_before: dict[str, float] = {}
    clock = asyncio.get_running_loop().time
    try:
        await advertise(bluez)
    except DBusError as e:
        log.warning("Can't advertise (%s). Phones may not reconnect by themselves.", e.type)
    try:
        while True:
            bluez.changed.clear()
            for path in set(bluez.all(DEVICE)) | set(serving):
                task = serving.get(path)
                ready = bool(bluez.get(path, DEVICE)) and BluezLink(bluez, path).ready
                if task and task.done():
                    del serving[path]
                    not_before[path] = clock() + 10  # It stopped working. Give it a moment.
                elif task and not ready:
                    log.info("Phone disconnected")
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    del serving[path]
                elif not task and ready and clock() >= not_before.get(path, 0):
                    log.info("Phone connected")
                    serving[path] = asyncio.create_task(relay.serve_phone(BluezLink(bluez, path)))
            try:
                await asyncio.wait_for(bluez.changed.wait(), 5)
            except TimeoutError:
                pass
            if not bluez.bus.connected:
                raise ConnectionError("D-Bus closed the connection")
    finally:
        for task in serving.values():
            task.cancel()
        await asyncio.gather(*serving.values(), return_exceptions=True)


async def add_phone(bluez: Bluez, seconds: float, show: Callable[[str], None]) -> bool:
    """Waits for a new iPhone to connect, and pairs with it."""
    bluez.bus.export(Agent.PATH, Agent(show))
    await bluez.call("/org/bluez", "org.bluez.AgentManager1", "RegisterAgent", "os", Agent.PATH, "DisplayYesNo")
    await bluez.call("/org/bluez", "org.bluez.AgentManager1", "RequestDefaultAgent", "o", Agent.PATH)
    try:
        await advertise(bluez)
    except DBusError:
        pass  # The running service may be using the adapter's only advertisement already.
    before = {p for p, d in bluez.all(DEVICE).items() if d.get("Paired")}
    connected = {p for p, d in bluez.all(DEVICE).items() if d.get("Connected")}
    show(f"On the iPhone, open Settings > Bluetooth and choose {socket.gethostname()[:20]}.")
    deadline = asyncio.get_running_loop().time() + seconds
    tried: set[str] = set()
    while asyncio.get_running_loop().time() < deadline:
        bluez.changed.clear()
        for path, info in bluez.all(DEVICE).items():
            if info.get("Paired") and path not in before:
                await bluez.call(path, PROPERTIES, "Set", "ssv", DEVICE, "Trusted", Variant("b", True))
                return True
            # Only pair with something that connected to us just now.
            if info.get("Connected") and not info.get("Paired") and path not in connected | tried:
                tried.add(path)
                try:
                    await bluez.call(path, DEVICE, "Pair")
                except DBusError as e:
                    if not e.type.endswith(("AlreadyExists", "InProgress")):
                        show(f"Pairing failed ({e.type.rpartition('.')[2]}). Try again.")
                        tried.discard(path)
                        await asyncio.sleep(1)
        try:
            await asyncio.wait_for(bluez.changed.wait(), 1)
        except TimeoutError:
            pass
    return False


def le_only(config: str = "/etc/bluetooth/main.conf") -> bool:
    try:
        with open(os.path.realpath(config)) as f:
            return any(re.match(r"\s*ControllerMode\s*=\s*le\s*$", line) for line in f)
    except OSError:
        return False
