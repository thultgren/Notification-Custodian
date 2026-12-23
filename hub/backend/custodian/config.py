from __future__ import annotations

import os
import secrets
from functools import cached_property
from ipaddress import ip_address, ip_network
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Loopback, RFC 1918, RFC 4193, link-local, and 100.64.0.0/10, which Tailscale uses.
PRIVATE_NETWORKS = [
    ip_network(n)
    for n in (
        "127.0.0.0/8", "::1/128", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
        "169.254.0.0/16", "fe80::/10", "fc00::/7", "100.64.0.0/10",
    )
]  # fmt: skip


def is_private(host: str | None) -> bool:
    try:
        address = ip_address(host or "")
    except ValueError:
        return False
    address = getattr(address, "ipv4_mapped", None) or address
    return any(address in network for network in PRIVATE_NETWORKS if network.version == address.version)


class Settings(BaseSettings):
    """Read from CUSTODIAN_* environment variables."""

    model_config = SettingsConfigDict(env_prefix="CUSTODIAN_")

    data_dir: Path = Path("data")
    database_url: str = ""
    secret_key: str = Field(default="", description="Made and saved in data_dir if empty")
    deployment_mode: Literal["local", "public"] = "local"
    public_url: str = ""
    trusted_proxies: str = Field(default="", description="Comma-separated addresses or networks")
    host: str = "0.0.0.0"
    port: int = 8080
    static_dir: Path | None = None
    mqtt_url: str = Field(default="", description="mqtt:// or mqtts://, with a username and password if needed")
    mqtt_prefix: str = "custodian"

    @model_validator(mode="after")
    def check(self) -> Settings:
        if self.deployment_mode == "public" and not self.public_url.startswith("https://"):
            raise ValueError("CUSTODIAN_PUBLIC_URL must be an https:// address in public mode")
        if "*" in self.trusted_proxies:
            raise ValueError("CUSTODIAN_TRUSTED_PROXIES must list your proxies; '*' would trust everyone")
        if self.secret_key and len(self.secret_key) < 32:
            raise ValueError("CUSTODIAN_SECRET_KEY must have at least 32 characters")
        if self.mqtt_url and not self.mqtt_url.startswith(("mqtt://", "mqtts://")):
            raise ValueError("CUSTODIAN_MQTT_URL must start with mqtt:// or mqtts://")
        return self

    @cached_property
    def db_url(self) -> str:
        return self.database_url or f"sqlite+aiosqlite:///{(self.data_dir / 'custodian.db').absolute()}"

    @cached_property
    def secret(self) -> bytes:
        if self.secret_key:
            return self.secret_key.encode()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        path = self.data_dir / "secret.key"
        try:
            handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return path.read_bytes().strip()
        with os.fdopen(handle, "w") as file:
            file.write(secrets.token_hex(32))
        return path.read_bytes()

    @property
    def public_origin(self) -> str:
        parts = urlsplit(self.public_url)
        return f"{parts.scheme}://{parts.netloc}" if self.public_url else ""
