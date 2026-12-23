"""The hub's core: takes relay messages, applies privacy and rules, and sends dismissals."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from . import protocol as p
from .ai import Triage, load_provider, with_settings
from .alerts import Alert, AlertBook, Change, Decision, SessionKey, alert_from_event
from .db import (
    ActiveAlert,
    AiDecision,
    AiProvider,
    AuditEvent,
    HistoryEntry,
    Phone,
    PhoneAlias,
    PrivacyPolicy,
    Relay,
    RuleRow,
    User,
    utcnow,
)  # fmt: skip
from .mqtt import Publisher
from .privacy import Effective, Policy, resolve
from .providers import Provider
from .rules import Rule, evaluate

log = logging.getLogger("custodian")

ACK_TIMEOUT = 3.0
DISMISS_SPACING = 0.25
RESYNC_INTERVAL = 30.0
CONFIRM_TIMEOUT = timedelta(seconds=15)
MAX_ATTEMPTS = 4
DISMISS_ACTIONS = {"dismiss_now", "dismiss_after_ttl", "archive_to_digest"}


@dataclass
class PeerState:
    peer: p.Peer
    phone_id: str | None = None


@dataclass
class RelayConnection:
    relay_id: str
    user_id: str
    name: str
    send: Callable[[p.Message], Awaitable[None]]
    close: Callable[[int], Awaitable[None]]
    relay_type: str = ""
    firmware_version: str = ""
    board: str = ""
    features: frozenset[str] = frozenset()
    peers: dict[str, PeerState] = field(default_factory=dict)
    last_seen: float = field(default_factory=time.monotonic)
    latency_ms: float | None = None
    pending: dict[str, asyncio.Future[p.CommandAck]] = field(default_factory=dict)
    resynced: dict[str, float] = field(default_factory=dict)


@dataclass
class UserConfig:
    """A user's settings in memory, so that evaluating an alert needs no database reads."""

    id: str
    history_enabled: bool
    history_retention_days: int | None
    global_dry_run: bool
    dismiss_labels: list[str]
    policies: list[Policy]
    rules: list[Rule]
    providers: dict[str, Provider] = field(default_factory=dict)
    ai_daily_limit: int = 200
    redact_words: list[str] = field(default_factory=list)
    username: str = ""
    mqtt_enabled: bool = False


@dataclass
class PhoneConfig:
    id: str
    user_id: str
    name: str
    zone: ZoneInfo
    offset_minutes: int | None = None


