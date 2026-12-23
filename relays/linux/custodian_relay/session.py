"""Runs ANCS for one connected phone. It knows nothing about BlueZ, so it can be tested alone."""

import asyncio
import logging
import secrets
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from . import ancs

log = logging.getLogger("custodian.relay")
Send = Callable[[dict[str, Any]], Awaitable[None]]
MAX_TRIES = 3


class WriteError(Exception):
    """The phone refused a write, or could not be reached if there is no ATT code."""

    def __init__(self, code: int | None = None) -> None:
        super().__init__(f"0x{code:02X}" if code else "unreachable")
        self.code = code


class Link(Protocol):
    peer_id: str
    name: str
    rssi: int | None

    async def subscribe(self, on_source: Callable[[bytes], None], on_data: Callable[[bytes], None]) -> None:
        """Ends any earlier subscription, then subscribes to Data Source and Notification Source."""

    async def unsubscribe(self) -> None: ...
    async def write(self, command: bytes) -> None: ...
    async def utc_offset(self) -> int | None: ...


@dataclass(frozen=True)
class Timing:
    quiet: float = 3
    snapshot_limit: float = 15
    fetch_timeout: float = 5
    resync_interval: float = 30
    retry_after_failure: float = 300
    dismiss_spacing: float = 0.25


@dataclass
class Known:
    event: ancs.Event
    label: str | None = None
    announced: bool = False
    queued: bool = False
    tries: int = 0


