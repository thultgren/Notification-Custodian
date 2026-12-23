from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select

from . import __version__
from . import protocol as p
from .accounts import router as accounts_router
from .ai_api import router as ai_router
from .api import Limits, router
from .config import Settings, is_private
from .db import Relay, User, make_engine, make_sessions, utcnow
from .engine import Hub, RelayConnection
from .mqtt import Publisher
from .security import digest, new_code

log = logging.getLogger("custodian")
CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


def migrate(connection) -> None:
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parent / "migrations").replace("%", "%%"))
    config.attributes["connection"] = connection
    command.upgrade(config, "head")


class NetworkPolicy:
    """Public mode needs TLS. Local mode allows plain connections from private addresses only.

    The scheme and client address are safe to use here: Uvicorn only takes them from
    forwarded headers when the request comes from a trusted proxy.
    """

    def __init__(self, app, settings: Settings) -> None:
        self.app, self.settings = app, settings

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] in ("http", "websocket"):
            secure = scope["scheme"] in ("https", "wss")
            host = scope["client"][0] if scope.get("client") else None
            public = self.settings.deployment_mode == "public"
            health = scope["path"] == "/healthz" and is_private(host)
            if not secure and not health and (public or not is_private(host)):
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": p.CloseCode.INSECURE})
                else:
                    await PlainTextResponse("This hub needs an HTTPS connection.", 403)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if settings.db_url.startswith("sqlite"):
            settings.data_dir.mkdir(parents=True, exist_ok=True)
        engine = make_engine(settings.db_url)
        async with engine.begin() as connection:
            await connection.run_sync(migrate)
        mqtt = Publisher(settings.mqtt_url, settings.mqtt_prefix) if settings.mqtt_url else None
        hub = Hub(make_sessions(engine), settings.secret, mqtt)
        app.state.hub = hub
        app.state.limits = Limits()
        app.state.setup_lock = asyncio.Lock()
        app.state.setup_code = ""
        async with hub.db() as db:
            fresh = not await db.scalar(select(func.count()).select_from(User))
        if fresh and settings.deployment_mode == "public":
            # Otherwise the first stranger to find a new public hub could own it.
            app.state.setup_code = new_code()
            log.warning("Setup code: %s", app.state.setup_code)
        await hub.start()
        yield
        await hub.stop()
        await engine.dispose()

    app = FastAPI(title="Notification Custodian", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.settings = settings
    app.include_router(router)
    app.include_router(ai_router)
    app.include_router(accounts_router)
    app.add_middleware(NetworkPolicy, settings=settings)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = CSP
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        if request.url.scheme == "https":
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, error: RequestValidationError) -> JSONResponse:
        # The default answer repeats the input, which could be a password.
        first = error.errors()[0]
        where = ".".join(str(x) for x in first["loc"][1:])
        text = first["msg"].removeprefix("Value error, ")
        return JSONResponse({"detail": f"{where}: {text}" if where else text}, 422)

    @app.get("/healthz")
    async def health() -> dict[str, bool]:
        return {"ok": True}

    @app.websocket("/ws/relay")
    async def relay_socket(socket: WebSocket) -> None:
        await serve_relay(app.state.hub, socket)

    if settings.static_dir and (settings.static_dir / "index.html").is_file():
        root = settings.static_dir
        app.mount("/assets", StaticFiles(directory=root / "assets"))

        @app.get("/{path:path}")
        async def page(path: str) -> FileResponse:
            if path.startswith(("api/", "ws/")):
                raise HTTPException(404)
            return FileResponse(root / "index.html", headers={"Cache-Control": "no-cache"})

    return app


async def serve_relay(hub: Hub, socket: WebSocket) -> None:
    await socket.accept()
    scheme, _, token = socket.headers.get("authorization", "").partition(" ")
    async with hub.db() as db:
        relay = await db.scalar(select(Relay).where(Relay.token_hash == digest(token)))
    if scheme.lower() != "bearer" or relay is None:
        await socket.close(p.CloseCode.BAD_TOKEN)
        return

    async def receive(seconds: float) -> p.RelayMessage | None:
        raw = await asyncio.wait_for(socket.receive_text(), seconds)
        if len(raw) > p.MAX_MESSAGE_BYTES:
            raise ValueError("message too long")
        return p.parse_relay_message(raw)

    async def send(message: p.Message) -> None:
        await socket.send_text(message.model_dump_json())

    async def close(code: int) -> None:
        try:
            await socket.close(code)
        except RuntimeError:
            pass  # It was closed already.

    connection = RelayConnection(relay.id, relay.user_id, relay.name, send, close)
    try:
        hello = await receive(10)
        if not isinstance(hello, p.RelayHello):
            raise ValueError("relay.hello must come first")
        if hello.protocol_version != p.PROTOCOL_VERSION:
            await close(p.CloseCode.UNSUPPORTED_VERSION)
            return
        await send(p.HubWelcome(relay_id=relay.id, server_time=utcnow().isoformat()))
        await hub.connect(connection, hello)
        while True:
            message = await receive(p.OFFLINE_SECONDS)
            if message is not None:
                await hub.handle(connection, message)
    except ValueError as e:
        # Don't log the message itself: it can hold notification text.
        log.warning("Relay %s sent a bad message (%s)", relay.id, type(e).__name__)
        await close(p.CloseCode.BAD_MESSAGE)
    except TimeoutError:
        await close(1001)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        await hub.disconnect(connection)
