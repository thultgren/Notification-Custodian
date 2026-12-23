"""The REST API for the web app. Every query is limited to the signed-in user."""

from __future__ import annotations

import asyncio
import hmac
from datetime import datetime, timedelta
from itertools import chain
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from . import __version__
from .alerts import Alert
from .db import (
    AiDecision,
    AiProvider,
    AuditEvent,
    HistoryEntry,
    LoginSession,
    PairingCode,
    Phone,
    PhoneAlias,
    PrivacyPolicy,
    Relay,
    RuleRow,
    User,
    utcnow,
)
from .engine import Hub
from .privacy import LEVELS, PRESETS, SCOPES, preset
from .protocol import CloseCode
from .rules import AI_TTL, Match, RuleBody
from .security import (
    RateLimiter,
    digest,
    hash_password,
    keyed_digest,
    new_code,
    new_token,
    normalize_code,
    verify_password,
)
from .two_step import check_second_step
from .updates import MAX_FIRMWARE_BYTES, install, read_firmware

SESSION_LIFETIME = timedelta(days=30)
PAIRING_LIFETIME = timedelta(minutes=10)
COOKIE = "custodian_session"

router = APIRouter(prefix="/api")


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def check_timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except Exception:
        raise ValueError("unknown time zone") from None
    return value


class Limits:
    def __init__(self) -> None:
        self.login = RateLimiter(10, 900)
        self.pairing = RateLimiter(10, 600)
        self.pairing_total = RateLimiter(100, 600)
        self.setup = RateLimiter(10, 900)


def get_hub(request: Request) -> Hub:
    return request.app.state.hub


async def get_db(request: Request):
    async with request.app.state.hub.db() as db:
        yield db


HubDep = Annotated[Hub, Depends(get_hub)]
Db = Annotated[AsyncSession, Depends(get_db)]


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def csrf_for(request: Request, token: str) -> str:
    return keyed_digest(request.app.state.hub.secret, "csrf", token)


async def current_user(request: Request, db: Db) -> User:
    token = request.cookies.get(COOKIE, "")
    row = await db.get(LoginSession, digest(token)) if token else None
    if row is None or row.expires_at < utcnow():
        raise HTTPException(401, "Sign in first")
    if request.method not in ("GET", "HEAD") and not hmac.compare_digest(
        request.headers.get("x-csrf-token", "").encode(), csrf_for(request, token).encode()
    ):
        raise HTTPException(403, "The page is out of date. Reload it and try again")
    user = await db.get(User, row.user_id)
    if user is None:
        raise HTTPException(401, "Sign in first")
    return user


Me = Annotated[User, Depends(current_user)]


# --- Setup and sign-in ---


class Account(Body):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=10, max_length=256)
    timezone: str = "UTC"
    history_enabled: bool = False
    history_retention_days: int | None = Field(default=30, ge=1, le=3650)
    privacy_preset: Literal["strict", "balanced", "open"] = "balanced"
    _zone = field_validator("timezone")(check_timezone)


class Setup(Account):
    setup_code: str = ""


class Login(Body):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)
    code: str = Field(default="", max_length=32)


async def add_account(db: AsyncSession, body: Account, role: str) -> User:
    if await db.scalar(select(User.id).where(func.lower(User.username) == body.username.lower())):
        raise HTTPException(409, "That username is taken")
    user = User(
        username=body.username, password_hash=await asyncio.to_thread(hash_password, body.password), role=role,
        timezone=body.timezone, history_enabled=body.history_enabled,
        history_retention_days=body.history_retention_days,
    )  # fmt: skip
    db.add(user)
    await db.flush()
    add_preset(db, user.id, body.privacy_preset, set())
    await db.commit()
    return user


def me_json(request: Request, user: User, token: str) -> dict[str, Any]:
    return {
        "username": user.username, "role": user.role, "timezone": user.timezone,
        "history_enabled": user.history_enabled, "history_retention_days": user.history_retention_days,
        "global_dry_run": user.global_dry_run, "dismiss_labels": user.dismiss_labels,
        "ai_catch_all": user.ai_catch_all, "ai_daily_limit": user.ai_daily_limit, "redact_words": user.redact_words,
        "mqtt_enabled": user.mqtt_enabled, "mqtt_available": request.app.state.hub.mqtt is not None,
        "csrf_token": csrf_for(request, token), "version": __version__,
    }  # fmt: skip


