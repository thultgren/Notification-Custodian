"""Passwords, two-step sign-in, and the people who share a hub.

Household members can't see each other's alerts, rules or phones. An admin can add and
remove people and let them reset a password, but has no other view into their accounts.
"""

from __future__ import annotations

import asyncio
import base64
import io
import secrets
from datetime import timedelta
from typing import Annotated, Any
from urllib.parse import quote

import segno
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .api import COOKIE, Account, Body, Db, HubDep, Me, add_account, client_ip, sign_in
from .db import AccessCode, AuditEvent, LoginSession, Phone, Relay, User, utcnow
from .protocol import CloseCode
from .providers import encrypt_key
from .security import digest, hash_password, keyed_digest, new_code, normalize_code, verify_password
from .two_step import check_second_step

INVITE_LIFETIME = timedelta(days=2)
RESET_LIFETIME = timedelta(hours=1)

router = APIRouter(prefix="/api")
Password = Annotated[str, Field(min_length=10, max_length=256)]


async def check_password(request: Request, user: User, password: str) -> None:
    limiter, key = request.app.state.limits.login, f"confirm:{user.id}"
    if limiter.blocked(key):
        raise HTTPException(429, "Too many attempts. Try again in 15 minutes")
    if not await asyncio.to_thread(verify_password, password, user.password_hash):
        limiter.fail(key)
        raise HTTPException(403, "Wrong password")


async def end_sessions(db: AsyncSession, user: User, keep: str = "") -> None:
    query = delete(LoginSession).where(LoginSession.user_id == user.id)
    await db.execute(query.where(LoginSession.token_hash != digest(keep)) if keep else query)


def audit(user: User, kind: str) -> AuditEvent:
    return AuditEvent(user_id=user.id, kind=kind, data={})


class Confirm(Body):
    password: str = Field(max_length=256)


class NewPassword(Confirm):
    new_password: Password


class Code(Body):
    code: str = Field(max_length=32)


@router.get("/account")
async def account(request: Request, user: Me, db: Db) -> dict[str, Any]:
    others = await db.scalar(
        select(func.count()).select_from(LoginSession).where(
            LoginSession.user_id == user.id, LoginSession.expires_at > utcnow(),
            LoginSession.token_hash != digest(request.cookies[COOKIE]),
        )
    )  # fmt: skip
    return {"two_step": user.totp_enabled, "recovery_codes": len(user.recovery_codes), "other_sessions": others}


@router.post("/account/password", status_code=204)
async def change_password(body: NewPassword, request: Request, user: Me, db: Db) -> None:
    await check_password(request, user, body.password)
    user.password_hash = await asyncio.to_thread(hash_password, body.new_password)
    await end_sessions(db, user, keep=request.cookies[COOKIE])
    db.add(audit(user, "password_changed"))
    await db.commit()


@router.delete("/account/other-sessions", status_code=204)
async def sign_out_others(request: Request, user: Me, db: Db) -> None:
    await end_sessions(db, user, keep=request.cookies[COOKIE])
    await db.commit()


@router.post("/account/two-step")
async def start_two_step(body: Confirm, request: Request, user: Me, db: Db, hub: HubDep) -> dict[str, str]:
    await check_password(request, user, body.password)
    if user.totp_enabled:
        raise HTTPException(409, "Two-step sign-in is already on")
    key = base64.b32encode(secrets.token_bytes(20)).decode()
    user.totp_secret, user.totp_last_step = encrypt_key(hub.secret, key), 0
    await db.commit()
    name = "Notification Custodian"
    uri = f"otpauth://totp/{quote(f'{name}:{user.username}')}?secret={key}&issuer={quote(name)}"
    image = io.BytesIO()
    segno.make(uri, error="m").save(image, kind="svg", scale=5, border=4, light="#fff")
    return {"key": key, "qr": "data:image/svg+xml;base64," + base64.b64encode(image.getvalue()).decode()}


@router.post("/account/two-step/confirm")
async def confirm_two_step(body: Code, request: Request, user: Me, db: Db, hub: HubDep) -> dict[str, list[str]]:
    if user.totp_enabled or not user.totp_secret:
        raise HTTPException(409, "Start again")
    limiter, key = request.app.state.limits.login, f"confirm:{user.id}"
    if limiter.blocked(key):
        raise HTTPException(429, "Too many attempts. Try again in 15 minutes")
    if not check_second_step(user, hub.secret, body.code):
        limiter.fail(key)
        raise HTTPException(403, "That code isn't right. Check that your phone's clock is correct")
    codes = [new_code() for _ in range(8)]
    user.totp_enabled = True
    user.recovery_codes = [keyed_digest(hub.secret, "recovery", normalize_code(c)) for c in codes]
    db.add(audit(user, "two_step_on"))
    await db.commit()
    return {"recovery_codes": codes}


def clear_two_step(user: User) -> None:
    user.totp_enabled, user.totp_secret, user.recovery_codes = False, "", []