class Hub:
    def __init__(self, sessions: async_sessionmaker, secret: bytes, mqtt: Publisher | None = None) -> None:
        self.db = sessions
        self.secret = secret
        self.http = httpx.AsyncClient(timeout=10, follow_redirects=False)
        self.book = AlertBook()
        self.triage = Triage(self)
        self.mqtt = mqtt
        self.relays: dict[str, RelayConnection] = {}
        self.users: dict[str, UserConfig] = {}
        self.phones: dict[str, PhoneConfig] = {}
        self.firmware: dict[str, Any] = {}  # Files that relays are downloading. See updates.py.
        self.updates: dict[str, dict[str, str]] = {}
        self._listeners: dict[str, set[asyncio.Queue[str]]] = defaultdict(set)
        self._phone_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._write_lock = asyncio.Lock()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._wake = asyncio.Event()
        self._last_prune = 0.0

    # --- Life cycle ---

    async def start(self) -> None:
        async with self.db() as db:
            for user_id in await db.scalars(select(User.id)):
                await self.reload_user(user_id)
            for row in await db.scalars(select(ActiveAlert)):
                if row.phone_id not in self.phones:
                    continue
                alert = Alert(
                    id=row.id, phone_id=row.phone_id, user_id=row.user_id, app_id=row.app_id, app_name=row.app_name,
                    category=row.category, fingerprint=row.fingerprint, created_at=row.created_at,
                    received_at=row.received_at, dry_run_logged=row.dry_run_logged,
                )  # fmt: skip
                alert.decision.reason = "Waiting for a relay after a restart"
                self.book.alerts[alert.id] = alert
        self.spawn(self._sweep_loop())
        if self.mqtt:
            self.spawn(self.mqtt.run())

    async def stop(self) -> None:
        for connection in list(self.relays.values()):
            await connection.close(1001)
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self.http.aclose()

    def spawn(self, work: Any) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._task_done)

    def _task_done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()):
            # Only the type and place: messages could quote notification text.
            log.error("Background task failed: %s", type(error).__name__)

    async def reload_user(self, user_id: str) -> None:
        """Reads a user's settings again and applies them to the alerts they already have."""
        async with self.db() as db:
            user = await db.get(User, user_id)
            if user is None:
                if (old := self.users.pop(user_id, None)) and self.mqtt:
                    self.mqtt.count(old.username, None)
                self._drop_phones(user_id, set())
                return
            policies = [
                Policy(r.scope, r.key, r.storage, r.ai, r.redaction, r.automatic_dismissal)
                for r in await db.scalars(select(PrivacyPolicy).where(PrivacyPolicy.user_id == user_id))
            ]
            rules = [
                Rule(id=r.id, **r.body)
                for r in await db.scalars(
                    select(RuleRow).where(RuleRow.user_id == user_id).order_by(RuleRow.priority, RuleRow.created_at)
                )
            ]
            phones = list(await db.scalars(select(Phone).where(Phone.user_id == user_id)))
            providers = {
                r.id: load_provider(r, self.secret)
                for r in await db.scalars(select(AiProvider).where(AiProvider.user_id == user_id))
            }
        config = UserConfig(
            user_id, user.history_enabled, user.history_retention_days, user.global_dry_run,
            list(user.dismiss_labels), policies, rules, providers, user.ai_daily_limit, list(user.redact_words),
            user.username, user.mqtt_enabled,
        )  # fmt: skip
        with_settings(config, user.ai_catch_all)
        self.users[user_id] = config
        self._drop_phones(user_id, {ph.id for ph in phones})
        for row in phones:
            known = self.phones.get(row.id)
            self.phones[row.id] = PhoneConfig(
                row.id, user_id, row.name, ZoneInfo(row.timezone), known.offset_minutes if known else None
            )
        for alert in [a for a in self.book.alerts.values() if a.user_id == user_id and a.title is not None]:
            self._decide(alert, webhooks=False)
            await self._save(alert)  # Storage may be stricter now.
        self._wake.set()
        self.notify(user_id)

    def _drop_phones(self, user_id: str, keep: set[str]) -> None:
        for phone_id in [k for k, v in self.phones.items() if v.user_id == user_id and k not in keep]:
            del self.phones[phone_id]
            for alert in self.book.for_phone(phone_id):
                self.book.clear(alert)

    # --- Relay connections ---

    async def connect(self, connection: RelayConnection, hello: p.RelayHello) -> None:
        if old := self.relays.get(connection.relay_id):
            self._forget(old)
            self.spawn(old.close(p.CloseCode.REPLACED))
        self.relays[connection.relay_id] = connection
        connection.relay_type, connection.firmware_version = hello.relay_type, hello.firmware_version
        connection.board, connection.features = hello.board, frozenset(hello.features)
        async with self._write_lock, self.db() as db:
            await db.execute(
                update(Relay)
                .where(Relay.id == connection.relay_id)
                .values(relay_type=hello.relay_type, firmware_version=hello.firmware_version, last_seen_at=utcnow())
            )
            await db.commit()
        for peer in hello.peers:
            await self._peer_connected(connection, peer)
        self.notify(connection.user_id)

    async def disconnect(self, connection: RelayConnection) -> None:
        if self.relays.get(connection.relay_id) is not connection:
            return
        self._forget(connection)
        async with self._write_lock, self.db() as db:
            await db.execute(update(Relay).where(Relay.id == connection.relay_id).values(last_seen_at=utcnow()))
            await db.commit()
        self.notify(connection.user_id)

    def _forget(self, connection: RelayConnection) -> None:
        self.relays.pop(connection.relay_id, None)
        self.book.end_sessions(connection.relay_id)
        for future in connection.pending.values():
            if not future.done():
                future.cancel()

    async def handle(self, connection: RelayConnection, message: p.RelayMessage) -> None:
        connection.last_seen = time.monotonic()
        match message:
            case p.PeerConnected():
                await self._peer_connected(connection, message)
            case p.PeerDisconnected():
                connection.peers.pop(message.peer_id, None)
                self.book.end_sessions(connection.relay_id, message.peer_id)
            case p.SnapshotBegin():
                if phone := self._phone_of(connection, message.peer_id):
                    key = SessionKey(connection.relay_id, message.peer_id, message.session_id)
                    self.book.begin_session(key, phone.id, utcnow())
            case p.SnapshotEnd():
                key = SessionKey(connection.relay_id, message.peer_id, message.session_id)
                if session := self.book.session(key):
                    self.book.end_snapshot(key, message.complete)
                    await self._cleared(self.book.reconcile(session.phone_id, utcnow()))
                    self._wake.set()
            case p.AncsEvent():
                await self._ancs_event(connection, message)
                return
            case p.CommandAck():
                future = connection.pending.get(message.cmd_id)
                if future and not future.done():
                    future.set_result(message)
                return
            case p.Ping():
                await connection.send(p.Pong())
                return
            case p.Pong():
                return
        self.notify(connection.user_id)

    def _phone_of(self, connection: RelayConnection, peer_id: str) -> PhoneConfig | None:
        state = connection.peers.get(peer_id)
        return self.phones.get(state.phone_id) if state and state.phone_id else None

    async def _peer_connected(self, connection: RelayConnection, peer: p.Peer) -> None:
        if len(connection.peers) >= 16 and peer.peer_id not in connection.peers:
            return
        async with self._write_lock, self.db() as db:
            alias = await db.scalar(
                select(PhoneAlias).where(PhoneAlias.relay_id == connection.relay_id, PhoneAlias.peer_id == peer.peer_id)
            )
            if alias is None:
                alias = PhoneAlias(relay_id=connection.relay_id, peer_id=peer.peer_id)
                db.add(alias)
            alias.peer_name = peer.name or alias.peer_name or ""
            alias.last_seen_at = utcnow()
            await db.commit()
            phone_id = alias.phone_id
        connection.peers[peer.peer_id] = PeerState(peer, phone_id)
        if peer.utc_offset_minutes is not None and phone_id in self.phones:
            self.phones[phone_id].offset_minutes = peer.utc_offset_minutes

    async def link_phone(self, relay_id: str, peer_id: str, phone_id: str | None) -> None:
        """Applies a new link between a relay's peer and a phone, then asks for the phone's alerts."""
        connection = self.relays.get(relay_id)
        state = connection.peers.get(peer_id) if connection else None
        if connection is None or state is None:
            return
        state.phone_id = phone_id
        self.book.end_sessions(relay_id, peer_id)
        if phone_id in self.phones and state.peer.utc_offset_minutes is not None:
            self.phones[phone_id].offset_minutes = state.peer.utc_offset_minutes
        if phone_id:
            await self.request_resync(connection, peer_id, force=True)

    async def request_resync(self, connection: RelayConnection, peer_id: str, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - connection.resynced.get(peer_id, -RESYNC_INTERVAL) < RESYNC_INTERVAL:
            return
        connection.resynced[peer_id] = now
        await connection.send(p.Resync(peer_id=peer_id, immediate=force))

    # --- Alerts ---

    async def _ancs_event(self, connection: RelayConnection, event: p.AncsEvent) -> None:
        phone = self._phone_of(connection, event.peer_id)
        key = SessionKey(connection.relay_id, event.peer_id, event.session_id)
        # Alerts from phones that nobody has claimed are dropped, not stored.
        if phone is None or self.book.session(key) is None:
            return
        if event.event == "removed":
            if change := self.book.removed(key, event.uid):
                await self._cleared([change])
                self.notify(phone.user_id)
            return
        incoming = alert_from_event(
            event, phone.id, phone.user_id, self.secret, phone.zone, phone.offset_minutes, utcnow()
        )
        change = self.book.upsert(key, event.uid, incoming)
        first_time = change.kind != "rebound"
        self._decide(change.alert, webhooks=first_time)
        await self._save(change.alert)
        if first_time:
            self._publish(change.alert, change.kind)
        self._wake.set()
        self.notify(phone.user_id)

    def policy(self, user: UserConfig, app_id: str, category: int) -> Effective:
        return resolve(user.policies, app_id, category)

    def dismiss_block(self, user: UserConfig, alert: Alert) -> str:
        """Why this alert can't be dismissed at all, even by hand. Empty if it can."""
        if alert.is_call:
            return "Incoming calls are never dismissed"
        if not alert.negative_action:
            return "iOS offers no dismiss action for this alert"
        if (alert.negative_label or "").strip().casefold() not in {x.strip().casefold() for x in user.dismiss_labels}:
            return f'The action is called "{alert.negative_label}", which is not on your list of safe labels'
        return ""

    def _decide(self, alert: Alert, webhooks: bool) -> None:
        user = self.users[alert.user_id]
        phone = self.phones[alert.phone_id]
        if alert.dismissed_by:
            return
        privacy = self.policy(user, alert.app_id, alert.category)
        decision, hooks = evaluate(user.rules, alert, phone.zone)
        blocked = self.dismiss_block(user, alert)
        if not blocked and privacy.automatic_dismissal == "blocked":
            blocked = "Your privacy settings block automatic dismissal for this app"
        if decision.action != "ask_ai" or blocked:
            alert.ai_key = alert.ai = None  # Also stops a question that is still waiting.
        if decision.action == "ask_ai":
            if blocked:  # Don't send text to a model when its answer couldn't change anything.
                decision.reason, decision.action = blocked, "keep"
            else:
                rule = next(r for r in user.rules if r.id == decision.rule_id)
                decision = self.triage.decide(alert, rule, privacy)
        if decision.action in DISMISS_ACTIONS:
            if not blocked and decision.digest and not (user.history_enabled and privacy.storage == "full"):
                blocked = "The digest needs history, with full storage for this app"
            if blocked:
                decision = Decision(rule_id=decision.rule_id, rule_name=decision.rule_name, reason=blocked)
            else:
                decision.dry_run = decision.dry_run or user.global_dry_run
        previous = alert.decision
        if (previous.rule_id, previous.expires_at) != (decision.rule_id, decision.expires_at):
            alert.attempts, alert.next_attempt_at, alert.last_error = 0, None, ""
        alert.decision = decision
        if webhooks:
            for rule in hooks:
                self.spawn(self._webhook(rule, alert, privacy, user.global_dry_run or rule.dry_run))

    async def decide_again(self, alert: Alert) -> None:
        self._decide(alert, webhooks=False)
        await self._save(alert)
        self._wake.set()
        self.notify(alert.user_id)

    async def _webhook(self, rule: Rule, alert: Alert, privacy: Effective, dry_run: bool) -> None:
        assert rule.webhook_url
        body: dict[str, Any] = {
            "rule": rule.name, "phone": self.phones[alert.phone_id].name, "app_id": alert.app_id,
            "app_name": alert.app_name, "category": alert.category, "created_at": alert.created_at.isoformat(),
        }  # fmt: skip
        if privacy.storage == "full":
            body |= {"title": alert.title, "subtitle": alert.subtitle, "message": alert.message}
        result = "dry run"
        if not dry_run:
            try:
                result = str((await self.http.post(rule.webhook_url, json=body)).status_code)
            except httpx.HTTPError as e:
                result = type(e).__name__
        await self.audit(alert.user_id, "webhook", rule_id=rule.id, app_id=alert.app_id, result=result)

    async def _save(self, alert: Alert) -> None:
        user = self.users[alert.user_id]
        storage = self.policy(user, alert.app_id, alert.category).storage
        async with self._write_lock, self.db() as db:
            if storage == "none":
                # The policy may have changed since the alert arrived.
                await db.execute(delete(ActiveAlert).where(ActiveAlert.id == alert.id))
                await db.execute(delete(HistoryEntry).where(HistoryEntry.id == alert.id))
                await db.execute(delete(AiDecision).where(AiDecision.alert_id == alert.id))
                await db.commit()
                return
            if storage != "full":
                await db.execute(update(AiDecision).where(AiDecision.alert_id == alert.id).values(reason=None))
            if alert.status == "cleared":
                await db.execute(delete(ActiveAlert).where(ActiveAlert.id == alert.id))
                if not user.history_enabled:
                    await db.execute(delete(AiDecision).where(AiDecision.alert_id == alert.id))
            else:
                await db.merge(
                    ActiveAlert(
                        id=alert.id,
                        user_id=alert.user_id,
                        phone_id=alert.phone_id,
                        app_id=alert.app_id,
                        app_name=alert.app_name,
                        category=alert.category,
                        fingerprint=alert.fingerprint,
                        created_at=alert.created_at,
                        received_at=alert.received_at,
                        dry_run_logged=alert.dry_run_logged,
                    )  # fmt: skip
                )
            existing = await db.get(HistoryEntry, alert.id)
            if existing or user.history_enabled:
                entry = existing or HistoryEntry(id=alert.id, user_id=alert.user_id, phone_id=alert.phone_id)
                full = storage == "full"
                entry.app_id, entry.app_name, entry.category = alert.app_id, alert.app_name, alert.category
                if alert.title is not None or not full:
                    entry.title = alert.title if full else None
                    entry.subtitle = alert.subtitle if full else None
                    entry.message = alert.message if full else None
                entry.created_at = alert.created_at
                entry.rule_id, entry.rule_name = alert.decision.rule_id, alert.decision.rule_name
                entry.dry_run = alert.dry_run_logged
                if alert.status == "cleared":
                    entry.resolved_at, entry.resolution = utcnow(), alert.resolution
                    entry.digest = alert.decision.digest and alert.resolution == "auto_dismissed"
                db.add(entry)
            await db.commit()

    async def _cleared(self, changes: list[Change]) -> None:
        for change in changes:
            await self._save(change.alert)
            self._publish(change.alert, "cleared")
            if change.alert.dismissed_by:
                await self.audit(
                    change.alert.user_id, "dismissed", app_id=change.alert.app_id, by=change.alert.dismissed_by,
                    rule_id=change.alert.decision.rule_id,
                )  # fmt: skip

    def _publish(self, alert: Alert, event: str) -> None:
        user = self.users.get(alert.user_id)
        if self.mqtt and user and user.mqtt_enabled and (phone := self.phones.get(alert.phone_id)):
            privacy = self.policy(user, alert.app_id, alert.category)
            self.mqtt.alert(user.username, phone.name, alert, privacy, event)

    async def audit(self, user_id: str, kind: str, **data: Any) -> None:
        async with self._write_lock, self.db() as db:
            db.add(AuditEvent(user_id=user_id, kind=kind, data=data))
            await db.commit()

    # --- Dismissal ---

    async def _sweep_loop(self) -> None:
        while True:
            try:
                await self.sweep()
            except Exception as e:  # The timer must survive, or nothing would expire again.
                log.error("Sweep failed: %s", type(e).__name__)
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=1.0)
            except TimeoutError:
                pass

    async def sweep(self) -> None:
        now = utcnow()
        for connection in list(self.relays.values()):
            if time.monotonic() - connection.last_seen > p.OFFLINE_SECONDS:
                await self.disconnect(connection)
                self.spawn(connection.close(1001))
        for phone_id in list(self.phones):
            cleared = self.book.reconcile(phone_id, now)
            if cleared:
                await self._cleared(cleared)
                self.notify(self.phones[phone_id].user_id)
        for alert in list(self.book.alerts.values()):
            if alert.status == "dismissing" and alert.next_attempt_at and now >= alert.next_attempt_at:
                # A relay accepted this, but the phone never confirmed it.
                alert.status, alert.dismissed_by = "active", None
                alert.last_error = "The iPhone didn't confirm the dismissal"
            if self._due(alert, now):
                if alert.decision.dry_run:
                    if not alert.dry_run_logged:
                        alert.dry_run_logged = True
                        await self._save(alert)
                        await self.audit(alert.user_id, "dry_run", app_id=alert.app_id, rule_id=alert.decision.rule_id)
                        self.notify(alert.user_id)
                else:
                    self._start_dismissal(alert, "auto")
        if time.monotonic() - self._last_prune > 3600 or not self._last_prune:
            self._last_prune = time.monotonic()
            await self.prune(now)

    @staticmethod
    def _due(alert: Alert, now: datetime) -> bool:
        return (
            alert.status == "active"
            and bool(alert.bindings)
            and alert.decision.expires_at is not None
            and now >= alert.decision.expires_at
            and alert.attempts < MAX_ATTEMPTS
            and (alert.next_attempt_at is None or now >= alert.next_attempt_at)
        )

    def _start_dismissal(self, alert: Alert, by: str) -> None:
        alert.status = "dismissing"
        alert.next_attempt_at = None
        self.spawn(self.dismiss(alert, by))

    async def dismiss(self, alert: Alert, by: str) -> bool:
        """Sends a dismissal through the best relay, and tries others if it fails."""
        alert.status = "dismissing"
        alert.attempts += 1
        error = "No relay is connected to this phone"
        try:
            async with self._phone_locks[alert.phone_id]:
                user = self.users[alert.user_id]
                for key in self._ranked(alert):
                    uid = alert.bindings.get(key)
                    if uid is None or alert.status == "cleared":
                        continue
                    if error_now := self.dismiss_block(user, alert):
                        error = error_now
                        break
                    ack = await self._command(key, uid, alert.negative_label or "")
                    if ack == p.AckStatus.OK:
                        alert.dismissed_by = by
                        alert.next_attempt_at = utcnow() + CONFIRM_TIMEOUT
                        if alert.status == "cleared":  # The removal was handled before the acknowledgement.
                            alert.resolution = f"{by}_dismissed"
                            await self._cleared([Change(alert, "cleared")])
                        await asyncio.sleep(DISMISS_SPACING)
                        return True
                    await asyncio.sleep(DISMISS_SPACING)
                    error = f"The relay answered: {ack.replace('_', ' ')}"
                    if ack == p.AckStatus.UID_GONE:
                        self.book.drop_binding(key, uid)
                        if connection := self.relays.get(key.relay_id):
                            await self.request_resync(connection, key.peer_id)
                        break
            return alert.status == "cleared"
        finally:
            if alert.status == "dismissing" and not alert.dismissed_by:
                alert.status = "active"
                alert.last_error = error
                alert.next_attempt_at = utcnow() + timedelta(seconds=5 * 4**alert.attempts)
                await self.audit(alert.user_id, "dismiss_failed", app_id=alert.app_id, error=error[:200])
            self.notify(alert.user_id)

    def _ranked(self, alert: Alert) -> list[SessionKey]:
        def score(key: SessionKey) -> tuple[float, float]:
            connection = self.relays[key.relay_id]
            state = connection.peers.get(key.peer_id)
            rssi = state.peer.rssi if state and state.peer.rssi is not None else -100
            return (-rssi, time.monotonic() - connection.last_seen)

        return sorted((k for k in alert.bindings if k.relay_id in self.relays), key=score)

    async def _command(self, key: SessionKey, uid: int, label: str) -> str:
        connection = self.relays.get(key.relay_id)
        if connection is None:
            return "offline"
        command = p.Dismiss(
            cmd_id=utcnow().strftime("%H%M%S%f") + key.session_id[:16], peer_id=key.peer_id,
            session_id=key.session_id, uid=uid, expected_label=label,
        )  # fmt: skip
        started = time.monotonic()
        ack = await self.ask(connection, command, ACK_TIMEOUT)
        if ack is None:
            return "offline" if self.relays.get(key.relay_id) is not connection else "timeout"
        connection.latency_ms = (time.monotonic() - started) * 1000
        return ack.status

    async def ask(self, connection: RelayConnection, command: Any, seconds: float) -> p.CommandAck | None:
        """Sends a command and waits for its answer. None if the relay left or took too long."""
        future: asyncio.Future[p.CommandAck] = asyncio.get_running_loop().create_future()
        connection.pending[command.cmd_id] = future
        try:
            await connection.send(command)
            done, _ = await asyncio.wait({future}, timeout=seconds)
            return future.result() if done and not future.cancelled() else None
        except Exception:
            return None
        finally:
            connection.pending.pop(command.cmd_id, None)

    # --- Housekeeping and live updates ---

    async def prune(self, now: datetime) -> None:
        async with self._write_lock, self.db() as db:
            for user in self.users.values():
                if user.history_retention_days:
                    cutoff = now - timedelta(days=user.history_retention_days)
                    await db.execute(
                        delete(HistoryEntry).where(HistoryEntry.user_id == user.id, HistoryEntry.created_at < cutoff)
                    )
                    await db.execute(delete(AiDecision).where(AiDecision.user_id == user.id, AiDecision.at < cutoff))
            await db.execute(delete(AuditEvent).where(AuditEvent.at < now - timedelta(days=90)))
            await db.commit()

    def subscribe(self, user_id: str) -> asyncio.Queue[str]:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=1)
        self._listeners[user_id].add(queue)
        return queue

    def unsubscribe(self, user_id: str, queue: asyncio.Queue[str]) -> None:
        self._listeners[user_id].discard(queue)

    def notify(self, user_id: str) -> None:
        """Tells open browsers to refresh. One waiting signal is enough."""
        if self.mqtt and (user := self.users.get(user_id)):
            count = sum(a.user_id == user_id for a in self.book.alerts.values())
            self.mqtt.count(user.username, count if user.mqtt_enabled else None)
        for queue in self._listeners.get(user_id, ()):
            if queue.empty():
                queue.put_nowait("changed")