async def sign_in(request: Request, response: Response, db: AsyncSession, user: User) -> dict[str, Any]:
    token = new_token()
    db.add(LoginSession(token_hash=digest(token), user_id=user.id, expires_at=utcnow() + SESSION_LIFETIME))
    await db.execute(delete(LoginSession).where(LoginSession.expires_at < utcnow()))
    await db.commit()
    response.set_cookie(
        COOKIE, token, max_age=int(SESSION_LIFETIME.total_seconds()), httponly=True, samesite="lax",
        secure=request.url.scheme == "https",
    )  # fmt: skip
    return me_json(request, user, token)


@router.get("/status")
async def status(request: Request, db: Db) -> dict[str, Any]:
    needs_setup = not await db.scalar(select(func.count()).select_from(User))
    return {"needs_setup": needs_setup, "needs_setup_code": needs_setup and bool(request.app.state.setup_code)}


@router.post("/setup")
async def setup(body: Setup, request: Request, response: Response, db: Db, hub: HubDep) -> dict[str, Any]:
    limits: Limits = request.app.state.limits
    if limits.setup.blocked(client_ip(request)):
        raise HTTPException(429, "Too many attempts. Try again later")
    async with request.app.state.setup_lock:
        if await db.scalar(select(func.count()).select_from(User)):
            raise HTTPException(409, "Setup is already done")
        expected = request.app.state.setup_code
        if expected and not hmac.compare_digest(normalize_code(body.setup_code), normalize_code(expected)):
            limits.setup.fail(client_ip(request))
            raise HTTPException(403, "Wrong setup code. It is in the hub's log")
        user = await add_account(db, body, "admin")
    await hub.reload_user(user.id)
    return await sign_in(request, response, db, user)


@router.post("/login")
async def login(body: Login, request: Request, response: Response, db: Db) -> dict[str, Any]:
    limiter = request.app.state.limits.login
    keys = (f"ip:{client_ip(request)}", f"user:{body.username.casefold()}")
    if any(limiter.blocked(k) for k in keys):
        raise HTTPException(429, "Too many attempts. Try again in 15 minutes")
    user = await db.scalar(select(User).where(User.username == body.username))
    if not await asyncio.to_thread(verify_password, body.password, user.password_hash if user else None):
        for key in keys:
            limiter.fail(key)
        raise HTTPException(401, "Wrong username or password")
    assert user
    if user.totp_enabled:
        if not body.code:
            raise HTTPException(403, "Enter the code from your authenticator app")
        if not check_second_step(user, request.app.state.hub.secret, body.code):
            for key in keys:
                limiter.fail(key)
            raise HTTPException(403, "That code isn't right")
    limiter.reset(keys[0])
    return await sign_in(request, response, db, user)


@router.post("/logout", status_code=204)
async def logout(request: Request, response: Response, user: Me, db: Db) -> None:
    await db.execute(delete(LoginSession).where(LoginSession.token_hash == digest(request.cookies[COOKIE])))
    await db.commit()
    response.delete_cookie(COOKIE)


@router.get("/me")
async def me(request: Request, user: Me) -> dict[str, Any]:
    return me_json(request, user, request.cookies[COOKIE])


class CatchAll(Body):
    provider_id: str = Field(max_length=32)
    instructions: str = Field(min_length=1, max_length=2000)
    ttl_minutes: int = Field(default=AI_TTL, ge=1, le=60 * 24 * 365)


class SettingsPatch(Body):
    timezone: str | None = None
    history_enabled: bool | None = None
    history_retention_days: int | None = Field(default=None, ge=1, le=3650)
    global_dry_run: bool | None = None
    dismiss_labels: list[Annotated[str, Field(min_length=1, max_length=64)]] | None = Field(default=None, max_length=20)
    mqtt_enabled: bool | None = None
    ai_catch_all: CatchAll | None = None
    ai_daily_limit: int | None = Field(default=None, ge=0, le=100_000)
    redact_words: list[Annotated[str, Field(min_length=2, max_length=64)]] | None = Field(default=None, max_length=200)

    @field_validator("timezone")
    @classmethod
    def zone(cls, value: str | None) -> str | None:
        return check_timezone(value) if value else None


