"""Direct browser share links over Tailscale, ZeroTier, or local LAN (no SSH required).

Security invariant: binding to ``0.0.0.0`` is only permitted when a non-empty
authentication token is configured. Every generated link embeds ``?token=...``
which LeafGit exchanges for an ``HttpOnly; SameSite=Strict`` session cookie on
first visit and immediately redirects to ``/``.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import secrets
import shutil
import subprocess
import urllib.parse
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from leafgit.fsutil import atomic_write_text
from leafgit.registry import get_default_config_dir

_TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")
_SKIP_IFACE_PREFIXES = ("lo", "docker", "podman", "br-", "virbr", "veth", "cni", "flannel", "cali")
_IP_ADDR_RE = re.compile(r"^\d+:\s+([^\s:@]+)(?:@[^\s]+)?\s+inet\s+(\d+\.\d+\.\d+\.\d+)/\d+")


@dataclass(frozen=True)
class MeshInterface:
    """A detected local IPv4 address suitable for browser sharing."""

    network: str  # "tailscale" | "zerotier" | "lan"
    label: str
    interface: str
    ip: str


def _share_config_file(config_dir: Path | None = None) -> Path:
    return (config_dir or get_default_config_dir()) / "mesh_share.json"


def _token_file(config_dir: Path | None = None) -> Path:
    return (config_dir or get_default_config_dir()) / "server_token"


def is_mesh_share_enabled(config_dir: Path | None = None) -> bool:
    """Return True when direct network sharing (0.0.0.0 + token) is enabled."""
    path = _share_config_file(config_dir)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return bool(isinstance(data, dict) and data.get("enabled"))
    except (OSError, ValueError):
        return False


def set_mesh_share_enabled(enabled: bool, config_dir: Path | None = None) -> bool:
    """Persist the direct network sharing preference."""
    path = _share_config_file(config_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps({"enabled": bool(enabled)}) + "\n", mode=0o600)
    return bool(enabled)


def read_share_token(config_dir: Path | None = None) -> str:
    """Read the persisted server token, or empty string if not set."""
    try:
        return _token_file(config_dir).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""


def ensure_share_token(config_dir: Path | None = None, *, rotate: bool = False) -> str:
    """Return the existing server token, or generate a new 256-bit URL-safe token."""
    current = read_share_token(config_dir)
    if current and not rotate:
        return current
    token = secrets.token_urlsafe(32)
    path = _token_file(config_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, token, mode=0o600)
    return token


def _classify_interface(iface: str, ip_str: str) -> MeshInterface | None:
    """Classify an IPv4 address into tailscale, zerotier, or lan (or None to skip)."""
    try:
        addr = ipaddress.IPv4Address(ip_str)
    except ValueError:
        return None
    if addr.is_loopback or addr.is_link_local or addr.is_multicast:
        return None
    lower = iface.lower()
    if lower.startswith("tailscale") or addr in _TAILSCALE_NET:
        return MeshInterface("tailscale", "Tailscale", iface, ip_str)
    if lower.startswith("zt"):
        return MeshInterface("zerotier", "ZeroTier", iface, ip_str)
    if any(lower.startswith(prefix) for prefix in _SKIP_IFACE_PREFIXES):
        return None
    if addr.is_private:
        return MeshInterface("lan", "Local LAN", iface, ip_str)
    return None


def _run_text(cmd: list[str]) -> str:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=3, check=False)
        return proc.stdout if proc.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def detect_mesh_interfaces() -> list[MeshInterface]:
    """Detect Tailscale, ZeroTier, and private LAN IPv4 addresses on this machine."""
    found: dict[str, MeshInterface] = {}
    if shutil.which("tailscale"):
        for line in _run_text(["tailscale", "ip", "-4"]).splitlines():
            ip = line.strip()
            classified = _classify_interface("tailscale0", ip)
            if classified:
                found[classified.ip] = classified

    if shutil.which("ip"):
        for line in _run_text(["ip", "-4", "-o", "addr", "show"]).splitlines():
            match = _IP_ADDR_RE.match(line.strip())
            if not match:
                continue
            iface, ip = match.group(1), match.group(2)
            classified = _classify_interface(iface, ip)
            if classified and classified.ip not in found:
                found[classified.ip] = classified

    order = {"tailscale": 0, "zerotier": 1, "lan": 2}
    return sorted(found.values(), key=lambda item: (order.get(item.network, 9), item.ip))


def build_share_status(
    port: int,
    *,
    config_dir: Path | None = None,
    active_token: str | None = None,
    bind_host: str | None = None,
) -> dict[str, Any]:
    """Build the share link payload for the Web UI and CLI."""
    enabled = is_mesh_share_enabled(config_dir)
    token = active_token if active_token is not None else read_share_token(config_dir)
    effective_bind = bind_host or os.environ.get("LEAFGIT_BIND_HOST", "127.0.0.1")
    listening_all = effective_bind in {"0.0.0.0", "::"}
    interfaces = detect_mesh_interfaces()
    links: list[dict[str, Any]] = []
    for item in interfaces:
        base_url = f"http://{item.ip}:{port}"
        share_url = f"{base_url}/?token={urllib.parse.quote(token, safe='')}" if token else base_url
        links.append({**asdict(item), "base_url": base_url, "url": share_url})
    return {
        "enabled": enabled,
        "listening_all": listening_all,
        "bind_host": effective_bind,
        "port": port,
        "token_active": bool(token),
        "links": links,
        "cli_enable": "lgit serve share on",
        "cli_disable": "lgit serve share off",
    }
