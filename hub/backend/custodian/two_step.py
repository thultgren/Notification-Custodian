"""Two-step sign-in with an authenticator app (RFC 6238)."""

from __future__ import annotations

import base64
import hmac
import struct
import time

from .db import User
from .providers import decrypt_key
from .security import keyed_digest, normalize_code

STEP = 30


def totp(secret: str, step: int) -> str:
    mac = hmac.digest(base64.b32decode(secret), struct.pack(">Q", step), "sha1")
    at = mac[-1] & 15
    return f"{(int.from_bytes(mac[at : at + 4]) & 0x7FFFFFFF) % 1_000_000:06}"


def matching_step(secret: str, code: str, after: int) -> int | None:
    """Accepts one step of clock error each way. A code can't be used twice."""
    now = int(time.time()) // STEP
    for step in (now, now - 1, now + 1):
        if step > after and hmac.compare_digest(totp(secret, step).encode(), code.encode()):
            return step
    return None


def check_second_step(user: User, secret: bytes, code: str) -> bool:
    """Changes the user, so the caller must commit."""
    digits = "".join(code.split())
    key = decrypt_key(secret, user.totp_secret)
    if key and (step := matching_step(key, digits, user.totp_last_step)) is not None:
        user.totp_last_step = step
        return True
    hashed = keyed_digest(secret, "recovery", normalize_code(code))
    if hashed in user.recovery_codes:
        user.recovery_codes = [c for c in user.recovery_codes if c != hashed]
        return True
    return False
