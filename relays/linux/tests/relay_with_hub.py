"""The relay with a fake phone and a real hub. Controlled by hub/backend/tests/test_relays.py.

Usage: relay_with_hub.py HUB CODE. Commands arrive as lines on standard input.
"""

import asyncio
import sys

from fake_phone import Alert, FakeLink, FakePhone

from custodian_relay.hub import HubError, Relay, pair, parse_address
from custodian_relay.session import Timing


async def main() -> None:
    hub = parse_address(sys.argv[1])
    relay = Relay(
        hub, await asyncio.to_thread(pair, hub, sys.argv[2], "Fake Linux"), Timing(quiet=0.1), first_retry=0.1
    )
    phone = FakePhone()

    async def run() -> None:
        try:
            await relay.run()
        except HubError as e:
            print("status", e, flush=True)

    running, serving = asyncio.create_task(run()), asyncio.create_task(relay.serve_phone(FakeLink(phone)))
    while line := await asyncio.to_thread(sys.stdin.readline):
        match line.rstrip("\n").split("|"):
            case ["add", app, title, message, label, category]:
                phone.add(Alert(app, title, message, label, int(category)))
            case ["clear", title]:
                phone.remove(next(a for a in phone.alerts if a.title == title))
            case ["leave"]:
                serving.cancel()
                await asyncio.gather(serving, return_exceptions=True)
            case ["return"]:
                serving = asyncio.create_task(relay.serve_phone(FakeLink(phone)))
            case ["actions"]:
                print("actions", ",".join(phone.actions), flush=True)
    running.cancel()
    serving.cancel()
    await asyncio.gather(running, serving, return_exceptions=True)


asyncio.run(main())
