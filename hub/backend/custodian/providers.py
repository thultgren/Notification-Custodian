"""Talks to language models. Nothing here knows about privacy: see ai.py, which decides what may be sent.

Every call is one question with a JSON Schema for the answer. No tools, no history.
"""

from __future__ import annotations

import asyncio
import base64
import json
import math
import socket
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlsplit

import anthropic
import httpx
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .config import is_private

KINDS = ("openai", "anthropic", "gemini")
DEFAULT_URLS = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
    "gemini": "https://generativelanguage.googleapis.com",
}
TIMEOUT = 120.0  # A model on a small home server can be slow.
MAX_TOKENS = 4096  # Includes any thinking.
# These still work but reject the effort setting.
NO_EFFORT = ("claude-haiku-4", "claude-sonnet-4-5", "claude-sonnet-4-0", "claude-opus-4-1", "claude-3")


class ProviderError(Exception):
    """`str(error)` never holds notification text. `detail` is the provider's own message, which might."""

    def __init__(self, message: str, detail: str = "", retry: bool = False) -> None:
        super().__init__(message)
        self.detail, self.retry = detail[:500], retry


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    kind: str
    model: str
    base_url: str = ""
    api_key: str = field(default="", repr=False)
    local: bool = False
    revision: str = ""

    @property
    def url(self) -> str:
        return (self.base_url or DEFAULT_URLS[self.kind]).rstrip("/")


@dataclass(frozen=True)
class Answer:
    data: dict[str, Any]
    input_tokens: int = 0
    output_tokens: int = 0


# --- Stored keys ---


def _cipher(secret: bytes) -> Fernet:
    key = HKDF(algorithm=SHA256(), length=32, salt=None, info=b"custodian provider keys v1").derive(secret)
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt_key(secret: bytes, value: str) -> str:
    return _cipher(secret).encrypt(value.encode()).decode() if value else ""


def decrypt_key(secret: bytes, value: str) -> str:
    """Empty if the hub's secret has changed. The user then has to enter the key again."""
    try:
        return _cipher(secret).decrypt(value.encode()).decode() if value else ""
    except InvalidToken:
        return ""


# --- Where a provider runs ---


async def _host_is_private(url: str) -> bool:
    host = urlsplit(url).hostname or ""
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    return bool(found) and all(is_private(str(info[4][0]).split("%")[0]) for info in found)


async def is_local(provider: Provider) -> bool:
    """Whether text stays on the user's own hardware.

    The user must say so, and the address must be private, since either alone can be wrong.
    Ollama forwards models with names such as "gpt-oss:120b-cloud" to its own servers.
    """
    if not provider.local or provider.kind != "openai" or provider.model.lower().endswith("cloud"):
        return False
    return await _host_is_private(provider.url)


async def _check_address(provider: Provider) -> None:
    if urlsplit(provider.url).scheme != "https" and not await _host_is_private(provider.url):
        raise ProviderError("This address needs https://, or must be on your own network and reachable")


# --- Calls ---


def _status_error(status: int, detail: str) -> ProviderError:
    if status in (401, 403):
        return ProviderError("The provider refused the API key", detail)
    if status == 404:
        return ProviderError("The provider doesn't know this model or address", detail)
    if status == 429:
        return ProviderError("The provider's rate limit or credit has run out", detail, retry=True)
    if status >= 500:
        return ProviderError("The provider has a problem right now", detail, retry=True)
    return ProviderError(f"The provider rejected the request (error {status})", detail)


def _parse(text: str) -> dict[str, Any]:
    """Some servers ignore the schema and wrap the JSON in other text."""

    def reject(_: str) -> None:
        raise ValueError

    try:
        data = json.loads(text[text.index("{") : text.rindex("}") + 1], parse_constant=reject)
    except ValueError:
        raise ProviderError("The model's answer was not valid JSON", retry=True) from None
    if not isinstance(data, dict):
        raise ProviderError("The model's answer was not valid JSON", retry=True)
    return data


async def ask(provider: Provider, system: str, user: str, schema: dict[str, Any], effort: str = "low") -> Answer:
    await _check_address(provider)
    call = {"openai": _openai, "anthropic": _anthropic, "gemini": _gemini}[provider.kind]
    return await call(provider, system, user, schema, effort)


async def list_models(provider: Provider) -> list[str]:
    await _check_address(provider)
    if provider.kind == "anthropic":
        try:
            async with _anthropic_client(provider) as client:
                return [m.id async for m in client.models.list(limit=100)]
        except anthropic.APIError as e:
            raise _anthropic_error(e) from None
    if provider.kind == "gemini":
        data = await _http(provider, "GET", "/v1beta/models?pageSize=1000")
        return [
            m["name"].removeprefix("models/")
            for m in data.get("models", [])
            if "generateContent" in m.get("supportedGenerationMethods", [])
        ]
    data = await _http(provider, "GET", "/models")
    return sorted(str(m["id"]) for m in data.get("data") or [] if "id" in m)


