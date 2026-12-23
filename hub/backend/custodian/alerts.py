"""Alert identity: turns per-session ANCS events from many relays into one list of alerts.

This module has no I/O. A NotificationUID only means something inside one session of
one relay with one phone, so UIDs appear here only as part of a Binding.
"""

from __future__ import annotations

import hashlib
import hmac
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

from .protocol import AncsEvent, Category, Flag

# An alert this young may not have reached the other relays yet.
ABSENCE_GRACE = timedelta(seconds=10)


class SessionKey(NamedTuple):
    relay_id: str
    peer_id: str
    session_id: str


@dataclass
class Decision:
    action: str = "keep"
    rule_id: str | None = None
    rule_name: str | None = None
    expires_at: datetime | None = None
    dry_run: bool = False
    reason: str = ""
    digest: bool = False


@dataclass(frozen=True)
class AiVerdict:
    """A model's answer about one alert, after checks and limits."""

    action: str  # keep, dismiss_now, set_ttl, archive_to_digest
    confidence: float
    ttl_minutes: int | None = None
    reason: str = ""


@dataclass
class Alert:
    phone_id: str
    user_id: str
    app_id: str
    created_at: datetime
    received_at: datetime
    fingerprint: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    app_name: str = ""
    title: str | None = None
    subtitle: str | None = None
    message: str | None = None
    category: int = 0
    pre_existing: bool = False
    negative_action: bool = False
    negative_label: str | None = None
    decision: Decision = field(default_factory=Decision)
    status: str = "active"  # active, dismissing, cleared
    resolution: str | None = None  # auto_dismissed, manual_dismissed, ios_cleared
    dismissed_by: str | None = None  # auto or manual, once a relay accepted the dismissal
    attempts: int = 0
    next_attempt_at: datetime | None = None
    last_error: str = ""
    dry_run_logged: bool = False
    ai: AiVerdict | None = None
    ai_key: tuple[Any, ...] | None = None  # What `ai` is the answer to. See ai.py.
    ai_note: str = ""  # Why there is no answer. Empty while asking.
    bindings: dict[SessionKey, int] = field(default_factory=dict)

    @property
    def ai_state(self) -> str:
        return "answered" if self.ai else "failed" if self.ai_note else "asking"

    @property
    def is_call(self) -> bool:
        return self.category == Category.INCOMING_CALL


@dataclass
class Session:
    key: SessionKey
    phone_id: str
    started_at: datetime
    snapshot: str = "running"  # running, complete, incomplete


class Change(NamedTuple):
    alert: Alert
    kind: str  # added, modified, rebound, cleared


def fingerprint(secret: bytes, phone_id: str, event: AncsEvent, created_at: datetime | None) -> str:
    """Keyed, because a plain hash of a short text such as a 6-digit code is easy to reverse."""
    when = created_at.isoformat() if created_at else event.date
    mac = hmac.new(secret, digestmod=hashlib.sha256)
    for value in (phone_id, event.app_id, when, event.title, event.subtitle, event.message):
        data = value.encode()
        mac.update(len(data).to_bytes(4, "big") + data)
    return mac.hexdigest()


def parse_date(raw: str, zone: ZoneInfo, offset_minutes: int | None, now: datetime) -> datetime | None:
    """Converts the phone's local time to UTC.

    The IANA zone is best when the phone is at home, since it knows past DST changes.
    If the phone reports another offset it is probably traveling, so trust the phone.
    """
    try:
        local = datetime.strptime(raw, "%Y%m%dT%H%M%S")
    except ValueError:
        return None
    if offset_minutes is not None and now.astimezone(zone).utcoffset() != timedelta(minutes=offset_minutes):
        return local.replace(tzinfo=timezone(timedelta(minutes=offset_minutes))).astimezone(UTC)
    return local.replace(tzinfo=zone).astimezone(UTC)


