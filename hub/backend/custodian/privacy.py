"""Resolves the four privacy settings for an app. See PLAN.md section 7."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from fnmatch import fnmatchcase

# Strictest first.
LEVELS: dict[str, tuple[str, ...]] = {
    "storage": ("none", "metadata_only", "full"),
    "ai": ("none", "local_only", "cloud_allowed"),
    "redaction": ("on", "off"),
    "automatic_dismissal": ("blocked", "allowed"),
}
SCOPES = ("app", "pattern", "category", "default")


@dataclass(frozen=True)
class Policy:
    scope: str
    key: str = ""
    storage: str | None = None
    ai: str | None = None
    redaction: str | None = None
    automatic_dismissal: str | None = None

    def applies_to(self, app_id: str, category: int) -> bool:
        match self.scope:
            case "app":
                return self.key == app_id
            case "pattern":
                return fnmatchcase(app_id, self.key)
            case "category":
                return self.key == str(category)
            case _:
                return self.scope == "default"


@dataclass(frozen=True)
class Effective:
    storage: str
    ai: str
    redaction: str
    automatic_dismissal: str
    sources: dict[str, str]


def resolve(policies: Iterable[Policy], app_id: str, category: int) -> Effective:
    matching = [p for p in policies if p.applies_to(app_id, category)]
    values: dict[str, str] = {}
    sources: dict[str, str] = {}
    for setting, levels in LEVELS.items():
        # If nothing at all is configured, use the strictest value.
        values[setting], sources[setting] = levels[0], "none"
        for scope in SCOPES:
            found = [(v, p.key) for p in matching if p.scope == scope and (v := getattr(p, setting))]
            if found:
                value, key = min(found, key=lambda item: levels.index(item[0]))
                values[setting], sources[setting] = value, f"{scope}:{key}" if key else scope
                break
    return Effective(**values, sources=sources)


SENSITIVE = {
    "2FA and passwords": [
        "com.google.Authenticator", "com.duosecurity.DuoMobile", "com.authy.*", "com.microsoft.azureauthenticator",
        "com.1password.*", "com.agilebits.*", "com.bitwarden.*", "com.8bit.bitwarden", "com.lastpass.*",
        "com.apple.Passwords",
    ],
    "Banking and payments": [
        "com.apple.Passbook", "com.venmo.*", "net.kortina.labs.Venmo", "com.chase*", "com.americanexpress.*",
        "com.amex.*", "com.paypal.*", "com.yourcompany.PPClient", "com.schwab.*", "com.fidelity.*",
        "com.bankofamerica.*", "com.wellsfargo.*", "com.citi*", "com.capitalone.*",
    ],
    "Health": ["com.apple.Health*"],
}  # fmt: skip
MESSAGING = [
    "com.apple.MobileSMS", "net.whatsapp.WhatsApp*", "org.whispersystems.signal", "ph.telegra.Telegraph",
    "com.facebook.Messenger",
]  # fmt: skip


def preset(name: str) -> list[Policy]:
    default, messaging, sensitive = {
        "strict": (
            {"storage": "metadata_only", "ai": "none", "redaction": "on", "automatic_dismissal": "allowed"},
            {"storage": "none", "ai": "none", "automatic_dismissal": "blocked"},
            {"storage": "none", "ai": "none", "automatic_dismissal": "blocked"},
        ),
        "balanced": (
            {"storage": "full", "ai": "cloud_allowed", "redaction": "on", "automatic_dismissal": "allowed"},
            {"ai": "local_only", "automatic_dismissal": "blocked"},
            {"storage": "none", "ai": "none", "automatic_dismissal": "blocked"},
        ),
        "open": (
            {"storage": "full", "ai": "cloud_allowed", "redaction": "off", "automatic_dismissal": "allowed"},
            {},
            {"storage": "metadata_only", "ai": "none"},
        ),
    }[name]

    def rows(keys: Iterable[str], values: dict[str, str]) -> list[Policy]:
        return [Policy("pattern" if "*" in key else "app", key, **values) for key in keys] if values else []

    return [
        Policy("default", **default),
        *rows(MESSAGING, messaging),
        *(row for keys in SENSITIVE.values() for row in rows(keys, sensitive)),
    ]


PRESETS = ("strict", "balanced", "open")
