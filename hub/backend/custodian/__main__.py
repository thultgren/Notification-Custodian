import argparse
import asyncio
import logging

import uvicorn
from sqlalchemy import select

from .accounts import make_access_code
from .app import create_app
from .config import Settings
from .db import User, make_engine, make_sessions
from .protocol import MAX_MESSAGE_BYTES


async def reset_password(settings: Settings, username: str) -> None:
    """For someone who is locked out. Whoever can run this can read the database anyway."""
    engine = make_engine(settings.db_url)
    async with make_sessions(engine)() as db:
        user_id = await db.scalar(select(User.id).where(User.username == username))
        if user_id is None:
            raise SystemExit(f"There is no user named {username}.")
        code = (await make_access_code(db, settings.secret, user_id))["code"]
        await db.commit()
    await engine.dispose()
    print(f'Code: {code}\nChoose "I have a code" on the sign-in page. It works once, for an hour.')


def main() -> None:
    parser = argparse.ArgumentParser(prog="custodian-hub", description="Runs the hub, unless you choose a command.")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("reset-password", help="make a code that sets a new password").add_argument("username")
    arguments = parser.parse_args()
    if arguments.command == "reset-password":
        return asyncio.run(reset_password(Settings(), arguments.username))
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    # httpx logs full URLs, and webhook URLs often hold secrets.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = Settings()
    proxies = [x.strip() for x in settings.trusted_proxies.split(",") if x.strip()]
    uvicorn.run(
        create_app(settings), host=settings.host, port=settings.port, proxy_headers=bool(proxies),
        forwarded_allow_ips=proxies, ws_max_size=MAX_MESSAGE_BYTES, access_log=False, server_header=False,
        timeout_graceful_shutdown=5,
    )  # fmt: skip


if __name__ == "__main__":
    main()
