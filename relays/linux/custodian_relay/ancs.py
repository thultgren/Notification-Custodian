"""ANCS packets, written from Apple's specification."""

import struct
from dataclasses import dataclass
from datetime import datetime, timedelta

SERVICE = "7905f431-b5ce-4e99-a40f-4b1e122d00d0"
NOTIFICATION_SOURCE = "9fbf120d-6301-42d9-8c58-25e699a21dbd"
CONTROL_POINT = "69d1d8f3-45e1-49a8-9821-9bbdfdaad9d9"
DATA_SOURCE = "22eac6e9-24d6-4bb5-be44-b36ace7c7bfb"

ADDED, MODIFIED, REMOVED = 0, 1, 2
PRE_EXISTING, POSITIVE, NEGATIVE = 4, 8, 16
FLAGS = {1: "silent", 2: "important", 4: "pre_existing", 8: "positive_action", 16: "negative_action"}
APP_ID, TITLE, SUBTITLE, MESSAGE, DATE, POSITIVE_LABEL, NEGATIVE_LABEL = 0, 1, 2, 3, 5, 6, 7
LIMITS = {TITLE: 128, SUBTITLE: 128, MESSAGE: 512}  # Bytes. The same on every relay.
INCOMING_CALL = 1
INVALID_PARAMETER = 0xA2


@dataclass(frozen=True)
class Event:
    kind: int
    flags: int
    category: int
    uid: int


def parse_event(data: bytes) -> Event | None:
    if len(data) != 8 or data[0] > REMOVED:
        return None
    kind, flags, category, _, uid = struct.unpack("<BBBBI", data)
    return Event(kind, flags, category, uid)


def attributes_for(flags: int) -> list[int]:
    ids = [APP_ID, TITLE, SUBTITLE, MESSAGE, DATE]
    return ids + [POSITIVE_LABEL] * bool(flags & POSITIVE) + [NEGATIVE_LABEL] * bool(flags & NEGATIVE)


def get_attributes(uid: int, ids: list[int]) -> bytes:
    out = struct.pack("<BI", 0, uid)
    for i in ids:
        out += bytes([i]) + (struct.pack("<H", LIMITS[i]) if i in LIMITS else b"")
    return out


def get_app_name(app_id: str) -> bytes:
    return b"\x01" + app_id.encode() + b"\0\0"


def dismiss(uid: int) -> bytes:
    return struct.pack("<BIB", 2, uid, 1)


class BadAnswer(Exception):
    pass


class Assembler:
    """Joins the fragments of one answer."""

    def __init__(self, prefix: bytes, ids: list[int]) -> None:
        self.prefix, self.ids, self.data = prefix, ids, b""

    @classmethod
    def for_alert(cls, uid: int, ids: list[int]) -> "Assembler":
        return cls(struct.pack("<BI", 0, uid), ids)

    @classmethod
    def for_app_name(cls, app_id: str) -> "Assembler":
        return cls(get_app_name(app_id)[:-1], [0])

    def append(self, fragment: bytes) -> dict[int, bytes] | None:
        """Returns the values once they are all here."""
        self.data += fragment
        if not self.data.startswith(self.prefix[: len(self.data)]) or len(self.data) > 4096:
            raise BadAnswer
        at, values = len(self.prefix), {}
        for i in self.ids:
            if len(self.data) > at and self.data[at] != i:
                raise BadAnswer
            if len(self.data) < at + 3:
                return None
            size = int.from_bytes(self.data[at + 1 : at + 3], "little")
            at += 3 + size
            if len(self.data) < at:
                return None
            values[i] = self.data[at - size : at]
        if len(self.data) > at:
            raise BadAnswer
        return values


def text(data: bytes, limit: int) -> str:
    """Decodes text. iOS can cut the last character in half, and then it is dropped."""
    return data[:limit].decode("utf-8", "ignore")


def utc_offset(local_time_info: bytes, current_time: bytes, utc_now: datetime) -> int | None:
    """The phone's UTC offset in minutes, from the Bluetooth Current Time service."""
    if len(local_time_info) >= 2:
        zone = int.from_bytes(local_time_info[:1], "little", signed=True)
        if -48 <= zone <= 56 and local_time_info[1] in (0, 2, 4, 8):
            return (zone + local_time_info[1]) * 15
    if len(current_time) >= 7:
        try:
            local = datetime(int.from_bytes(current_time[:2], "little"), *current_time[2:7])
        except ValueError:
            return None
        difference = local - utc_now.replace(tzinfo=None)
        minutes = round(difference / timedelta(minutes=15)) * 15
        if abs(difference - timedelta(minutes=minutes)) < timedelta(minutes=2) and -720 <= minutes <= 840:
            return minutes
    return None