class AlertBook:
    """Every live alert, for every phone."""

    def __init__(self) -> None:
        self.alerts: dict[str, Alert] = {}
        self.sessions: dict[SessionKey, Session] = {}
        self._by_binding: dict[tuple[SessionKey, int], Alert] = {}

    def for_phone(self, phone_id: str) -> list[Alert]:
        return [a for a in self.alerts.values() if a.phone_id == phone_id]

    def begin_session(self, key: SessionKey, phone_id: str, now: datetime) -> None:
        self.end_sessions(key.relay_id, key.peer_id)
        self.sessions[key] = Session(key, phone_id, now)

    def end_sessions(self, relay_id: str, peer_id: str | None = None) -> None:
        """Forgets sessions and their UIDs. The alerts stay until a snapshot shows that they are gone."""
        ended = {k for k in self.sessions if k.relay_id == relay_id and peer_id in (None, k.peer_id)}
        for key in ended:
            del self.sessions[key]
        for (key, uid), alert in list(self._by_binding.items()):
            if key in ended:
                self._unbind(alert, key, uid)

    def session(self, key: SessionKey) -> Session | None:
        return self.sessions.get(key)

    def find(self, key: SessionKey, uid: int) -> Alert | None:
        return self._by_binding.get((key, uid))

    def upsert(self, key: SessionKey, uid: int, incoming: Alert) -> Change:
        """Handles added and modified events. `incoming` holds what the event says."""
        if bound := self.find(key, uid):
            changed = bound.fingerprint != incoming.fingerprint or not bound.app_id
            self._copy(incoming, bound)
            return Change(bound, "modified" if changed else "rebound")
        for alert in self.alerts.values():
            # Two equal alerts in one session are two alerts, so skip ones this session already has.
            if (
                alert.phone_id == incoming.phone_id
                and alert.fingerprint == incoming.fingerprint
                and key not in alert.bindings
            ):
                self._bind(alert, key, uid)
                self._copy(incoming, alert)
                return Change(alert, "rebound")
        self.alerts[incoming.id] = incoming
        self._bind(incoming, key, uid)
        return Change(incoming, "added")

    def removed(self, key: SessionKey, uid: int) -> Change | None:
        alert = self.find(key, uid)
        if alert is None:
            return None
        self.clear(alert)
        return Change(alert, "cleared")

    def drop_binding(self, key: SessionKey, uid: int) -> None:
        if alert := self.find(key, uid):
            self._unbind(alert, key, uid)

    def end_snapshot(self, key: SessionKey, complete: bool) -> None:
        if session := self.sessions.get(key):
            session.snapshot = "complete" if complete else "incomplete"

    def reconcile(self, phone_id: str, now: datetime) -> list[Change]:
        """Clears alerts that a complete snapshot proves are gone from the phone."""
        started = [s.started_at for s in self.sessions.values() if s.phone_id == phone_id and s.snapshot == "complete"]
        if not started:
            return []
        gone = [
            a
            for a in self.for_phone(phone_id)
            if not a.bindings and now - a.received_at > ABSENCE_GRACE and max(started) > a.received_at
        ]
        for alert in gone:
            self.clear(alert)
        return [Change(a, "cleared") for a in gone]

    def clear(self, alert: Alert) -> None:
        for key, uid in list(alert.bindings.items()):
            self._unbind(alert, key, uid)
        self.alerts.pop(alert.id, None)
        alert.status = "cleared"
        alert.resolution = f"{alert.dismissed_by}_dismissed" if alert.dismissed_by else "ios_cleared"

    def _bind(self, alert: Alert, key: SessionKey, uid: int) -> None:
        alert.bindings[key] = uid
        self._by_binding[key, uid] = alert

    def _unbind(self, alert: Alert, key: SessionKey, uid: int) -> None:
        alert.bindings.pop(key, None)
        self._by_binding.pop((key, uid), None)

    @staticmethod
    def _copy(source: Alert, target: Alert) -> None:
        for name in (
            "app_id", "app_name", "title", "subtitle", "message", "category", "fingerprint",
            "created_at", "negative_action", "negative_label",
        ):  # fmt: skip
            setattr(target, name, getattr(source, name))


def alert_from_event(
    event: AncsEvent, phone_id: str, user_id: str, secret: bytes, zone: ZoneInfo, offset: int | None, now: datetime
) -> Alert:
    created = parse_date(event.date, zone, offset, now)
    return Alert(
        phone_id=phone_id,
        user_id=user_id,
        app_id=event.app_id,
        app_name=event.app_name,
        title=event.title,
        subtitle=event.subtitle,
        message=event.message,
        category=event.category,
        pre_existing=Flag.PRE_EXISTING in event.flags,
        negative_action=Flag.NEGATIVE_ACTION in event.flags,
        negative_label=event.negative_label,
        # A clock that is ahead must not create alerts in the future.
        created_at=min(created, now) if created else now,
        received_at=now,
        fingerprint=fingerprint(secret, phone_id, event, created),
    )
