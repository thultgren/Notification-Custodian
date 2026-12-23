"""The custodian-relay command."""

import argparse
import asyncio
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

from dbus_fast import DBusError

from . import bluez as bz
from .hub import HubError, Relay, pair, parse_address

CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "custodian-relay/config.json"
UNIT = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd/user/custodian-relay.service"


def save_config(config: dict[str, str]) -> None:
    CONFIG.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = CONFIG.with_suffix(".new")
    temporary.unlink(missing_ok=True)
    # Only this user may read the token.
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump(config, f)
    temporary.replace(CONFIG)


def load_config() -> dict[str, str]:
    try:
        return json.loads(CONFIG.read_text())
    except (OSError, ValueError):
        raise HubError("This relay isn't paired. Run: custodian-relay pair HUB CODE") from None


def pair_command(args: argparse.Namespace) -> int:
    hub = parse_address(args.hub)
    save_config({"hub": hub, "token": pair(hub, args.code, args.name)})
    print("Paired with the hub. Next, run: custodian-relay add-phone")
    return 0


async def run() -> int:
    config = load_config()
    relay = Relay(config["hub"], config["token"])
    bluez = await bz.Bluez.open()
    async with asyncio.TaskGroup() as group:
        group.create_task(relay.run())
        group.create_task(bz.serve(bluez, relay))
    return 0


async def add_phone() -> int:
    if await bz.add_phone(await bz.Bluez.open(), 180, print):
        print("Paired. On the iPhone, accept the request to share notifications.")
        print("Then claim the iPhone on the Relays page of the hub's web app.")
        return 0
    print("No iPhone paired within 3 minutes.")
    return 1


async def doctor() -> int:
    """Checks each thing that commonly goes wrong."""
    problems = 0

    def check(good: bool, what: str, fix: str = "") -> None:
        nonlocal problems
        problems += not good
        print(f"{'ok ' if good else 'FIX'} {what}" + (f"\n    {fix}" if not good else ""))

    tool = shutil.which("bluetoothctl")
    if tool:
        output = await asyncio.to_thread(subprocess.run, [tool, "--version"], capture_output=True, text=True)
        version = output.stdout.split()[-1:]
        numbers = tuple(int(n) for n in version[0].split(".") if n.isdigit()) if version else (0,)
        check(numbers >= (5, 56), f"BlueZ {'.'.join(map(str, numbers))}", "Use BlueZ 5.56 or later.")
    try:
        bluez = await bz.Bluez.open()
    except (DBusError, OSError) as e:
        check(False, f"BlueZ doesn't answer ({type(e).__name__})", "Try: sudo systemctl enable --now bluetooth")
        return 1
    try:
        adapter = bluez.adapter()
    except RuntimeError:
        check(False, "No Bluetooth adapter", "Plug one in, or turn it on in the BIOS.")
        return 1
    info = bluez.get(adapter, bz.ADAPTER)
    check(bool(info.get("Powered")), "Bluetooth is on", "Try: bluetoothctl power on")
    check(
        "peripheral" in info.get("Roles", []),
        "The adapter can advertise",
        "An iPhone can't find this adapter. Use another one.",
    )
    slots = bluez.get(adapter, "org.bluez.LEAdvertisingManager1")
    free = slots.get("SupportedInstances", 0) + slots.get("ActiveInstances", 0)
    check(free > 0, "There is room to advertise", "Another program is using it.")
    check(
        bz.le_only(),
        "Low Energy only",
        "On adapters that also do classic Bluetooth, an iPhone may connect the wrong way.\n"
        "    If alerts don't arrive, and nothing else here needs classic Bluetooth, set\n"
        "    ControllerMode = le in /etc/bluetooth/main.conf, then restart bluetooth.",
    )
    paired = [p for p, d in bluez.all(bz.DEVICE).items() if d.get("Paired")]
    ready = [p for p in paired if bz.BluezLink(bluez, p).ready]
    check(bool(paired), f"{len(paired)} paired devices", "Run: custodian-relay add-phone")
    check(
        bool(ready),
        f"{len(ready)} connected and sharing notifications",
        "On the iPhone, open Settings > Bluetooth, tap (i) next to this computer,\n"
        "    and turn on Share System Notifications.",
    )
    check(CONFIG.exists(), "Paired with a hub", "Run: custodian-relay pair HUB CODE")
    return 1 if problems else 0


def install_service() -> int:
    load_config()
    program = shutil.which("custodian-relay") or os.path.abspath(sys.argv[0])
    UNIT.parent.mkdir(parents=True, exist_ok=True)
    UNIT.write_text(
        "[Unit]\nDescription=Notification Custodian relay\n\n"
        f'[Service]\nExecStart="{program}" run\nRestart=always\nRestartSec=10\nRestartPreventExitStatus=3\n'
        "NoNewPrivileges=yes\n\n[Install]\nWantedBy=default.target\n"
    )
    print(f"Wrote {UNIT}. To start it, now and whenever this computer starts:\n")
    print("  systemctl --user daemon-reload")
    print("  systemctl --user enable --now custodian-relay")
    print("  loginctl enable-linger")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="custodian-relay", description="Linux relay for Notification Custodian")
    parser.add_argument("--verbose", action="store_true", help="show more in the log")
    commands = parser.add_subparsers(dest="command", required=True)
    pairing = commands.add_parser("pair", help="pair this computer with your hub")
    pairing.add_argument("hub", help="the hub's address, such as http://192.168.1.20:8080")
    pairing.add_argument("code", help="the code from Relays > Pair a relay in the web app")
    pairing.add_argument("--name", default=socket.gethostname(), help="what the hub calls this relay")
    commands.add_parser("add-phone", help="pair an iPhone with this computer")
    commands.add_parser("run", help="run the relay")
    commands.add_parser("doctor", help="look for common problems")
    commands.add_parser("install-service", help="start the relay with this computer")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO if args.verbose or args.command == "run" else logging.WARNING, format="%(message)s"
    )
    logging.getLogger("websockets").setLevel(logging.WARNING)

    try:
        match args.command:
            case "pair":
                code = pair_command(args)
            case "install-service":
                code = install_service()
            case "run":
                code = asyncio.run(run())
            case "add-phone":
                code = asyncio.run(add_phone())
            case _:
                code = asyncio.run(doctor())
    except* HubError as group:
        print(group.exceptions[0], file=sys.stderr)
        code = 3  # The service doesn't restart after this, because it can't help.
    except* (DBusError, OSError, RuntimeError) as group:
        print(f"Bluetooth problem: {group.exceptions[0]}", file=sys.stderr)
        code = 1
    except* KeyboardInterrupt:
        code = 0
    sys.exit(code)