@router.patch("/settings")
async def patch_settings(body: SettingsPatch, request: Request, user: Me, db: Db, hub: HubDep) -> dict[str, Any]:
    if body.ai_catch_all:
        await owned(db, AiProvider, body.ai_catch_all.provider_id, user)
    for name in body.model_fields_set:
        value = getattr(body, name)
        # None means keep history forever, or no catch-all.
        if value is None and name not in ("history_retention_days", "ai_catch_all"):
            continue
        if name == "ai_catch_all" and value:
            value = value.model_dump()
        setattr(user, name, value)
    db.add(AuditEvent(user_id=user.id, kind="settings", data={"changed": sorted(body.model_fields_set)}))
    await db.commit()
    await hub.reload_user(user.id)
    return me_json(request, user, request.cookies[COOKIE])


# --- Alerts ---


def alert_json(hub: Hub, alert: Alert) -> dict[str, Any]:
    user = hub.users[alert.user_id]
    d = alert.decision
    return {
        "id": alert.id, "phone_id": alert.phone_id, "phone_name": hub.phones[alert.phone_id].name,
        "app_id": alert.app_id, "app_name": alert.app_name, "title": alert.title, "subtitle": alert.subtitle,
        "message": alert.message, "category": alert.category, "created_at": alert.created_at,
        "status": alert.status, "reachable": bool(alert.bindings), "last_error": alert.last_error,
        "dismiss_block": hub.dismiss_block(user, alert) if alert.bindings else "No relay can reach this phone",
        "dry_run_logged": alert.dry_run_logged,
        "decision": {
            "action": d.action, "rule_id": d.rule_id, "rule_name": d.rule_name, "expires_at": d.expires_at,
            "dry_run": d.dry_run, "reason": d.reason,
            "ai": None if alert.ai_key is None else alert.ai_state,
        },
    }  # fmt: skip


@router.get("/alerts")
async def alerts(user: Me, hub: HubDep) -> list[dict[str, Any]]:
    mine = [a for a in hub.book.alerts.values() if a.user_id == user.id]
    return [alert_json(hub, a) for a in sorted(mine, key=lambda a: a.created_at, reverse=True)]


@router.post("/alerts/{alert_id}/dismiss")
async def dismiss_alert(alert_id: str, user: Me, hub: HubDep) -> dict[str, Any]:
    alert = hub.book.alerts.get(alert_id)
    if alert is None or alert.user_id != user.id:
        raise HTTPException(404, "This alert is already gone")
    if alert.status == "dismissing":
        raise HTTPException(409, "This alert is already being dismissed")
    if reason := hub.dismiss_block(hub.users[user.id], alert):
        raise HTTPException(409, reason)
    if not await hub.dismiss(alert, "manual"):
        raise HTTPException(502, alert.last_error or "The dismissal failed")
    return {"ok": True}


@router.get("/events")
async def events(request: Request, user: Me, hub: HubDep) -> StreamingResponse:
    async def stream():
        queue = hub.subscribe(user.id)
        try:
            yield "event: changed\ndata: {}\n\n"
            while not await request.is_disconnected():
                try:
                    await asyncio.wait_for(queue.get(), timeout=15)
                    yield "event: changed\ndata: {}\n\n"
                    await asyncio.sleep(0.2)  # Group bursts, such as a snapshot.
                except TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            hub.unsubscribe(user.id, queue)

    return StreamingResponse(
        stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )


# --- History ---


