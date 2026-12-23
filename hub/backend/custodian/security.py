from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

_hasher = PasswordHasher()
_DUMMY = _hasher.hash(secrets.token_hex(16))
# No 0/O, 1/I/L or U, so codes are easy to read and type.
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTVWXYZ"


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, stored: str | None) -> bool:
    """Takes the same time for unknown users, so usernames can't be guessed from timing."""
    try:
        _hasher.verify(stored or _DUMMY, password)
    except (VerificationError, InvalidHashError):
        return False
    return stored is not None


def new_token() -> str:
    return secrets.token_urlsafe(32)


def new_code() -> str:
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(10))
    return f"{code[:5]}-{code[5:]}"


def normalize_code(code: str) -> str:
    return "".join(c for c in code.upper() if c in CODE_ALPHABET)


def digest(token: str) -> str:
    """Plain SHA-256 is right for random 256-bit tokens. Passwords use Argon2id."""
    return hashlib.sha256(token.encode()).hexdigest()


def keyed_digest(secret: bytes, purpose: str, value: str) -> str:
    return hmac.new(secret, f"{purpose}\0{value}".encode(), hashlib.sha256).hexdigest()


class RateLimiter:
    """Counts failures in a sliding window."""

    def __init__(self, limit: int, seconds: float) -> None:
        self.limit, self.seconds = limit, seconds
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    def blocked(self, key: str) -> bool:
        cutoff = time.monotonic() - self.seconds
        failures = self._failures.get(key)
        if failures is None:
            return False
        while failures and failures[0] < cutoff:
            failures.popleft()
        if not failures:
            del self._failures[key]
            return False
        return len(failures) >= self.limit

    def fail(self, key: str) -> None:
        if len(self._failures) > 10_000:
            for other in list(self._failures):
                self.blocked(other)  # Drops expired entries.
        self._failures[key].append(time.monotonic())

    def reset(self, key: str) -> None:
        self._failures.pop(key, None)
