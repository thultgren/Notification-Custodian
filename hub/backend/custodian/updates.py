"""Firmware updates for ESP32 relays. The hub keeps a file in memory only until the relay has it."""

from __future__ import annotations

import asyncio
import hashlib
import re
from dataclasses import dataclass, field

from . import protocol as p
from .db import new_id
from .engine import Hub, RelayConnection

MAX_FIRMWARE_BYTES = 8 * 1024 * 1024
DOWNLOAD_TIMEOUT = 300.0
RESTART_TIMEOUT = 420.0  # A relay that can't reach the hub goes back to its old version after 5 minutes.
APP_MAGIC = bytes.fromhex("3254cdab")  # Marks an ESP-IDF app, but not a bootloader.
MARKER = re.compile(rb"custodian-relay/([\w.-]{1,32})/([\w.+-]{1,32})/")


@dataclass
class Firmware:
    data: bytes
    version: str
    cmd_id: str = field(default_factory=new_id)

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


def read_firmware(data: bytes, board: str) -> Firmware:
    """The board checks the file again. This catches a wrong file early, with a useful message."""
    found = MARKER.search(data)
    if not found:
        raise ValueError("This isn't firmware for a Notification Custodian relay")
    if data[0] != 0xE9 or data[32:36] != APP_MAGIC:
        raise ValueError("Use the update file. The factory file is only for the first installation over USB")
    if found[1].decode() != board:
        raise ValueError(f"This firmware is for {found[1].decode()}, but the relay is {board}")
    return Firmware(data, found[2].decode())


async def install(hub: Hub, connection: RelayConnection, firmware: Firmware) -> None:
    """Runs in the background and reports through hub.updates, which the web app shows."""
    relay_id = connection.relay_id

    def report(state: str, detail: str = "") -> None:
        hub.updates[relay_id] = {"state": state, "detail": detail, "version": firmware.version}
        hub.notify(connection.user_id)

    report("sending")
    hub.firmware[relay_id] = firmware
    command = p.Update(cmd_id=firmware.cmd_id, size=len(firmware.data), sha256=firmware.sha256)
    try:
        ack = await hub.ask(connection, command, DOWNLOAD_TIMEOUT)
    finally:
        hub.firmware.pop(relay_id, None)
    if ack is None:
        return report("failed", "The relay stopped answering")
    if ack.status != p.AckStatus.OK:
        return report("failed", ack.detail or "The relay refused the update")
    report("restarting")
    for _ in range(int(RESTART_TIMEOUT)):
        await asyncio.sleep(1)
        live = hub.relays.get(relay_id)
        if live and live is not connection:
            if live.firmware_version == firmware.version:
                await hub.audit(connection.user_id, "relay_updated", relay_id=relay_id, version=firmware.version)
                return report("done")
            return report("failed", "The new version didn't work, so the relay went back to the old one")
    report("failed", "The relay hasn't come back")