@router.post("/account/two-step/off", status_code=204)
async def stop_two_step(body: Confirm, request: Request, user: Me, db: Db) -> None:
    await check_password(request, user, body.password)
    clear_two_step(user)
    db.add(audit(user, "two_step_off"))
    await db.commit()


# --- Household ---


def admin_only(user: Me) -> User:
    if user.role != "admin":
        raise HTTPException(403, "Only an admin can do this")
    return user


Admin = Annotated[User, Depends(admin_only)]


async def make_access_code(db: AsyncSession, secret: bytes, user_id: str | None) -> dict[str, Any]:
    """Without a user, the code invites someone new. With one, it resets their password."""
    code = new_code()
    expires = utcnow() + (RESET_LIFETIME if user_id else INVITE_LIFETIME)
    await db.execute(delete(AccessCode).where(AccessCode.expires_at < utcnow()))
    if user_id:
        await db.execute(delete(AccessCode).where(AccessCode.user_id == user_id))
    db.add(
        AccessCode(code_hash=keyed_digest(secret, "access", normalize_code(code)), user_id=user_id, expires_at=expires)
    )
    return {"code": code, "expires_at": expires}


async def take_access_code(request: Request, db: AsyncSession, secret: bytes, code: str) -> str | None:
    limiter, ip = request.app.state.limits.setup, client_ip(request)
    if limiter.blocked(ip):
        raise HTTPException(429, "Too many attempts. Try again in 15 minutes")
    hashed = keyed_digest(secret, "access", normalize_code(code))
    # Deleting and reading in one statement means that a code can only work once.
    found = (
        await db.execute(
            delete(AccessCode)
            .where(AccessCode.code_hash == hashed)
            .returning(AccessCode.user_id, AccessCode.expires_at)
        )
    ).first()
    if found is None or found.expires_at < utcnow():
        limiter.fail(ip)
        raise HTTPException(403, "This code is wrong or has expired")
    return found.user_id


@router.get("/household")
async def household(_: Admin, db: Db) -> list[dict[str, Any]]:
    def count(model: Any) -> Any:
        return select(func.count()).select_from(model).where(model.user_id == User.id).scalar_subquery()

    rows = await db.execute(select(User, count(Phone), count(Relay)).order_by(User.created_at))
    return [
        {"id": u.id, "username": u.username, "role": u.role, "two_step": u.totp_enabled, "phones": ph, "relays": r}
        for u, ph, r in rows
    ]


@router.post("/household/invites", status_code=201)
async def invite(user: Admin, db: Db, hub: HubDep) -> dict[str, Any]:
    result = await make_access_code(db, hub.secret, None)
    db.add(audit(user, "invite_made"))
    await db.commit()
    return result


async def other_member(db: AsyncSession, user_id: str, admin: User) -> User:
    row = await db.get(User, user_id)
    if row is None:
        raise HTTPException(404, "Not found")
    if row.id == admin.id:
        raise HTTPException(409, "Use this for other people only")
    return row


@router.post("/household/{user_id}/reset", status_code=201)
async def reset_member(user_id: str, user: Admin, db: Db, hub: HubDep) -> dict[str, Any]:
    member = await other_member(db, user_id, user)
    result = await make_access_code(db, hub.secret, member.id)
    db.add(audit(member, "password_reset_made"))
    await db.commit()
    return result


@router.delete("/household/{user_id}", status_code=204)
async def remove_member(user_id: str, user: Admin, db: Db, hub: HubDep) -> None:
    member = await other_member(db, user_id, user)
    relays = list(await db.scalars(select(Relay.id).where(Relay.user_id == member.id)))
    await db.delete(member)
    db.add(audit(user, "member_removed"))
    await db.commit()
    for live in [hub.relays[r] for r in relays if r in hub.relays]:
        await hub.disconnect(live)
        await live.close(CloseCode.BAD_TOKEN)
    await hub.reload_user(user_id)


class Join(Account):
    code: str = Field(max_length=32)


@router.post("/join")
async def join(body: Join, request: Request, response: Response, db: Db, hub: HubDep) -> dict[str, Any]:
    if await take_access_code(request, db, hub.secret, body.code) is not None:
        raise HTTPException(403, "This code resets a password. It can't make an account")
    user = await add_account(db, body, "member")
    await hub.reload_user(user.id)
    return await sign_in(request, response, db, user)


class Reset(Body):
    code: str = Field(max_length=32)
    password: Password


@router.post("/reset-password")
async def reset_password(body: Reset, request: Request, response: Response, db: Db, hub: HubDep) -> dict[str, Any]:
    user_id = await take_access_code(request, db, hub.secret, body.code)
    user = await db.get(User, user_id) if user_id else None
    if user is None:
        raise HTTPException(403, "This code invites someone new. It can't reset a password")
    user.password_hash = await asyncio.to_thread(hash_password, body.password)
    clear_two_step(user)
    await end_sessions(db, user)
    db.add(audit(user, "password_reset"))
    return await sign_in(request, response, db, user)
