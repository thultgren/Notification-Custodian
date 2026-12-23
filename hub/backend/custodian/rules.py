"""Rules without AI. Matching has no I/O and always finishes in linear time, thanks to RE2."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from functools import lru_cache
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

import re2
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .alerts import Alert, Decision

MAX_PATTERN = 1000
TEXT_FIELDS = ("title", "subtitle", "message")


class RegexError(ValueError):
    pass


@lru_cache(maxsize=1024)
def compile_regex(pattern: str, case_sensitive: bool = False):
    options = re2.Options()
    options.case_sensitive = case_sensitive
    options.max_mem = 8 << 20
    options.log_errors = False
    try:
        return re2.compile(pattern, options)
    except re2.error as e:
        detail = e.args[0].decode() if e.args and isinstance(e.args[0], bytes) else str(e)
        raise RegexError(f"RE2 can't use this pattern: {detail}") from None


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Condition(Strict):
    """`text` means the title, subtitle or message."""

    field: Literal["app_id", "app_name", "title", "subtitle", "message", "text", "category", "pre_existing"]
    op: Literal["equals", "contains", "starts_with", "regex"] = "equals"
    value: str | int | bool
    case_sensitive: bool = False
    negate: bool = False

    @model_validator(mode="after")
    def check(self) -> Condition:
        if self.field in ("category", "pre_existing"):
            expected = int if self.field == "category" else bool
            if self.op != "equals" or type(self.value) is not expected:
                raise ValueError(f"{self.field} needs 'equals' and a {expected.__name__} value")
        elif not isinstance(self.value, str) or not 0 < len(self.value) <= MAX_PATTERN:
            raise ValueError(f"{self.field} needs a text value of 1 to {MAX_PATTERN} characters")
        elif self.op == "regex":
            compile_regex(self.value, self.case_sensitive)
        return self

    def matches(self, alert: Alert) -> bool:
        if self.field in ("category", "pre_existing"):
            found = getattr(alert, self.field) == self.value
        else:
            names = TEXT_FIELDS if self.field == "text" else (self.field,)
            found = any(self._text(getattr(alert, name) or "") for name in names)
        return found != self.negate

    def _text(self, text: str) -> bool:
        assert isinstance(self.value, str)
        if self.op == "regex":
            return compile_regex(self.value, self.case_sensitive).search(text) is not None
        value = self.value
        if not self.case_sensitive:
            text, value = text.casefold(), value.casefold()
        match self.op:
            case "equals":
                return text == value
            case "contains":
                return value in text
            case _:
                return text.startswith(value)


class Schedule(Strict):
    """When the alert was created, in the phone's time zone. Windows may cross midnight."""

    days: Annotated[list[Annotated[int, Field(ge=0, le=6)]], Field(max_length=7)] = []  # 0 is Monday. Empty is all.
    start: time = time(0)
    end: time = time(0)  # Equal to start means all day.

    def contains(self, when: datetime) -> bool:
        clock = when.time()
        day = when.weekday()
        if self.start == self.end:
            inside = True
        elif self.start < self.end:
            inside = self.start <= clock < self.end
        else:
            inside = clock >= self.start or clock < self.end
            if clock < self.end:
                day = (when - timedelta(days=1)).weekday()  # The window began yesterday.
        return inside and (not self.days or day in self.days)


class Match(Strict):
    mode: Literal["all", "any"] = "all"
    conditions: list[Condition] = Field(default=[], max_length=50)
    schedule: Schedule | None = None

    def matches(self, alert: Alert, zone: ZoneInfo) -> bool:
        if self.schedule and not self.schedule.contains(alert.created_at.astimezone(zone)):
            return False
        if not self.conditions:
            return True
        return (all if self.mode == "all" else any)(c.matches(alert) for c in self.conditions)


Action = Literal["dismiss_now", "dismiss_after_ttl", "keep", "archive_to_digest", "escalate_webhook", "ask_ai"]
AI_TTL = 60 * 24 * 7  # The longest time an AI may choose, unless the rule says otherwise.


class RuleBody(Strict):
    name: str = Field(min_length=1, max_length=100)
    enabled: bool = True
    dry_run: bool = False
    phone_id: str | None = None
    match: Match = Match()
    action: Action
    ttl_minutes: int | None = Field(default=None, ge=1, le=60 * 24 * 365)
    webhook_url: str | None = Field(default=None, max_length=2000)
    provider_id: str | None = Field(default=None, max_length=32)
    instructions: str | None = Field(default=None, max_length=2000)
    stop_processing: bool = False

    @field_validator("webhook_url")
    @classmethod
    def check_url(cls, value: str | None) -> str | None:
        if value and not value.startswith(("http://", "https://")):
            raise ValueError("must start with http:// or https://")
        return value or None

    @model_validator(mode="after")
    def check(self) -> RuleBody:
        if self.action == "dismiss_after_ttl" and self.ttl_minutes is None:
            raise ValueError("dismiss_after_ttl needs ttl_minutes")
        if self.action == "escalate_webhook" and not self.webhook_url:
            raise ValueError("escalate_webhook needs webhook_url")
        if self.action == "ask_ai":
            if not self.provider_id or not (self.instructions or "").strip():
                raise ValueError("ask_ai needs provider_id and instructions")
            self.ttl_minutes = self.ttl_minutes or AI_TTL
        return self


class Rule(RuleBody):
    id: str


def evaluate(rules: list[Rule], alert: Alert, zone: ZoneInfo) -> tuple[Decision, list[Rule]]:
    """Runs rules in order. The first one that isn't a webhook decides; webhooks add up.

    The action may be ask_ai, which the caller has to turn into a real one.
    """
    decision: Decision | None = None
    webhooks: list[Rule] = []
    for rule in rules:
        if not rule.enabled or rule.phone_id not in (None, alert.phone_id) or not rule.match.matches(alert, zone):
            continue
        if rule.action == "escalate_webhook":
            webhooks.append(rule)
        elif decision is None:
            decision = Decision(action=rule.action, rule_id=rule.id, rule_name=rule.name, dry_run=rule.dry_run)
            if rule.action == "dismiss_after_ttl":
                assert rule.ttl_minutes is not None
                decision.expires_at = alert.created_at + timedelta(minutes=rule.ttl_minutes)
            elif rule.action not in ("keep", "ask_ai"):
                decision.expires_at = alert.created_at
                decision.digest = rule.action == "archive_to_digest"
        if rule.stop_processing:
            break
    return decision or Decision(reason="No rule matched"), webhooks
