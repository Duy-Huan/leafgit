"""Direct browser links over Tailscale, ZeroTier, or local LAN (no SSH).

The server listens on every address, for Tailscale and ZeroTier may come up later. `Gate` decides
who gets in: this computer, Tailscale and ZeroTier need nothing; any other network (a Wi-Fi) is
refused until the author turns sharing on, and then needs the token of the link or QR code.
"""

from __future__ import annotations

import hmac
import ipaddress
import os
import re
import secrets
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from starlette.requests import HTTPConnection
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from leafgit.fsutil import atomic_write_text
from leafgit.registry import get_default_config_dir

_TAILSCALE_NET = ipaddress.IPv4Network("100.64.0.0/10")
_SKIP_IFACE_PREFIXES = ("lo", "docker", "podman", "br-", "virbr", "veth", "cni", "flannel", "cali")
_CARDS = (("wl", " (Wi-Fi)"), ("eth", " (cable)"), ("en", " (cable)"))  # as Linux names them
_IP_ADDR_RE = re.compile(r"^\d+:\s+([^\s:@]+)(?:@[^\s]+)?\s+inet\s+(\d+\.\d+\.\d+\.\d+)/(\d+)")
TOKEN_FILE = "lan_share_token"
COOKIE_DAYS = 180
NETWORK_SECONDS = 10.0  # how long the addresses of this computer are remembered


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
    # Wi-Fi and cable are both the local LAN, also where a Wi-Fi uses Tailscale's address range.
    kind = next((name for prefix, name in _CARDS if lower.startswith(prefix)), "")
    if lower.startswith("tailscale") or (addr in _TAILSCALE_NET and not kind):
        return MeshInterface("tailscale", "Tailscale", iface, ip_str)
    if lower.startswith("zt"):
        return MeshInterface("zerotier", "ZeroTier", iface, ip_str)
    if any(lower.startswith(prefix) for prefix in _SKIP_IFACE_PREFIXES):
        return None
    if addr.is_private or (kind and addr in _TAILSCALE_NET):
        return MeshInterface("lan", f"Local LAN{kind}", iface, ip_str)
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


def share_token(config_dir: Path | None = None) -> str:
    """The token of the links for other networks; empty while they are not shared."""
    try:
        return ((config_dir or get_default_config_dir()) / TOKEN_FILE).read_text("utf-8").strip()
    except FileNotFoundError:
        return ""


def set_sharing(on: bool, config_dir: Path | None = None) -> None:
    """Share with other networks under a new token, or stop: every earlier link ends."""
    path = (config_dir or get_default_config_dir()) / TOKEN_FILE
    if on:
        atomic_write_text(path, secrets.token_urlsafe(24), mode=0o600)
    else:
        path.unlink(missing_ok=True)


def private_networks() -> list[tuple[str, ipaddress.IPv4Network]]:
    """(own address, network) of each Tailscale and ZeroTier interface.

    Only the name of the interface counts: some Wi-Fi networks use Tailscale's address range.
    """
    found: list[tuple[str, ipaddress.IPv4Network]] = []
    for line in _run_text(["ip", "-4", "-o", "addr", "show"]).splitlines():
        match = _IP_ADDR_RE.match(line.strip())
        if match is None:
            continue
        iface, ip, prefix = match.groups()
        if iface.startswith("tailscale"):
            found.append((ip, _TAILSCALE_NET))
        elif iface.startswith("zt"):
            own = ipaddress.IPv4Interface(f"{ip}/{prefix}")
            found.append((ip, own.network))
    return found


def came_from(
    client: str, server: str, networks: list[tuple[str, ipaddress.IPv4Network]]
) -> Literal["here", "private", "other"]:
    """Where a connection comes from, by the addresses of both ends.

    Both have to fit: a computer in the Wi-Fi can send to the Tailscale address of this one, but
    then with its own address, and an answer to a forged one would leave through Tailscale.
    """
    try:
        far = ipaddress.ip_address(client)
        near = ipaddress.ip_address(server)
    except ValueError:
        return "here"  # no network connection: a socket file or a test
    if near.is_loopback or far.is_loopback or far == near:
        return "here"
    if any(server == own and far in network for own, network in networks):
        return "private"
    return "other"


def _matches(given: str | None, expected: str) -> bool:
    return bool(expected) and hmac.compare_digest((given or "").encode(), expected.encode())


