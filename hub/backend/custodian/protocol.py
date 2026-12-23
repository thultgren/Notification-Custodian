"""Relay protocol v1. protocol/PROTOCOL_V1.md explains it; the JSON Schemas are generated from here."""

from __future__ import annotations

import json
from enum import IntEnum, StrEnum
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

PROTOCOL_VERSION = 1
HEARTBEAT_SECONDS = 20
OFFLINE_SECONDS = 60
MAX_MESSAGE_BYTES = 64 * 1024


class CloseCode(IntEnum):
    BAD_MESSAGE = 4400
    BAD_TOKEN = 4401
    INSECURE = 4403
    REPLACED = 4409
    UNSUPPORTED_VERSION = 4426


class Category(IntEnum):
    OTHER = 0
    INCOMING_CALL = 1
    MISSED_CALL = 2
    VOICEMAIL = 3
    SOCIAL = 4
    SCHEDULE = 5
    EMAIL = 6
    NEWS = 7
    HEALTH = 8
    BUSINESS = 9
    LOCATION = 10
    ENTERTAINMENT = 11


class Flag(StrEnum):
    SILENT = "silent"
    IMPORTANT = "important"
    PRE_EXISTING = "pre_existing"
    POSITIVE_ACTION = "positive_action"
    NEGATIVE_ACTION = "negative_action"


Id = Annotated[str, Field(min_length=1, max_length=64)]
Uid = Annotated[int, Field(ge=0, le=0xFFFFFFFF)]


class Message(BaseModel):
    # Unknown fields are ignored, so that newer relays work with older hubs.
    model_config = ConfigDict(extra="ignore")


class Peer(Message):
    peer_id: Id
    name: str = Field(default="", max_length=128)
    rssi: int | None = Field(default=None, ge=-127, le=20)
    utc_offset_minutes: int | None = Field(default=None, ge=-12 * 60, le=14 * 60)


class RelayHello(Message):
    type: Literal["relay.hello"] = "relay.hello"
    protocol_version: int
    relay_type: Literal["windows", "esp32", "linux", "simulated"]
    firmware_version: str = Field(max_length=32)
    max_peers: int = Field(default=1, ge=1, le=16)
    board: str = Field(default="", max_length=32)
    features: list[Annotated[str, Field(max_length=32)]] = Field(default=[], max_length=16)
    peers: list[Peer] = Field(default=[], max_length=16)


class PeerConnected(Peer):
    type: Literal["peer.connected"] = "peer.connected"


class PeerDisconnected(Message):
    type: Literal["peer.disconnected"] = "peer.disconnected"
    peer_id: Id


class SnapshotBegin(Message):
    type: Literal["snapshot.begin"] = "snapshot.begin"
    peer_id: Id
    session_id: Id


class SnapshotEnd(Message):
    type: Literal["snapshot.end"] = "snapshot.end"
    peer_id: Id
    session_id: Id
    complete: bool


class AncsEvent(Message):
    type: Literal["ancs.event"] = "ancs.event"
    peer_id: Id
    session_id: Id
    uid: Uid
    event: Literal["added", "modified", "removed"]
    flags: list[Flag] = Field(default=[], max_length=8)
    category: int = Field(default=0, ge=0, le=255)
    # The limits are in characters here. Relays cap the UTF-8 bytes at 128, 128 and 512.
    app_id: str = Field(default="", max_length=255)
    app_name: str = Field(default="", max_length=128)
    title: str = Field(default="", max_length=128)
    subtitle: str = Field(default="", max_length=128)
    message: str = Field(default="", max_length=512)
    date: str = Field(default="", max_length=32)
    positive_label: str | None = Field(default=None, max_length=64)
    negative_label: str | None = Field(default=None, max_length=64)


class AckStatus(StrEnum):
    OK = "ok"
    UID_GONE = "uid_gone"
    STALE_SESSION = "stale_session"
    LABEL_NOT_ALLOWED = "label_not_allowed"
    PEER_DISCONNECTED = "peer_disconnected"
    ERROR = "error"


class CommandAck(Message):
    type: Literal["cmd.ack"] = "cmd.ack"
    cmd_id: Id
    status: AckStatus
    detail: str = Field(default="", max_length=200)


class Ping(Message):
    type: Literal["ping"] = "ping"


class Pong(Message):
    type: Literal["pong"] = "pong"


class HubWelcome(Message):
    type: Literal["hub.welcome"] = "hub.welcome"
    protocol_version: int = PROTOCOL_VERSION
    relay_id: str
    server_time: str
    heartbeat_seconds: int = HEARTBEAT_SECONDS


class Dismiss(Message):
    type: Literal["cmd.dismiss"] = "cmd.dismiss"
    cmd_id: Id
    peer_id: Id
    session_id: Id
    uid: Uid
    expected_label: str = Field(max_length=64)


class Update(Message):
    type: Literal["cmd.update"] = "cmd.update"
    cmd_id: Id
    size: int = Field(ge=1)
    sha256: str = Field(pattern="^[0-9a-f]{64}$")


class Resync(Message):
    type: Literal["cmd.resync"] = "cmd.resync"
    peer_id: Id
    immediate: bool = False


RelayMessage = Annotated[
    RelayHello | PeerConnected | PeerDisconnected | SnapshotBegin | SnapshotEnd | AncsEvent | CommandAck | Ping | Pong,
    Field(discriminator="type"),
]
HubMessage = Annotated[HubWelcome | Dismiss | Resync | Update | Ping | Pong, Field(discriminator="type")]

relay_messages: TypeAdapter[RelayMessage] = TypeAdapter(RelayMessage)
hub_messages: TypeAdapter[HubMessage] = TypeAdapter(HubMessage)
RELAY_TYPES = {
    "relay.hello", "peer.connected", "peer.disconnected", "snapshot.begin", "snapshot.end",
    "ancs.event", "cmd.ack", "ping", "pong",
}  # fmt: skip


def parse_relay_message(raw: str | bytes) -> RelayMessage | None:
    """Returns None for message types this version doesn't know. Raises ValueError for bad ones."""
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("type"), str):
        raise ValueError("a message must be an object with a type")
    if data["type"] not in RELAY_TYPES:
        return None
    return relay_messages.validate_python(data)


def schemas() -> dict[str, str]:
    result = {}
    for name, adapter in (("relay-to-hub", relay_messages), ("hub-to-relay", hub_messages)):
        schema = {"$schema": "https://json-schema.org/draft/2020-12/schema", "title": name, **adapter.json_schema()}
        result[f"{name}.schema.json"] = json.dumps(schema, indent=2) + "\n"
    return result


if __name__ == "__main__":
    target = Path(__file__).parents[3] / "protocol" / "schemas"
    for filename, text in schemas().items():
        (target / filename).write_text(text)
        print(f"Wrote {target / filename}")
