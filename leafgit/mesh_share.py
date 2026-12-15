"""Direct browser links over Tailscale, ZeroTier, or local LAN (no SSH, no token)."""

from __future__ import annotations

import ipaddress
import os
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass
from typing import Any

_TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")
_SKIP_IFACE_PREFIXES = ("lo", "docker", "podman", "br-", "virbr", "veth", "cni", "flannel", "cali")
_IP_ADDR_RE = re.compile(r"^\d+:\s+([^\s:@]+)(?:@[^\s]+)?\s+inet\s+(\d+\.\d+\.\d+\.\d+)/\d+")


@dataclass(frozen=True)
class MeshInterface:
    """A detected local IPv4 address suitable for direct browser access."""

    network: str  # "tailscale" | "zerotier" | "lan"
    label: str
    interface: str
    ip: str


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
    bind_host: str | None = None,
) -> dict[str, Any]:
    """Build the direct browser link payload for Tailscale, ZeroTier, and LAN."""
    effective_bind = bind_host or os.environ.get("LEAFGIT_BIND_HOST", "0.0.0.0")
    listening_all = effective_bind in {"0.0.0.0", "::"}
    interfaces = detect_mesh_interfaces()
    links = [{**asdict(item), "url": f"http://{item.ip}:{port}"} for item in interfaces]
    return {
        "listening_all": listening_all,
        "bind_host": effective_bind,
        "port": port,
        "links": links,
    }