async def _http(provider: Provider, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    headers = {}
    if provider.api_key:
        headers = (
            {"x-goog-api-key": provider.api_key}
            if provider.kind == "gemini"
            else {"Authorization": f"Bearer {provider.api_key}"}
        )
    # A proxy from the environment would take "local" text off the local network.
    async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=not provider.local, follow_redirects=False) as client:
        try:
            response = await client.request(method, provider.url + path, headers=headers, json=body)
        except httpx.TimeoutException:
            raise ProviderError("The provider took too long to answer", retry=True) from None
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            raise ProviderError("Can't reach the provider", type(e).__name__, retry=True) from None
    if not response.is_success:
        raise _status_error(response.status_code, response.text)
    try:
        data = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise ProviderError("The provider's answer made no sense. Check the address")
    return data


async def _openai(provider: Provider, system: str, user: str, schema: dict[str, Any], effort: str) -> Answer:
    body = {
        "model": provider.model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": schema}},
        "max_completion_tokens": MAX_TOKENS,
    }
    data = await _http(provider, "POST", "/chat/completions", body)
    try:
        choice = data["choices"][0]
        text, finished = choice["message"].get("content") or "", choice.get("finish_reason")
    except (KeyError, IndexError, TypeError, AttributeError):
        raise ProviderError("The provider's answer made no sense. Check the address") from None
    if finished not in ("stop", None):
        raise ProviderError("The model didn't finish its answer")
    usage = data.get("usage") or {}
    return Answer(_parse(text), usage.get("prompt_tokens") or 0, usage.get("completion_tokens") or 0)


async def _gemini(provider: Provider, system: str, user: str, schema: dict[str, Any], effort: str) -> Answer:
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseJsonSchema": schema,
            "maxOutputTokens": MAX_TOKENS,
        },
        "store": False,  # Asks Google not to log the request.
    }
    data = await _http(provider, "POST", f"/v1beta/models/{quote(provider.model, safe='')}:generateContent", body)
    try:
        candidate = data["candidates"][0]
        finished = candidate.get("finishReason")
        parts = candidate.get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    except (KeyError, IndexError, TypeError, AttributeError):
        raise ProviderError("The model declined to answer") from None
    if finished not in ("STOP", None):
        raise ProviderError("The model didn't finish its answer")
    usage = data.get("usageMetadata") or {}
    output = (usage.get("candidatesTokenCount") or 0) + (usage.get("thoughtsTokenCount") or 0)
    return Answer(_parse(text), usage.get("promptTokenCount") or 0, output)


def _anthropic_client(provider: Provider) -> anthropic.AsyncAnthropic:
    return anthropic.AsyncAnthropic(api_key=provider.api_key, base_url=provider.url, timeout=TIMEOUT, max_retries=1)


def _anthropic_error(error: anthropic.APIError) -> ProviderError:
    if isinstance(error, anthropic.APIStatusError):
        return _status_error(error.status_code, error.message)
    if isinstance(error, anthropic.APITimeoutError):
        return ProviderError("The provider took too long to answer", retry=True)
    return ProviderError("Can't reach the provider", type(error).__name__, retry=True)


async def _anthropic(provider: Provider, system: str, user: str, schema: dict[str, Any], effort: str) -> Answer:
    config: Any = {"format": {"type": "json_schema", "schema": schema}}
    if not provider.model.startswith(NO_EFFORT):
        config["effort"] = effort
    try:
        async with _anthropic_client(provider) as client:
            message = await client.messages.create(
                model=provider.model,
                max_tokens=MAX_TOKENS,
                system=system,
                messages=[{"role": "user", "content": user}],
                output_config=config,
            )
    except anthropic.APIError as e:
        raise _anthropic_error(e) from None
    # A refusal needs no second model here: the hub keeps the alert, which is always safe.
    if message.stop_reason == "refusal":
        raise ProviderError("The model declined to answer")
    if message.stop_reason != "end_turn":
        raise ProviderError("The model didn't finish its answer", retry=message.stop_reason != "max_tokens")
    texts = [block.text for block in message.content if block.type == "text"]
    return Answer(_parse(texts[-1] if texts else ""), message.usage.input_tokens, message.usage.output_tokens)


def number(value: Any) -> float:
    """A finite number, or an error. JSON from a model can hold anything."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ProviderError("The model's answer didn't follow the format", retry=True)
    return float(value)
