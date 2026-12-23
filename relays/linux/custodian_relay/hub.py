"""The connection to the hub: address, pairing and messages."""

import asyncio
import ipaddress
import json
import logging
import random
import socket
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlsplit

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, WebSocketException

from . import __name__ as package
from .session import Link, Session, Timing

log = logging.getLogger("custodian.relay")
VERSION = "0.1.0"
FINAL = {
    4401: "The hub no longer knows this relay. Pair it again.",
    4403: "The hub needs an https:// address.",
    4409: "Another relay is using this pairing. Pair this one again.",
    4426: "The hub needs a different version of this relay.",
}


class HubError(Exception):
    """Something the user must fix. The message says what."""


def parse_address(text: str) -> str:
    text = text.strip()
    text = (text if "://" in text else "http://" + text).rstrip("/")
    try:
        url = urlsplit(text)
        valid = url.scheme in ("http", "https") and url.hostname and not url.username and not url.query
        _ = url.port
    except ValueError:
        valid = False
    if not valid:
        raise HubError("Enter the hub's address, such as http://192.168.1.20:8080")
    return text


def is_private(address: str) -> bool:
    ip = ipaddress.ip_address(address.partition("%")[0])
    ip = getattr(ip, "ipv4_mapped", None) or ip
    tailscale = ip.version == 4 and ip in ipaddress.ip_network("100.64.0.0/10")
    return ip.is_loopback or ip.is_link_local or tailscale or (ip.is_private and not ip.is_unspecified)


def require_safe(hub: str) -> None:
    """Stops the token and alerts from crossing the internet unencrypted."""
    url = urlsplit(hub)
    if url.scheme == "https":
        return
    found = socket.getaddrinfo(url.hostname, url.port or 80, type=socket.SOCK_STREAM)
    if not all(is_private(str(entry[4][0])) for entry in found):
        raise HubError("This hub is on the public internet, so its address must start with https://")


def pair(hub: str, code: str, name: str) -> str:
    """Swaps a one-time code for this relay's own token."""
    require_safe(hub)
    body = json.dumps({"code": code.strip(), "name": name[:64], "relay_type": "linux"}).encode()
    request = urllib.request.Request(hub + "/api/pair", body, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.load(response)["token"]
    except urllib.error.HTTPError as e:
        try:
            detail = json.load(e)["detail"]
        except (ValueError, KeyError):
            detail = "That address didn't answer like a hub."
        raise HubError(str(detail)) from e
    except (ValueError, KeyError) as e:
        raise HubError("That address didn't answer like a hub.") from e
    except OSError as e:
        raise HubError("Can't reach a hub at that address.") from e


class Relay:
    """Keeps the hub connection open and runs a session for each connected phone.

    Alerts are never stored: after any interruption, a new ANCS session replays them.
    """

    def __init__(self, hub: str, token: str, timing: Timing | None = None, first_retry: float = 1) -> None:
        self.hub, self.token, self.timing, self.first_retry = hub, token, timing or Timing(), first_retry
        self.links: dict[str, Link] = {}
        self.failed: dict[str, asyncio.Event] = {}
        self.sessions: dict[str, tuple[Session, asyncio.Task[None]]] = {}
        self.socket: ClientConnection | None = None

    async def serve_phone(self, link: Link) -> None:
        """Serves a phone until cancelled. Returns if the phone stops working."""
        failed = asyncio.Event()
        self.links[link.peer_id], self.failed[link.peer_id] = link, failed
        try:
            if self.socket:
                self._start_session(link)
            await failed.wait()
        finally:
            del self.links[link.peer_id], self.failed[link.peer_id]
            await self._stop_sessions(link.peer_id)
            await self.send({"type": "peer.disconnected", "peer_id": link.peer_id})

    def _start_session(self, link: Link) -> None:
        session = Session(link, self.send, self.timing)

        async def run() -> None:
            try:
                offset = await link.utc_offset()
                peer = {"type": "peer.connected", "peer_id": link.peer_id, "name": link.name[:128]}
                await self.send({**peer, "rssi": link.rssi, "utc_offset_minutes": offset})
                await session.run()
            except Exception as e:
                log.warning("Phone session failed: %s", type(e).__name__)
                self.failed[link.peer_id].set()

        self.sessions[link.peer_id] = session, asyncio.create_task(run())

    async def _stop_sessions(self, *peers: str) -> None:
        tasks = [self.sessions.pop(peer)[1] for peer in peers if peer in self.sessions]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def send(self, message: dict[str, Any]) -> None:
        if self.socket:
            try:
                await self.socket.send(json.dumps(message, ensure_ascii=False))
            except ConnectionClosed:
                pass  # The receive loop notices and connects again.

    async def run(self) -> None:
        """Stays connected. Raises HubError if the hub refuses this relay for good."""
        delay = self.first_retry
        while True:
            try:
                if await self._connect_once():
                    delay = self.first_retry
            except (OSError, WebSocketException, TimeoutError) as e:
                log.info("Can't reach the hub (%s)", type(e).__name__)
            await asyncio.sleep(delay * random.uniform(0.75, 1.25))
            delay = min(60, delay * 2)

    async def _connect_once(self) -> bool:
        await asyncio.to_thread(require_safe, self.hub)
        headers = {"Authorization": f"Bearer {self.token}"}
        address = "ws" + self.hub.removeprefix("http") + "/ws/relay"
        welcomed = False
        # The library's own pings notice a dead connection.
        async with connect(
            address, additional_headers=headers, max_size=65536, user_agent_header=package, open_timeout=15
        ) as ws:
            hello = {"type": "relay.hello", "protocol_version": 1, "relay_type": "linux"}
            await ws.send(json.dumps({**hello, "firmware_version": VERSION, "max_peers": 7}))
            pings = None
            try:
                async for raw in ws:
                    message = json.loads(raw)
                    if message.get("type") == "hub.welcome" and not welcomed:
                        welcomed, self.socket = True, ws
                        pings = asyncio.create_task(self._ping(message.get("heartbeat_seconds", 20)))
                        log.info("Connected to the hub")
                        for link in self.links.values():
                            self._start_session(link)
                    else:
                        await self._handle(message)
            except ConnectionClosed:
                pass  # The close code below says why.
            finally:
                if pings:
                    pings.cancel()
                self.socket = None
                await self._stop_sessions(*list(self.sessions))
            if ws.close_code in FINAL:
                raise HubError(FINAL[ws.close_code])
        return welcomed

    async def _ping(self, seconds: float) -> None:
        while True:
            await asyncio.sleep(max(5, min(50, seconds)))
            await self.send({"type": "ping"})

    async def _handle(self, message: dict[str, Any]) -> None:
        session = self.sessions.get(message.get("peer_id", ""), (None,))[0]
        match message.get("type"):
            case "ping":
                await self.send({"type": "pong"})
            case "cmd.resync" if session:
                session.resync(bool(message.get("immediate")))
            case "cmd.dismiss":
                if session:
                    fields = (message[k] for k in ("cmd_id", "session_id", "uid", "expected_label"))
                    session.dismiss(*fields)
                else:
                    ack = {"type": "cmd.ack", "cmd_id": message["cmd_id"], "status": "peer_disconnected"}
                    await self.send(ack)