class Gate:
    """Refuses pages, API, MCP and WebSockets to networks that the author has not opened."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        config_dir: Path | None,
        server_token: str,
        cookie_name: Callable[[HTTPConnection], str],
    ) -> None:
        self.app = app
        self.config_dir = config_dir
        self.server_token = server_token
        self.cookie_name = cookie_name
        self._networks: list[tuple[str, ipaddress.IPv4Network]] = []
        self._read_at = float("-inf")

    def _private_networks(self) -> list[tuple[str, ipaddress.IPv4Network]]:
        if time.monotonic() - self._read_at > NETWORK_SECONDS:
            self._networks = private_networks()
            self._read_at = time.monotonic()
        return self._networks

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            client, server = (scope.get(end) or ("", 0) for end in ("client", "server"))
            where = came_from(client[0], server[0], [])
            if where == "other":
                where = came_from(client[0], server[0], self._private_networks())
            scope["leafgit_from"] = where
            if where == "other":
                refusal = self._refusal(HTTPConnection(scope))
                if refusal is not None:
                    if scope["type"] == "websocket":
                        await receive()
                        await send({"type": "websocket.close", "code": 1008})
                    else:
                        await refusal(scope, receive, send)
                    return
        await self.app(scope, receive, send)

    def _refusal(self, connection: HTTPConnection) -> Response | None:
        """What to answer instead of the page, or None to let the request through."""
        shared = share_token(self.config_dir)
        if not shared:
            return _refused(
                connection,
                "This network is not shared.",
                "On the computer that runs LeafGit, open Settings, Remote, and turn on sharing "
                "for this network. Tailscale and ZeroTier need no sharing.",
            )
        # With `lgit serve on` there is one token for everything, and the page itself signs in.
        token = self.server_token or shared
        given = connection.query_params.get("token")
        name = self.cookie_name(connection)
        if connection.scope["path"] == "/" and _matches(given, token) and not self.server_token:
            response = RedirectResponse("/", status_code=303, headers={"cache-control": "no-store"})
            response.set_cookie(
                name, token, max_age=COOKIE_DAYS * 86400, httponly=True, samesite="lax"
            )
            return response
        bearer = connection.headers.get("authorization", "").removeprefix("Bearer ")
        header = connection.headers.get("x-leafgit-token")
        if any(_matches(g, token) for g in (connection.cookies.get(name), bearer, header, given)):
            return None
        return _refused(
            connection,
            "This link is no longer valid.",
            "Scan the QR code in Settings, Remote, on the computer that runs LeafGit.",
        )


def _refused(connection: HTTPConnection, what: str, how: str) -> Response:
    if connection.scope["path"] != "/":
        return JSONResponse({"detail": f"{what} {how}"}, status_code=403)
    page = (
        "<!doctype html><html lang=en><meta charset=utf-8>"
        '<meta name=viewport content="width=device-width,initial-scale=1"><title>LeafGit</title>'
        "<body style='font:17px/1.5 system-ui;max-width:32rem;margin:20vh auto;padding:0 1.5rem'>"
        f"<h1 style='font-size:1.4rem'>{what}</h1><p>{how}</p>"
    )
    return HTMLResponse(page, status_code=403)


def _qr(text: str) -> Any:
    import qrcode

    code = qrcode.QRCode(border=4)
    code.add_data(text)
    code.make(fit=True)
    return code


def qr_svg(text: str) -> str:
    """A QR code as an SVG picture, dark on white in every theme, for cameras need that."""
    rows = _qr(text).get_matrix()
    path = "".join(
        f"M{x} {y}h1v1h-1z" for y, row in enumerate(rows) for x, dark in enumerate(row) if dark
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {len(rows)} {len(rows)}" '
        f'shape-rendering="crispEdges"><path fill="#fff" d="M0 0h{len(rows)}v{len(rows)}H0z"/>'
        f'<path d="{path}"/></svg>'
    )


def qr_text(text: str) -> str:
    """A QR code for a terminal: two rows of it in one line, white on black."""
    rows: list[list[bool]] = [*_qr(text).get_matrix(), []]
    marks = {(False, False): "\u2588", (False, True): "\u2580", (True, False): "\u2584"}
    return "\n".join(
        "".join(
            marks.get((up, down), " ")
            for up, down in zip(rows[y], rows[y + 1] or [True] * len(rows[y]), strict=True)
        )
        for y in range(0, len(rows) - 1, 2)
    )


def build_share_status(
    port: int,
    *,
    bind_host: str | None = None,
    config_dir: Path | None = None,
    server_token: str = "",
) -> dict[str, Any]:
    """The direct browser links with their QR codes. A link of another network than Tailscale and
    ZeroTier is there only while the author shares it, and holds the token."""
    effective_bind = bind_host or os.environ.get("LEAFGIT_BIND_HOST", "0.0.0.0")
    listening_all = effective_bind in {"0.0.0.0", "::"}
    interfaces = detect_mesh_interfaces()
    shared = share_token(config_dir)
    links: list[dict[str, Any]] = []
    for item in interfaces:
        open_to = item.network != "lan" or bool(shared)
        token = server_token or (shared if item.network == "lan" else "")
        url = f"http://{item.ip}:{port}" + (f"/?token={token}" if token else "")
        links.append(
            {**asdict(item), "url": url if open_to else "", "qr": qr_svg(url) if open_to else ""}
        )
    return {
        "listening_all": listening_all,
        "bind_host": effective_bind,
        "port": port,
        "lan_shared": bool(shared),
        "links": links,
    }