@router.get("/history")
async def history(
    user: Me, db: Db, q: Annotated[str, Query(max_length=100)] = "", app_id: Annotated[str, Query(max_length=255)] = "",
    digest_only: bool = False, before: datetime | None = None, limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[dict[str, Any]]:  # fmt: skip
    query = select(HistoryEntry).where(HistoryEntry.user_id == user.id)
    if q:
        columns = (HistoryEntry.title, HistoryEntry.subtitle, HistoryEntry.message, HistoryEntry.app_id)
        query = query.where(or_(*(c.icontains(q, autoescape=True) for c in columns)))
    if app_id:
        query = query.where(HistoryEntry.app_id == app_id)
    if digest_only:
        query = query.where(HistoryEntry.digest)
    if before:
        query = query.where(HistoryEntry.created_at < before)
    names = (
        "id", "app_id", "app_name", "title", "subtitle", "message", "created_at", "resolved_at", "resolution",
        "digest", "dry_run", "rule_name",
    )  # fmt: skip
    rows = await db.scalars(query.order_by(HistoryEntry.created_at.desc()).limit(limit))
    return [{n: getattr(row, n) for n in names} for row in rows]


@router.delete("/history", status_code=204)
async def delete_history(user: Me, db: Db) -> None:
    await db.execute(delete(HistoryEntry).where(HistoryEntry.user_id == user.id))
    await db.execute(delete(AiDecision).where(AiDecision.user_id == user.id))
    db.add(AuditEvent(user_id=user.id, kind="history_deleted", data={}))
    await db.commit()


@router.get("/audit")
async def audit(user: Me, db: Db) -> list[dict[str, Any]]:
    rows = await db.scalars(
        select(AuditEvent).where(AuditEvent.user_id == user.id).order_by(AuditEvent.id.desc()).limit(200)
    )
    return [{"id": r.id, "at": r.at, "kind": r.kind, "data": r.data} for r in rows]


# --- Rules ---


async def owned(db: AsyncSession, model: Any, row_id: str, user: User) -> Any:
    row = await db.get(model, row_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(404, "Not found")
    return row


def rule_json(row: RuleRow) -> dict[str, Any]:
    return {"id": row.id, **row.body}


async def apply_rule(db: AsyncSession, user: User, row: RuleRow, body: RuleBody) -> None:
    if body.phone_id:
        await owned(db, Phone, body.phone_id, user)
    if body.action == "ask_ai":
        await owned(db, AiProvider, body.provider_id, user)
    row.body, row.phone_id = body.model_dump(mode="json"), body.phone_id
    db.add(row)
    db.add(AuditEvent(user_id=user.id, kind="rule_saved", data={"rule_id": row.id, "action": body.action}))
    await db.commit()


@router.get("/rules")
async def rules(user: Me, db: Db) -> list[dict[str, Any]]:
    rows = await db.scalars(
        select(RuleRow).where(RuleRow.user_id == user.id).order_by(RuleRow.priority, RuleRow.created_at)
    )
    return [rule_json(r) for r in rows]


@router.post("/rules", status_code=201)
async def create_rule(body: RuleBody, user: Me, db: Db, hub: HubDep, first: bool = False) -> dict[str, Any]:
    end = func.min if first else func.max
    edge = await db.scalar(select(end(RuleRow.priority)).where(RuleRow.user_id == user.id)) or 0
    row = RuleRow(user_id=user.id, priority=edge + (-1 if first else 1))
    await apply_rule(db, user, row, body)
    await hub.reload_user(user.id)
    return rule_json(row)


class Order(Body):
    ids: list[str]


@router.put("/rules/order", status_code=204)
async def order_rules(body: Order, user: Me, db: Db, hub: HubDep) -> None:
    rows = {r.id: r for r in await db.scalars(select(RuleRow).where(RuleRow.user_id == user.id))}
    if len(body.ids) != len(rows) or set(body.ids) != set(rows):
        raise HTTPException(409, "The rules have changed. Reload the page and try again")
    for priority, rule_id in enumerate(body.ids):
        rows[rule_id].priority = priority
    await db.commit()
    await hub.reload_user(user.id)


@router.put("/rules/{rule_id}")
async def update_rule(rule_id: str, body: RuleBody, user: Me, db: Db, hub: HubDep) -> dict[str, Any]:
    row = await owned(db, RuleRow, rule_id, user)
    await apply_rule(db, user, row, body)
    await hub.reload_user(user.id)
    return rule_json(row)


@router.delete("/rules/{rule_id}", status_code=204)
async def delete_rule(rule_id: str, user: Me, db: Db, hub: HubDep) -> None:
    await db.delete(await owned(db, RuleRow, rule_id, user))
    db.add(AuditEvent(user_id=user.id, kind="rule_deleted", data={"rule_id": rule_id}))
    await db.commit()
    await hub.reload_user(user.id)


def past_alert(row: HistoryEntry) -> Alert:
    return Alert(
        phone_id=row.phone_id, user_id=row.user_id, app_id=row.app_id, app_name=row.app_name, title=row.title,
        subtitle=row.subtitle, message=row.message, category=row.category, created_at=row.created_at,
        received_at=row.created_at, fingerprint="", id=row.id,
    )  # fmt: skip


class MatchTest(Body):
    match: Match
    phone_id: str | None = None


@router.post("/rules/test")
async def test_match(body: MatchTest, user: Me, db: Db, hub: HubDep) -> dict[str, Any]:
    """Tries a match on live alerts and on the last 500 in history."""

    def result(alert: Alert) -> dict[str, Any]:
        return {
            "app_id": alert.app_id, "title": alert.title, "message": alert.message, "created_at": alert.created_at,
        }  # fmt: skip

    def matches(alert: Alert) -> bool:
        phone = hub.phones.get(alert.phone_id)
        return bool(phone) and body.phone_id in (None, alert.phone_id) and body.match.matches(alert, phone.zone)

    live = [a for a in hub.book.alerts.values() if a.user_id == user.id]
    rows = await db.scalars(
        select(HistoryEntry).where(HistoryEntry.user_id == user.id).order_by(HistoryEntry.created_at.desc()).limit(500)
    )
    past = [past_alert(r) for r in rows if r.id not in hub.book.alerts]
    found = [a for a in live + past if matches(a)]
    return {"tested": len(live) + len(past), "matched": len(found), "examples": [result(a) for a in found[:20]]}


# --- Privacy ---


class PolicyBody(Body):
    scope: Literal["app", "pattern", "category", "default"]
    key: str = Field(default="", max_length=255)
    storage: Literal["none", "metadata_only", "full"] | None = None
    ai: Literal["none", "local_only", "cloud_allowed"] | None = None
    redaction: Literal["on", "off"] | None = None
    automatic_dismissal: Literal["blocked", "allowed"] | None = None

    @model_validator(mode="after")
    def check(self) -> PolicyBody:
        if (self.scope == "default") != (self.key == ""):
            raise ValueError("only the default policy has no key")
        if self.scope == "pattern" and ("*" not in self.key or any(c in self.key for c in "?[]")):
            raise ValueError("a pattern needs a * and can't use ? or [ ]")
        if self.scope == "category" and not (self.key.isdigit() and int(self.key) < 12):
            raise ValueError("a category is a number from 0 to 11")
        return self


def add_preset(db: AsyncSession, user_id: str, name: str, skip: set[tuple[str, str]]) -> None:
    for row in preset(name):
        if (row.scope, row.key) not in skip:
            db.add(
                PrivacyPolicy(
                    user_id=user_id, scope=row.scope, key=row.key, storage=row.storage, ai=row.ai,
                    redaction=row.redaction, automatic_dismissal=row.automatic_dismissal, from_preset=True,
                )
            )  # fmt: skip


def policy_json(row: PrivacyPolicy) -> dict[str, Any]:
    return {n: getattr(row, n) for n in ("id", "scope", "key", *LEVELS, "from_preset")}


async def beyond_policy(db: AsyncSession, hub: Hub, user: User) -> dict[str, list[Any]]:
    """Finds saved history that the current settings wouldn't store. Settings can get stricter later."""
    found: dict[str, list[Any]] = {"none": [], "metadata_only": []}
    mine = HistoryEntry.user_id == user.id
    for app_id, category in await db.execute(select(HistoryEntry.app_id, HistoryEntry.category).where(mine).distinct()):
        storage = hub.policy(hub.users[user.id], app_id, category).storage
        if storage in found:
            found[storage].append(and_(mine, HistoryEntry.app_id == app_id, HistoryEntry.category == category))
    text = or_(HistoryEntry.title.is_not(None), HistoryEntry.subtitle.is_not(None), HistoryEntry.message.is_not(None))
    found["metadata_only"] = [and_(where, text) for where in found["metadata_only"]]
    return found


@router.post("/privacy/clean-history", status_code=204)
async def clean_history(user: Me, db: Db, hub: HubDep) -> None:
    found = await beyond_policy(db, hub, user)
    for where in found["none"]:
        await db.execute(delete(AiDecision).where(AiDecision.alert_id.in_(select(HistoryEntry.id).where(where))))
        await db.execute(delete(HistoryEntry).where(where))
    for where in found["metadata_only"]:
        ids = select(HistoryEntry.id).where(where)
        await db.execute(update(AiDecision).where(AiDecision.alert_id.in_(ids)).values(reason=None))
        await db.execute(update(HistoryEntry).where(where).values(title=None, subtitle=None, message=None))
    db.add(AuditEvent(user_id=user.id, kind="history_cleaned", data={}))
    await db.commit()


@router.get("/privacy")
async def privacy(user: Me, db: Db, hub: HubDep) -> dict[str, Any]:
    beyond = 0
    for where in chain.from_iterable((await beyond_policy(db, hub, user)).values()):
        beyond += await db.scalar(select(func.count()).select_from(HistoryEntry).where(where)) or 0
    rows = list(await db.scalars(select(PrivacyPolicy).where(PrivacyPolicy.user_id == user.id)))
    rows.sort(key=lambda r: (-SCOPES.index(r.scope), r.key.casefold()))
    return {"policies": [policy_json(r) for r in rows], "levels": LEVELS, "presets": PRESETS, "history_beyond": beyond}


@router.put("/privacy")
async def save_policy(body: PolicyBody, user: Me, db: Db, hub: HubDep) -> dict[str, Any]:
    row = await db.scalar(
        select(PrivacyPolicy).where(
            PrivacyPolicy.user_id == user.id, PrivacyPolicy.scope == body.scope, PrivacyPolicy.key == body.key
        )
    ) or PrivacyPolicy(user_id=user.id, scope=body.scope, key=body.key)
    for name in LEVELS:
        setattr(row, name, getattr(body, name))
    row.from_preset = False
    db.add(row)
    await db.commit()
    await hub.reload_user(user.id)
    return policy_json(row)


@router.delete("/privacy/{policy_id}", status_code=204)
async def delete_policy(policy_id: str, user: Me, db: Db, hub: HubDep) -> None:
    row = await owned(db, PrivacyPolicy, policy_id, user)
    if row.scope == "default":
        raise HTTPException(409, "The default can be changed but not deleted")
    await db.delete(row)
    await db.commit()
    await hub.reload_user(user.id)


class PresetBody(Body):
    preset: Literal["strict", "balanced", "open"]


@router.post("/privacy/preset", status_code=204)
async def apply_preset(body: PresetBody, user: Me, db: Db, hub: HubDep) -> None:
    """Replaces the last preset. Policies that the user wrote stay, except for the default."""
    mine = PrivacyPolicy.user_id == user.id
    replaced = or_(PrivacyPolicy.from_preset, PrivacyPolicy.scope == "default")
    await db.execute(delete(PrivacyPolicy).where(mine, replaced))
    kept = await db.execute(select(PrivacyPolicy.scope, PrivacyPolicy.key).where(mine))
    add_preset(db, user.id, body.preset, {(r.scope, r.key) for r in kept})
    await db.commit()
    await hub.reload_user(user.id)


@router.get("/privacy/effective")
async def effective(user: Me, hub: HubDep, app_id: str, category: int = 0) -> dict[str, Any]:
    result = hub.policy(hub.users[user.id], app_id, category)
    return {name: {"value": getattr(result, name), "from": result.sources[name]} for name in LEVELS}


# --- Relays and phones ---


class PairBody(Body):
    code: str = Field(max_length=32)
    name: str = Field(min_length=1, max_length=64)
    relay_type: Literal["windows", "esp32", "linux", "simulated"]


@router.post("/pairing-codes", status_code=201)
async def create_code(request: Request, user: Me, db: Db) -> dict[str, Any]:
    code = new_code()
    await db.execute(delete(PairingCode).where(or_(PairingCode.user_id == user.id, PairingCode.expires_at < utcnow())))
    expires = utcnow() + PAIRING_LIFETIME
    code_hash = keyed_digest(request.app.state.hub.secret, "pairing", normalize_code(code))
    db.add(PairingCode(code_hash=code_hash, user_id=user.id, expires_at=expires))
    await db.commit()
    return {"code": code, "expires_at": expires}


@router.post("/pair", status_code=201)
async def pair(body: PairBody, request: Request, db: Db, hub: HubDep) -> dict[str, Any]:
    """Called by a relay, not a browser. Swaps a one-time code for the relay's own token."""
    limits: Limits = request.app.state.limits
    ip = client_ip(request)
    if limits.pairing.blocked(ip) or limits.pairing_total.blocked("all"):
        raise HTTPException(429, "Too many attempts. Try again in 10 minutes")
    code_hash = keyed_digest(hub.secret, "pairing", normalize_code(body.code))
    # Deleting and reading in one statement means that a code can only work once.
    row = (
        await db.execute(
            delete(PairingCode)
            .where(PairingCode.code_hash == code_hash)
            .returning(PairingCode.user_id, PairingCode.expires_at)
        )
    ).first()
    if row is None or row.expires_at < utcnow():
        await db.commit()
        limits.pairing.fail(ip)
        limits.pairing_total.fail("all")
        raise HTTPException(403, "This code is wrong or has expired")
    token = new_token()
    relay = Relay(user_id=row.user_id, name=body.name, relay_type=body.relay_type, token_hash=digest(token))
    db.add(relay)
    await db.flush()
    db.add(AuditEvent(user_id=row.user_id, kind="relay_paired", data={"relay_id": relay.id}))
    await db.commit()
    hub.notify(row.user_id)
    return {"relay_id": relay.id, "token": token}


@router.get("/relays")
async def relays(user: Me, db: Db, hub: HubDep) -> list[dict[str, Any]]:
    result = []
    for row in await db.scalars(select(Relay).where(Relay.user_id == user.id).order_by(Relay.created_at)):
        live = hub.relays.get(row.id)
        aliases = {a.peer_id: a for a in await db.scalars(select(PhoneAlias).where(PhoneAlias.relay_id == row.id))}
        peers = []
        for peer_id, alias in aliases.items():
            state = live.peers.get(peer_id) if live else None
            session = next((s for k, s in hub.book.sessions.items() if k[:2] == (row.id, peer_id)), None)
            peers.append(
                {
                    "peer_id": peer_id, "name": alias.peer_name, "phone_id": alias.phone_id,
                    "connected": state is not None, "rssi": state.peer.rssi if state else None,
                    "last_seen_at": alias.last_seen_at, "snapshot": session.snapshot if session else None,
                }
            )  # fmt: skip
        result.append(
            {
                "id": row.id, "name": row.name, "relay_type": row.relay_type, "firmware_version": row.firmware_version,
                "online": live is not None, "last_seen_at": row.last_seen_at,
                "latency_ms": live.latency_ms if live else None, "peers": peers,
                "can_update": live is not None and "update" in live.features, "update": hub.updates.get(row.id),
            }
        )  # fmt: skip
    return result


class Rename(Body):
    name: str = Field(min_length=1, max_length=64)


@router.patch("/relays/{relay_id}", status_code=204)
async def rename_relay(relay_id: str, body: Rename, user: Me, db: Db) -> None:
    (await owned(db, Relay, relay_id, user)).name = body.name
    await db.commit()


@router.post("/relays/{relay_id}/firmware", status_code=202)
async def update_relay(relay_id: str, request: Request, user: Me, db: Db, hub: HubDep) -> dict[str, str]:
    await owned(db, Relay, relay_id, user)
    live = hub.relays.get(relay_id)
    if live is None or "update" not in live.features:
        raise HTTPException(409, "This relay can't be updated from here right now")
    if hub.updates.get(relay_id, {}).get("state") in ("sending", "restarting"):
        raise HTTPException(409, "This relay is updating already")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_FIRMWARE_BYTES:
            raise HTTPException(413, "This file is too big to be relay firmware")
    try:
        firmware = read_firmware(bytes(data), live.board)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    hub.updates[relay_id] = {"state": "sending", "detail": "", "version": firmware.version}
    hub.spawn(install(hub, live, firmware))
    return {"version": firmware.version}


@router.get("/relay/firmware")
async def download_firmware(request: Request, db: Db, hub: HubDep) -> Response:
    """Called by a relay, with its own token."""
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    relay = await db.scalar(select(Relay).where(Relay.token_hash == digest(token)))
    if scheme.lower() != "bearer" or relay is None:
        raise HTTPException(401, "Unknown relay")
    firmware = hub.firmware.get(relay.id)
    if firmware is None:
        raise HTTPException(404, "There is no update for this relay")
    return Response(firmware.data, media_type="application/octet-stream")


@router.delete("/relays/{relay_id}", status_code=204)
async def revoke_relay(relay_id: str, user: Me, db: Db, hub: HubDep) -> None:
    await db.delete(await owned(db, Relay, relay_id, user))
    db.add(AuditEvent(user_id=user.id, kind="relay_revoked", data={"relay_id": relay_id}))
    await db.commit()
    hub.updates.pop(relay_id, None)
    if live := hub.relays.get(relay_id):
        await hub.disconnect(live)
        await live.close(CloseCode.BAD_TOKEN)


class PhoneBody(Body):
    name: str = Field(min_length=1, max_length=64)
    timezone: str
    _zone = field_validator("timezone")(check_timezone)


@router.get("/phones")
async def phones(user: Me, db: Db, hub: HubDep) -> list[dict[str, Any]]:
    rows = await db.scalars(select(Phone).where(Phone.user_id == user.id).order_by(Phone.created_at))
    result = []
    for row in rows:
        config = hub.phones.get(row.id)
        offset = config.offset_minutes if config else None
        home = utcnow().astimezone(ZoneInfo(row.timezone)).utcoffset()
        traveling = offset is not None and home != timedelta(minutes=offset)
        result.append(
            {"id": row.id, "name": row.name, "timezone": row.timezone, "offset_minutes": offset, "traveling": traveling}
        )
    return result


@router.post("/phones", status_code=201)
async def create_phone(body: PhoneBody, user: Me, db: Db, hub: HubDep) -> dict[str, Any]:
    row = Phone(user_id=user.id, name=body.name, timezone=body.timezone)
    db.add(row)
    await db.commit()
    await hub.reload_user(user.id)
    return {"id": row.id, "name": row.name, "timezone": row.timezone}


@router.put("/phones/{phone_id}", status_code=204)
async def update_phone(phone_id: str, body: PhoneBody, user: Me, db: Db, hub: HubDep) -> None:
    row = await owned(db, Phone, phone_id, user)
    row.name, row.timezone = body.name, body.timezone
    await db.commit()
    await hub.reload_user(user.id)


@router.delete("/phones/{phone_id}", status_code=204)
async def delete_phone(phone_id: str, user: Me, db: Db, hub: HubDep) -> None:
    row = await owned(db, Phone, phone_id, user)
    links = list(await db.scalars(select(PhoneAlias).where(PhoneAlias.phone_id == phone_id)))
    await db.delete(row)
    await db.commit()
    await hub.reload_user(user.id)
    for alias in links:
        await hub.link_phone(alias.relay_id, alias.peer_id, None)


class LinkBody(Body):
    relay_id: str
    peer_id: str
    phone_id: str | None


@router.put("/phone-links", status_code=204)
async def link_phone(body: LinkBody, user: Me, db: Db, hub: HubDep) -> None:
    """Says which phone a relay's peer is. Until then, the hub drops its alerts."""
    await owned(db, Relay, body.relay_id, user)
    if body.phone_id:
        await owned(db, Phone, body.phone_id, user)
    alias = await db.scalar(
        select(PhoneAlias).where(PhoneAlias.relay_id == body.relay_id, PhoneAlias.peer_id == body.peer_id)
    )
    if alias is None:
        raise HTTPException(404, "This relay hasn't seen that phone")
    alias.phone_id = body.phone_id
    try:
        await db.commit()
    except IntegrityError:
        raise HTTPException(409, "That phone was just deleted") from None
    await hub.link_phone(body.relay_id, body.peer_id, body.phone_id)
    hub.notify(user.id)
