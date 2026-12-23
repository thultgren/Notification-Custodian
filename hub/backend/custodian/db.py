from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Index, MetaData, String, UniqueConstraint, event, false
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator


class UtcDateTime(TypeDecorator[datetime]):
    """SQLite drops time zones, so store UTC and put the zone back when reading."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        return value.astimezone(UTC).replace(tzinfo=None) if value else None

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        return value.replace(tzinfo=UTC) if value else None


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return uuid.uuid4().hex


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s",
            "pk": "pk_%(table_name)s",
        }
    )
    type_annotation_map = {datetime: UtcDateTime, dict[str, Any]: JSON, list[str]: JSON}  # noqa: RUF012


def user_key() -> Mapped[str]:
    return mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str]
    role: Mapped[str] = mapped_column(String(16), default="member")
    timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    history_enabled: Mapped[bool] = mapped_column(default=False)
    history_retention_days: Mapped[int | None] = mapped_column(default=30)
    global_dry_run: Mapped[bool] = mapped_column(default=True)
    dismiss_labels: Mapped[list[str]] = mapped_column(default=lambda: ["Clear"])
    ai_catch_all: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    ai_daily_limit: Mapped[int] = mapped_column(default=200, server_default="200")
    redact_words: Mapped[list[str]] = mapped_column(default=list, server_default="[]")
    mqtt_enabled: Mapped[bool] = mapped_column(default=False, server_default=false())
    totp_secret: Mapped[str] = mapped_column(default="", server_default="")  # Encrypted.
    totp_enabled: Mapped[bool] = mapped_column(default=False, server_default=false())
    totp_last_step: Mapped[int] = mapped_column(default=0, server_default="0")
    recovery_codes: Mapped[list[str]] = mapped_column(default=list, server_default="[]")  # Hashes.
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class AccessCode(Base):
    """Invites someone new, or resets one person's password if it has a user_id."""

    __tablename__ = "access_codes"
    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    expires_at: Mapped[datetime]


class LoginSession(Base):
    __tablename__ = "sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = user_key()
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    expires_at: Mapped[datetime]


class Relay(Base):
    __tablename__ = "relays"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = user_key()
    name: Mapped[str] = mapped_column(String(64))
    relay_type: Mapped[str] = mapped_column(String(16))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    firmware_version: Mapped[str] = mapped_column(String(32), default="")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_seen_at: Mapped[datetime | None]


class PairingCode(Base):
    __tablename__ = "pairing_codes"
    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = user_key()
    expires_at: Mapped[datetime]


