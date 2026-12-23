"""The REST API for AI: providers, decisions to review, suggestions and the Rule Assistant."""

from __future__ import annotations

from dataclasses import asdict
from datetime import timedelta
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException
from pydantic import Field, model_validator
from sqlalchemy import select, update

from . import providers
from .ai import (
    KEPT_BY_USER,
    Blocked,
    Prepared,
    crystallize,
    draft_rule,
    load_provider,
    past_decision,
    prepare,
)  # fmt: skip
from .api import Body, Db, HubDep, Me, owned, past_alert
from .db import AiDecision, AiProvider, AuditEvent, HistoryEntry, RuleRow, User, new_id, utcnow
from .engine import Hub
from .providers import Provider, ProviderError
from .rules import AI_TTL

router = APIRouter(prefix="/api/ai")


class ProviderBody(Body):
    name: str = Field(min_length=1, max_length=64)
    kind: Literal["openai", "anthropic", "gemini"]
    base_url: str = Field(default="", max_length=500)
    model: str = Field(min_length=1, max_length=200)
    api_key: str | None = Field(default=None, max_length=500, repr=False)  # None keeps the saved key.
    local: bool = False

    @model_validator(mode="after")
    def check(self) -> ProviderBody:
        if self.base_url:
            try:
                parts = urlsplit(self.base_url)
                valid = parts.scheme in ("http", "https") and parts.hostname and not (parts.username or parts.query)
            except ValueError:
                valid = False
            if not valid:
                raise ValueError("the address must look like https://example.com/v1")
        if self.local and (self.kind != "openai" or not self.base_url):
            raise ValueError("only an OpenAI-compatible server at your own address can be local")
        return self


def provider_error(error: ProviderError) -> HTTPException:
    text = str(error)
    return HTTPException(502, f"{text}: {error.detail}" if error.detail else f"{text}.")


async def provider_json(hub: Hub, row: AiProvider) -> dict[str, Any]:
    provider = load_provider(row, hub.secret)
    return {
        "id": row.id, "name": row.name, "kind": row.kind, "base_url": row.base_url, "model": row.model,
        "local": row.local, "has_key": bool(provider.api_key), "key_lost": bool(row.api_key and not provider.api_key),
        "verified_local": await providers.is_local(provider),
    }  # fmt: skip


async def user_provider(db: Any, hub: Hub, provider_id: str, user: User) -> Provider:
    return load_provider(await owned(db, AiProvider, provider_id, user), hub.secret)


@router.get("/providers")
async def list_providers(user: Me, db: Db, hub: HubDep) -> list[dict[str, Any]]:
    rows = await db.scalars(select(AiProvider).where(AiProvider.user_id == user.id).order_by(AiProvider.created_at))
    return [await provider_json(hub, row) for row in rows]


async def save(row: AiProvider, body: ProviderBody, user: User, db: Any, hub: Hub) -> dict[str, Any]:
    moved = (row.kind, row.base_url) != (body.kind, body.base_url)
    if body.api_key is not None:
        row.api_key = providers.encrypt_key(hub.secret, body.api_key)
    elif moved:
        row.api_key = ""  # A key must never go to an address that it wasn't entered for.
    row.name, row.kind, row.base_url = body.name, body.kind, body.base_url
    row.model, row.local, row.updated_at = body.model, body.local, utcnow()
    db.add(row)
    db.add(AuditEvent(user_id=user.id, kind="ai_provider_saved", data={"provider_id": row.id, "kind": row.kind}))
    await db.commit()
    await hub.reload_user(user.id)
    return await provider_json(hub, row)


@router.post("/providers", status_code=201)
async def create_provider(body: ProviderBody, user: Me, db: Db, hub: HubDep) -> dict[str, Any]:
    return await save(AiProvider(id=new_id(), user_id=user.id, api_key=""), body, user, db, hub)


@router.put("/providers/{provider_id}")
async def update_provider(provider_id: str, body: ProviderBody, user: Me, db: Db, hub: HubDep) -> dict[str, Any]:
    return await save(await owned(db, AiProvider, provider_id, user), body, user, db, hub)