class Session:
    """One loop does one thing at a time, so there is only ever one request in flight."""

    def __init__(self, link: Link, send: Send, timing: Timing = Timing()) -> None:
        self.link, self.send, self.timing = link, send, timing
        self.inputs: asyncio.Queue[Callable[[], Awaitable[None]]] = asyncio.Queue()
        self.alerts: dict[int, Known] = {}
        self.fetches: deque[int] = deque()
        self.dismissals: deque[tuple[str, str, int, str]] = deque()
        self.app_names: dict[str, str] = {}
        self.id = ""
        self.started = self.last_arrival = 0.0
        self.in_snapshot = self.fetch_failed = False
        self.resync_at: float | None = None
        self.answer: tuple[ancs.Assembler, asyncio.Future[dict[int, bytes]]] | None = None

    def dismiss(self, cmd_id: str, session_id: str, uid: int, label: str) -> None:
        async def add() -> None:
            self.dismissals.append((cmd_id, session_id, uid, label))

        self.inputs.put_nowait(add)

    def resync(self, immediate: bool) -> None:
        async def request() -> None:
            self._resync_after(0 if immediate else self.timing.resync_interval)

        self.inputs.put_nowait(request)

    async def run(self) -> None:
        """Runs until cancelled. Raises if the phone refuses the subscription."""
        try:
            await self._start()
            while True:
                while not self.inputs.empty():
                    await self.inputs.get_nowait()()
                now = time.monotonic()
                if self.resync_at is not None and now >= self.resync_at:
                    await self._start()
                elif self.dismissals:  # These go first: the hub only waits 3 seconds.
                    await self._dismiss(*self.dismissals.popleft())
                elif self.fetches:
                    await self._fetch(self.fetches.popleft())
                else:
                    if self.in_snapshot and now - self.last_arrival >= self.timing.quiet:
                        await self._end_snapshot()
                    await self._wait()
                if self.in_snapshot and time.monotonic() - self.started >= self.timing.snapshot_limit:
                    self.fetch_failed = True
                    await self._end_snapshot()
        finally:
            await self.link.unsubscribe()

    async def _wait(self) -> None:
        times = [self.resync_at] if self.resync_at is not None else []
        if self.in_snapshot:
            times += [self.last_arrival + self.timing.quiet, self.started + self.timing.snapshot_limit]
        timeout = max(0, min(times) - time.monotonic()) if times else None
        try:
            handle = await asyncio.wait_for(self.inputs.get(), timeout)
        except TimeoutError:
            return
        await handle()

    async def _start(self) -> None:
        self.resync_at = None
        self.id = session = secrets.token_hex(8)
        self.alerts.clear()
        self.fetches.clear()
        self.app_names.clear()
        self.fetch_failed, self.in_snapshot = False, True
        self.started = time.monotonic()
        await self.send({"type": "snapshot.begin", "peer_id": self.link.peer_id, "session_id": session})

        def on_source(data: bytes) -> None:
            async def handle() -> None:
                event = ancs.parse_event(data)
                if session == self.id and event:  # It may have waited since an older session.
                    await self._on_event(event)

            self.inputs.put_nowait(handle)

        await self.link.subscribe(on_source, self._on_data)
        self.last_arrival = time.monotonic()

    async def _end_snapshot(self) -> None:
        self.in_snapshot = False
        end = {"type": "snapshot.end", "peer_id": self.link.peer_id, "session_id": self.id}
        await self.send({**end, "complete": not self.fetch_failed})
        log.info("Snapshot %s: %d alerts", "incomplete" if self.fetch_failed else "complete", len(self.alerts))
        if self.fetch_failed:
            self._resync_after(self.timing.retry_after_failure)

    def _resync_after(self, age: float) -> None:
        at = self.started + age
        self.resync_at = at if self.resync_at is None else min(at, self.resync_at)

    async def _on_event(self, event: ancs.Event) -> None:
        known = self.alerts.get(event.uid)
        if event.kind == ancs.REMOVED:
            if self.alerts.pop(event.uid, None) and known and known.announced:
                await self._send_removed(event.uid)
            return
        if known is None:
            known = self.alerts[event.uid] = Known(event)
            if event.flags & ancs.PRE_EXISTING:
                self.last_arrival = time.monotonic()
        elif event.kind == ancs.ADDED and known.announced:
            return  # iOS may announce an alert again. Only a change needs a new fetch.
        known.event, known.tries = event, 0
        self._queue(event.uid, known)

    def _queue(self, uid: int, known: Known) -> None:
        if not known.queued:
            known.queued = True
            self.fetches.append(uid)

    def _on_data(self, data: bytes) -> None:
        if self.answer is None or self.answer[1].done():
            return
        assembler, result = self.answer
        try:
            values = assembler.append(data)
        except ancs.BadAnswer as e:
            result.set_exception(e)
        else:
            if values is not None:
                result.set_result(values)

    async def _request(self, command: bytes, assembler: ancs.Assembler) -> dict[int, bytes]:
        result: asyncio.Future[dict[int, bytes]] = asyncio.get_running_loop().create_future()
        self.answer = assembler, result
        try:
            await self.link.write(command)
            return await asyncio.wait_for(result, self.timing.fetch_timeout)
        finally:
            self.answer = None
            if result.done() and not result.cancelled():
                result.exception()  # Marks it as seen, if the write failed first.

    async def _fetch(self, uid: int) -> None:
        known = self.alerts.get(uid)
        if known is None:
            return
        known.queued = False
        event, ids = known.event, ancs.attributes_for(known.event.flags)
        try:
            values = await self._request(ancs.get_attributes(uid, ids), ancs.Assembler.for_alert(uid, ids))
        except (WriteError, TimeoutError, ancs.BadAnswer) as e:
            if isinstance(e, WriteError) and e.code == ancs.INVALID_PARAMETER:  # It's gone.
                del self.alerts[uid]
                if known.announced:
                    await self._send_removed(uid)
                return
            known.tries += 1
            if known.tries < MAX_TRIES:
                self._queue(uid, known)
                return
            log.warning("Could not read an alert's text (%s)", type(e).__name__)
            self.fetch_failed = True
            if not self.in_snapshot:
                self._resync_after(self.timing.retry_after_failure)
            return

        app_id = ancs.text(values[ancs.APP_ID], 255)
        if app_id not in self.app_names:
            try:
                name = await self._request(ancs.get_app_name(app_id), ancs.Assembler.for_app_name(app_id))
                self.app_names[app_id] = ancs.text(name[0], 128)
            except (WriteError, TimeoutError, ancs.BadAnswer):
                self.app_names[app_id] = ""  # It is only for display.
        labels = {
            key: ancs.text(values[i], 64) if i in values else None
            for key, i in (("positive_label", ancs.POSITIVE_LABEL), ("negative_label", ancs.NEGATIVE_LABEL))
        }
        known.label = labels["negative_label"]
        await self.send(
            {
                "type": "ancs.event",
                "peer_id": self.link.peer_id,
                "session_id": self.id,
                "uid": uid,
                "event": "modified" if known.announced else "added",
                "flags": [name for bit, name in ancs.FLAGS.items() if event.flags & bit],
                "category": event.category,
                "app_id": app_id,
                "app_name": self.app_names[app_id],
                "title": ancs.text(values[ancs.TITLE], 128),
                "subtitle": ancs.text(values[ancs.SUBTITLE], 128),
                "message": ancs.text(values[ancs.MESSAGE], 512),
                "date": ancs.text(values[ancs.DATE], 32),
                **labels,
            }
        )
        known.announced = True

    async def _send_removed(self, uid: int) -> None:
        event = {"type": "ancs.event", "peer_id": self.link.peer_id, "session_id": self.id}
        await self.send({**event, "uid": uid, "event": "removed"})

    async def _dismiss(self, cmd_id: str, session_id: str, uid: int, label: str) -> None:
        known, detail = self.alerts.get(uid), ""
        if session_id != self.id:
            status = "stale_session"
        elif known is None:
            status = "uid_gone"
        # Checked here as well as in the hub. Nothing may ever decline a call.
        elif (
            known.event.category == ancs.INCOMING_CALL
            or not known.event.flags & ancs.NEGATIVE
            or not known.label
            or known.label != label
        ):
            status = "label_not_allowed"
        else:
            try:
                await self.link.write(ancs.dismiss(uid))
                status = "ok"
            except WriteError as e:
                gone = "uid_gone" if e.code == ancs.INVALID_PARAMETER else "error"
                status, detail = ("peer_disconnected", "") if e.code is None else (gone, str(e))
            await self.send({"type": "cmd.ack", "cmd_id": cmd_id, "status": status, "detail": detail})
            await asyncio.sleep(self.timing.dismiss_spacing)
            return
        await self.send({"type": "cmd.ack", "cmd_id": cmd_id, "status": status})