class Phone(Base):
    __tablename__ = "phones"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = user_key()
    name: Mapped[str] = mapped_column(String(64))
    timezone: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class PhoneAlias(Base):
    """How one relay sees one phone. Without a phone_id, the user hasn't claimed it yet."""

    __tablename__ = "phone_aliases"
    __table_args__ = (UniqueConstraint("relay_id", "peer_id"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    relay_id: Mapped[str] = mapped_column(ForeignKey("relays.id", ondelete="CASCADE"))
    peer_id: Mapped[str] = mapped_column(String(64))
    peer_name: Mapped[str] = mapped_column(String(128), default="")
    phone_id: Mapped[str | None] = mapped_column(ForeignKey("phones.id", ondelete="CASCADE"), index=True)
    last_seen_at: Mapped[datetime] = mapped_column(default=utcnow)


class PrivacyPolicy(Base):
    __tablename__ = "privacy_policies"
    __table_args__ = (UniqueConstraint("user_id", "scope", "key"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = user_key()
    scope: Mapped[str] = mapped_column(String(16))
    key: Mapped[str] = mapped_column(String(255), default="")
    storage: Mapped[str | None] = mapped_column(String(16))
    ai: Mapped[str | None] = mapped_column(String(16))
    redaction: Mapped[str | None] = mapped_column(String(16))
    automatic_dismissal: Mapped[str | None] = mapped_column(String(16))
    from_preset: Mapped[bool] = mapped_column(default=False)


class RuleRow(Base):
    __tablename__ = "rules"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = user_key()
    phone_id: Mapped[str | None] = mapped_column(ForeignKey("phones.id", ondelete="CASCADE"))
    priority: Mapped[int]
    body: Mapped[dict[str, Any]]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class ActiveAlert(Base):
    """Lets alerts keep their identity through a hub restart. Never holds text: relays send that again."""

    __tablename__ = "active_notifications"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[str] = user_key()
    phone_id: Mapped[str] = mapped_column(ForeignKey("phones.id", ondelete="CASCADE"))
    app_id: Mapped[str] = mapped_column(String(255))
    app_name: Mapped[str] = mapped_column(String(128), default="")
    category: Mapped[int] = mapped_column(default=0)
    fingerprint: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime]
    received_at: Mapped[datetime]
    dry_run_logged: Mapped[bool] = mapped_column(default=False)


class HistoryEntry(Base):
    __tablename__ = "notification_history"
    __table_args__ = (Index("ix_history_user_created", "user_id", "created_at"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    phone_id: Mapped[str] = mapped_column(ForeignKey("phones.id", ondelete="CASCADE"))
    app_id: Mapped[str] = mapped_column(String(255))
    app_name: Mapped[str] = mapped_column(String(128), default="")
    title: Mapped[str | None]
    subtitle: Mapped[str | None]
    message: Mapped[str | None]
    category: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime]
    resolved_at: Mapped[datetime | None]
    resolution: Mapped[str | None] = mapped_column(String(32))
    digest: Mapped[bool] = mapped_column(default=False)
    dry_run: Mapped[bool] = mapped_column(default=False)
    rule_id: Mapped[str | None] = mapped_column(String(32))
    rule_name: Mapped[str | None] = mapped_column(String(100))


class AiProvider(Base):
    __tablename__ = "ai_providers"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = user_key()
    name: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(16))
    base_url: Mapped[str] = mapped_column(String(500), default="")
    model: Mapped[str] = mapped_column(String(200))
    api_key: Mapped[str] = mapped_column(default="")  # Encrypted. See providers.py.
    local: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class AiDecision(Base):
    """What a model decided. The reason can quote the alert, so it follows the storage setting."""

    __tablename__ = "ai_decisions"
    __table_args__ = (Index("ix_ai_decisions_cache", "user_id", "fingerprint"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    phone_id: Mapped[str] = mapped_column(ForeignKey("phones.id", ondelete="CASCADE"))
    alert_id: Mapped[str] = mapped_column(String(32), index=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    rule_id: Mapped[str] = mapped_column(String(32))
    rule_name: Mapped[str] = mapped_column(String(100))
    rule_version: Mapped[str] = mapped_column(String(16))
    provider_name: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(200))
    app_id: Mapped[str] = mapped_column(String(255))
    app_name: Mapped[str] = mapped_column(String(128), default="")
    action: Mapped[str] = mapped_column(String(32))
    ttl_minutes: Mapped[int | None]
    confidence: Mapped[float]
    reason: Mapped[str | None]
    needs_review: Mapped[bool] = mapped_column(default=False)
    verdict: Mapped[str | None] = mapped_column(String(16))  # The user's answer: keep or dismiss.
    at: Mapped[datetime] = mapped_column(default=utcnow, index=True)


class AiUsage(Base):
    __tablename__ = "ai_usage"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[str] = mapped_column(String(10), primary_key=True)
    calls: Mapped[int] = mapped_column(default=0)
    input_tokens: Mapped[int] = mapped_column(default=0)
    output_tokens: Mapped[int] = mapped_column(default=0)


class AuditEvent(Base):
    """What the hub did. Never holds notification text."""

    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[str] = user_key()
    at: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    kind: Mapped[str] = mapped_column(String(32))
    data: Mapped[dict[str, Any]] = mapped_column(default=dict)


def make_engine(url: str) -> AsyncEngine:
    # Database errors must not quote notification text in logs.
    engine = create_async_engine(url, hide_parameters=True)
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine.sync_engine, "connect")
        def configure(connection: Any, _: Any) -> None:
            cursor = connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.execute("PRAGMA secure_delete=ON")  # Overwrite deleted notification text.
            cursor.close()

    return engine


def make_sessions(engine: AsyncEngine) -> async_sessionmaker:
    return async_sessionmaker(engine, expire_on_commit=False)