@router.delete("/providers/{provider_id}", status_code=204)
async def delete_provider(provider_id: str, user: Me, db: Db, hub: HubDep) -> None:
    row = await owned(db, AiProvider, provider_id, user)
    rules = await db.scalars(select(RuleRow).where(RuleRow.user_id == user.id))
    used_by = [r.body["name"] for r in rules if r.body.get("provider_id") == provider_id]
    if user.ai_catch_all and user.ai_catch_all["provider_id"] == provider_id:
        used_by.append("AI for everything else")
    if used_by:
        raise HTTPException(409, f"This provider is still used by: {', '.join(used_by)}")
    await db.delete(row)
    db.add(AuditEvent(user_id=user.id, kind="ai_provider_deleted", data={"provider_id": provider_id}))
    await db.commit()
    await hub.reload_user(user.id)


@router.post("/providers/models")
async def models(body: ProviderBody, user: Me, db: Db, hub: HubDep, provider_id: str | None = None) -> list[str]:
    """Lists models for a provider that may not be saved yet."""
    key = body.api_key or ""
    if body.api_key is None and provider_id:
        saved = await user_provider(db, hub, provider_id, user)
        if (saved.kind, saved.base_url) == (body.kind, body.base_url):
            key = saved.api_key
    try:
        return await providers.list_models(
            Provider("", body.name, body.kind, body.model, body.base_url, key, body.local)
        )
    except ProviderError as e:
        raise provider_error(e) from None


EXAMPLE = Prepared(
    {
        "app": "Lose It!", "app_id": "com.fitnow.loseit", "category": "Health and fitness",
        "arrived": "Monday 19:00", "title": "Time to log dinner", "subtitle": "", "message": "Don't break your streak!",
    }
)  # fmt: skip


@router.post("/providers/{provider_id}/test")
async def test_provider(provider_id: str, user: Me, db: Db, hub: HubDep) -> dict[str, Any]:
    """Asks about a made-up alert, so it is safe with any provider."""
    provider = await user_provider(db, hub, provider_id, user)
    try:
        verdict = await hub.triage.classify(user.id, provider, "Dismiss reminders to log food.", None, False, EXAMPLE)
    except ProviderError as e:
        raise provider_error(e) from None
    return asdict(verdict)


class TryBody(Body):
    alert_id: str
    provider_id: str
    instructions: str = Field(default="", max_length=2000)
    send: bool = False


@router.post("/try")
async def try_alert(body: TryBody, user: Me, db: Db, hub: HubDep) -> dict[str, Any]:
    """Shows exactly what a model would see for a live alert and, if asked, what it answers."""
    alert = hub.book.alerts.get(body.alert_id)
    if alert is None or alert.user_id != user.id:
        raise HTTPException(404, "This alert is already gone")
    provider = await user_provider(db, hub, body.provider_id, user)
    config = hub.users[user.id]
    privacy = hub.policy(config, alert.app_id, alert.category)
    try:
        prepared = await prepare(alert, privacy, provider, config.redact_words, hub.phones[alert.phone_id].zone)
    except Blocked as e:
        return {"blocked": str(e), "sent": None, "verdict": None}
    verdict = None
    if body.send:
        try:
            verdict = asdict(await hub.triage.classify(user.id, provider, body.instructions, AI_TTL, False, prepared))
        except ProviderError as e:
            raise provider_error(e) from None
    return {"blocked": "", "sent": prepared.data, "verdict": verdict}


@router.get("/usage")
async def usage(user: Me, hub: HubDep) -> dict[str, Any]:
    row = await hub.triage.usage(user.id)
    return {"calls": row.calls, "input_tokens": row.input_tokens, "output_tokens": row.output_tokens}


# --- Decisions ---


