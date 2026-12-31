"""Configuration, LAN IP discovery, and token management for laptop-mcp."""

from __future__ import annotations

import ipaddress
import os
import secrets
import socket
from dataclasses import dataclass, field
from pathlib import Path

import psutil
from dotenv import load_dotenv


@dataclass(slots=True)
class ServerConfig:
    """Runtime configuration for the laptop-mcp server."""

    host: str = "0.0.0.0"
    port: int = 8765
    transport: str = "streamable-http"
    token: str = ""
    no_auth: bool = False
    allow_any_host: bool = False
    extra_allowed_hosts: list[str] = field(default_factory=list)
    env_file: Path | None = None


def detect_lan_ipv4_addresses() -> list[str]:
    """Return non-loopback, non-link-local IPv4 addresses sorted by LAN priority."""
    preferred: list[str] = []
    other: list[str] = []

    virtual_keywords = (
        "vethernet",
        "virtual",
        "vmware",
        "virtualbox",
        "wsl",
        "hyper-v",
        "loopback",
        "docker",
        "bluetooth",
    )

    stats = psutil.net_if_stats()
    for iface, addrs in psutil.net_if_addrs().items():
        if iface in stats and not stats[iface].isup:
            continue
        lower_name = iface.lower()
        is_virtual = any(k in lower_name for k in virtual_keywords)

        for addr in addrs:
            if addr.family != socket.AF_INET:
                continue
            ip_str = addr.address
            try:
                ip_obj = ipaddress.IPv4Address(ip_str)
            except ValueError:
                continue
            if ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_unspecified:
                continue

            if ip_obj.is_private and not is_virtual:
                preferred.append(ip_str)
            else:
                other.append(ip_str)

    # Deduplicate preserving order
    seen: set[str] = set()
    result: list[str] = []
    for ip_str in preferred + other:
        if ip_str not in seen:
            seen.add(ip_str)
            result.append(ip_str)
    return result


def build_allowed_hosts(extra_hosts: list[str] | None = None) -> list[str]:
    """Build DNS-rebinding Host allowlist covering localhost, hostname, and LAN IPs."""
    hosts: list[str] = [
        "127.0.0.1:*",
        "localhost:*",
        "[::1]:*",
        "127.0.0.1",
        "localhost",
        "[::1]",
    ]

    for ip_str in detect_lan_ipv4_addresses():
        hosts.append(f"{ip_str}:*")
        hosts.append(ip_str)

    for name in (socket.gethostname(), socket.getfqdn()):
        if name:
            hosts.append(f"{name}:*")
            hosts.append(name)

    for item in extra_hosts or []:
        cleaned = item.strip()
        if cleaned:
            hosts.append(cleaned)
            if ":" not in cleaned:
                hosts.append(f"{cleaned}:*")

    # Deduplicate preserving order
    seen: set[str] = set()
    unique: list[str] = []
    for entry in hosts:
        low = entry.lower()
        if low not in seen:
            seen.add(low)
            unique.append(entry)
    return unique


def ensure_token(env_path: Path | None = None) -> str:
    """Return token from environment or generate and persist a fresh random token."""
    existing = os.environ.get("LAPTOP_MCP_TOKEN", "").strip()
    if existing:
        return existing

    token = secrets.token_urlsafe(24)
    if env_path is not None:
        env_path.parent.mkdir(parents=True, exist_ok=True)
        lines: list[str] = []
        if env_path.exists():
            lines = env_path.read_text(encoding="utf-8").splitlines()
            lines = [line for line in lines if not line.startswith("LAPTOP_MCP_TOKEN=")]
        lines.append(f"LAPTOP_MCP_TOKEN={token}")
        env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return token


def load_config(
    *,
    host: str | None = None,
    port: int | None = None,
    transport: str | None = None,
    token: str | None = None,
    no_auth: bool = False,
    allow_any_host: bool | None = None,
    env_file: Path | None = None,
) -> ServerConfig:
    """Load configuration from optional .env file, environment variables, and overrides."""
    resolved_env = env_file or Path.cwd() / ".env"
    if resolved_env.exists():
        load_dotenv(dotenv_path=resolved_env, override=False)

    cfg_host = host or os.environ.get("LAPTOP_MCP_HOST", "0.0.0.0")
    cfg_port = port if port is not None else int(os.environ.get("LAPTOP_MCP_PORT", "8765"))
    cfg_transport = transport or os.environ.get("LAPTOP_MCP_TRANSPORT", "streamable-http")

    if allow_any_host is None:
        cfg_allow_any = os.environ.get("LAPTOP_MCP_ALLOW_ANY_HOST", "").strip().lower() in {
            "1",
            "true",
            "yes",
        }
    else:
        cfg_allow_any = allow_any_host

    extra_raw = os.environ.get("LAPTOP_MCP_ALLOWED_HOSTS", "")
    extra_hosts = [item.strip() for item in extra_raw.split(",") if item.strip()]

    cfg_token = ""
    if not no_auth:
        cfg_token = (token or "").strip() or ensure_token(resolved_env)

    return ServerConfig(
        host=cfg_host,
        port=cfg_port,
        transport=cfg_transport,
        token=cfg_token,
        no_auth=no_auth,
        allow_any_host=cfg_allow_any,
        extra_allowed_hosts=extra_hosts,
        env_file=resolved_env,
    )