@router.get("/decisions")
async def decisions(user: Me, db: Db, hub: HubDep, review: bool = False) -> list[dict[str, Any]]:
    query = (
        select(AiDecision, HistoryEntry)
        .outerjoin(HistoryEntry, HistoryEntry.id == AiDecision.alert_id)
        .where(AiDecision.user_id == user.id)
        .order_by(AiDecision.at.desc())
        .limit(100)
    )
    if review:
        query = query.where(AiDecision.needs_review, AiDecision.verdict.is_(None))
    names = (
        "id", "alert_id", "app_id", "app_name", "rule_name", "provider_name", "model", "action", "ttl_minutes",
        "confidence", "reason", "needs_review", "verdict", "at",
    )  # fmt: skip
    result = []
    for row, entry in await db.execute(query):
        live = hub.book.alerts.get(row.alert_id)
        text = live or entry
        result.append(
            {n: getattr(row, n) for n in names}
            | {"live": live is not None, "title": text and text.title, "message": text and text.message}
        )
    return result


class VerdictBody(Body):
    verdict: Literal["keep", "dismiss"]


@router.post("/decisions/{decision_id}/verdict", status_code=204)
async def review(decision_id: str, body: VerdictBody, user: Me, db: Db, hub: HubDep) -> None:
    """Records what the user would have done, and does it if the alert is still there."""
    row = await owned(db, AiDecision, decision_id, user)
    # Later answers about the same alert are the same question.
    await db.execute(
        update(AiDecision)
        .where(AiDecision.user_id == user.id, AiDecision.fingerprint == row.fingerprint)
        .values(verdict=body.verdict)
    )
    await db.commit()
    alert = hub.book.alerts.get(row.alert_id)
    if alert is None:
        return
    if body.verdict == "keep":
        if alert.ai is not None:
            alert.ai = KEPT_BY_USER
            await hub.decide_again(alert)
    elif alert.status == "active":
        if reason := hub.dismiss_block(hub.users[user.id], alert):
            raise HTTPException(409, reason)
        if not await hub.dismiss(alert, "manual"):
            raise HTTPException(502, alert.last_error or "The dismissal failed")


# --- Rules from AI. The user has to save them. ---


@router.get("/suggestions")
async def suggestions(user: Me, db: Db, hub: HubDep) -> list[dict[str, Any]]:
    rows = await db.execute(
        select(AiDecision, HistoryEntry)
        .join(HistoryEntry, HistoryEntry.id == AiDecision.alert_id)
        .where(AiDecision.user_id == user.id, AiDecision.at > utcnow() - timedelta(days=90))
        .order_by(AiDecision.at.desc())
        .limit(2000)
    )
    latest: dict[str, Any] = {}
    for row, entry in rows:
        if row.alert_id not in latest:
            latest[row.alert_id] = past_decision(row, past_alert(entry))
    found = crystallize([p for p in latest.values() if p], hub.users[user.id].rules)
    return [
        {"rule": s.rule.model_dump(mode="json"), "matched": s.matched, "agreed": s.agreed, "total": s.total}
        for s in found
    ]


class DraftBody(Body):
    provider_id: str
    request: str = Field(min_length=3, max_length=1000)


@router.post("/draft-rule")
async def draft(body: DraftBody, user: Me, db: Db, hub: HubDep) -> dict[str, Any]:
    """Turns a request into a rule for the editor. Sends the request and app names, but no alerts."""
    provider = await user_provider(db, hub, body.provider_id, user)
    config = hub.users[user.id]
    apps = {a.app_id: (a.app_name, a.category) for a in hub.book.alerts.values() if a.user_id == user.id}
    past = select(HistoryEntry.app_id, HistoryEntry.app_name, HistoryEntry.category).where(
        HistoryEntry.user_id == user.id
    )
    for app_id, name, category in await db.execute(past.distinct().limit(500)):
        apps.setdefault(app_id, (name, category))
    # Which apps someone uses is private too.
    allowed = {"cloud_allowed", "local_only"} if await providers.is_local(provider) else {"cloud_allowed"}
    known = [(a, n) for a, (n, c) in apps.items() if hub.policy(config, a, c).ai in allowed]
    try:
        rule, problem = await draft_rule(hub.triage, user.id, provider, body.request, sorted(known)[:200])
    except ProviderError as e:
        raise provider_error(e) from None
    return {"rule": rule.model_dump(mode="json") if rule else None, "problem": problem}
