"""Who reaches the server: this computer, Tailscale and ZeroTier; a Wi-Fi only when shared."""

from __future__ import annotations

import stat
from collections.abc import Iterator
from ipaddress import IPv4Network
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from typer.testing import CliRunner

from leafgit import mesh_share, server
from leafgit.cli import app as cli_app
from leafgit.web.app import create_app

TAIL, ZERO, WIFI = "100.90.0.1", "10.147.20.4", "192.168.1.5"
NETWORKS = [(TAIL, IPv4Network("100.64.0.0/10")), (ZERO, IPv4Network("10.147.20.0/24"))]
IP_OUTPUT = f"""1: lo    inet 127.0.0.1/8 scope host lo
2: wlan0    inet {WIFI}/24 brd 192.168.1.255 scope global wlan0
3: eth1    inet 100.70.0.9/10 scope global eth1
4: tailscale0    inet {TAIL}/32 scope global tailscale0
5: ztabc    inet {ZERO}/24 brd 10.147.20.255 scope global ztabc
6: wg0
"""


@pytest.fixture(autouse=True)
def addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mesh_share, "_run_text", lambda cmd: IP_OUTPUT if cmd[0] == "ip" else "")
    monkeypatch.setattr(mesh_share.shutil, "which", lambda name: name)


class Far:
    """The server as a device sees it: `client` calls `address` of this computer."""

    def __init__(self, config_dir: Path, token: str = "") -> None:
        self.app = create_app(config_dir=config_dir, auth_token=token)

    def browser(self, client: str, address: str) -> TestClient:
        async def seen(scope: Any, receive: Any, send: Any) -> None:
            if scope["type"] != "lifespan":
                scope["server"] = (address, 8765)
            await self.app(scope, receive, send)

        return TestClient(seen, base_url=f"http://{address}:8765", client=(client, 50000))


@pytest.fixture
def far(config_dir: Path) -> Iterator[Far]:
    yield Far(config_dir)


def test_only_real_interfaces_of_tailscale_and_zerotier_are_private() -> None:
    assert mesh_share.private_networks() == NETWORKS


@pytest.mark.parametrize(
    ("client", "address", "where"),
    [
        ("127.0.0.1", "127.0.0.1", "here"),
        ("100.99.1.1", "127.0.0.1", "here"),  # `tailscale serve` on this computer
        (WIFI, WIFI, "here"),
        ("testclient", "testserver", "here"),
        ("100.99.1.1", TAIL, "private"),
        ("10.147.20.9", ZERO, "private"),
        ("192.168.1.66", WIFI, "other"),
        ("192.168.1.66", TAIL, "other"),  # in the Wi-Fi, sent to the Tailscale address
        ("100.99.1.1", WIFI, "other"),
        ("10.147.21.9", ZERO, "other"),
    ],
)
def test_where_a_connection_comes_from(client: str, address: str, where: str) -> None:
    assert mesh_share.came_from(client, address, NETWORKS) == where


def test_own_devices_need_nothing(far: Far) -> None:
    for client, address in (
        ("127.0.0.1", "127.0.0.1"),
        ("100.99.1.1", TAIL),
        ("10.147.20.9", ZERO),
    ):
        browser = far.browser(client, address)
        assert browser.get("/").status_code == 200
        assert browser.get("/api/projects").status_code == 200


def test_a_wifi_is_closed_until_it_is_shared(far: Far, config_dir: Path) -> None:
    stranger = far.browser("192.168.1.66", WIFI)
    page = stranger.get("/")
    assert page.status_code == 403 and "not shared" in page.text and "<h1" in page.text
    for path in ("/api/projects", "/mcp", "/vendor/xterm.mjs", "/vscode/"):
        assert stranger.get(path).status_code == 403
    for path in ("/ws/events", "/ws/pty"):
        with pytest.raises(WebSocketDisconnect) as closed, stranger.websocket_connect(path):
            pass
        assert closed.value.code == 1008
    assert stranger.post("/api/remote/share", json={"on": True}).status_code == 403
    assert not mesh_share.share_token(config_dir)


def _links(browser: TestClient, on: bool | None = None) -> dict[str, dict[str, Any]]:
    path = "/api/remote/share"
    answer = browser.get(path) if on is None else browser.post(path, json={"on": on})
    assert answer.status_code == 200
    return {link["network"]: link for link in answer.json()["links"] if link["interface"] != "eth1"}


def test_the_link_opens_the_page_and_ends_with_the_sharing(far: Far, config_dir: Path) -> None:
    here = far.browser("127.0.0.1", "127.0.0.1")
    before = _links(here)
    assert before["lan"]["url"] == before["lan"]["qr"] == ""
    assert before["tailscale"]["url"] == f"http://{TAIL}:8765"
    assert before["tailscale"]["qr"].startswith("<svg")

    link = _links(here, on=True)["lan"]
    assert stat.S_IMODE((config_dir / mesh_share.TOKEN_FILE).stat().st_mode) == 0o600
    phone = far.browser("192.168.1.66", WIFI)
    assert "no longer valid" in phone.get("/").text
    assert phone.get("/?token=wrong").status_code == 403
    page = phone.get(link["url"])
    assert page.status_code == 200 and "token" not in str(page.url)
    assert page.history[0].headers["cache-control"] == "no-store"
    assert "max-age=15552000" in page.history[0].headers["set-cookie"].lower()
    assert phone.get("/api/projects").status_code == 200
    with phone.websocket_connect(f"ws://{WIFI}:8765/ws/events"):
        pass
    # A guest uses the page, but does not decide who else comes in.
    assert phone.post("/api/remote/share", json={"on": True}).status_code == 403
    other = far.browser("192.168.1.67", WIFI)
    token = link["url"].split("=")[1]
    for headers in ({"Authorization": f"Bearer {token}"}, {"X-LeafGit-Token": token}):
        assert other.get("/api/projects", headers=headers).status_code == 200

    assert _links(here, on=True)["lan"]["url"] != link["url"]
    assert phone.get("/api/projects").status_code == 403  # a new link ends the old ones
    phone.get(_links(here)["lan"]["url"])
    assert phone.get("/api/projects").status_code == 200
    assert _links(here, on=False)["lan"]["url"] == ""
    assert phone.get("/api/projects").status_code == 403


def test_with_server_mode_every_link_holds_its_token(config_dir: Path) -> None:
    far = Far(config_dir, token="server-token")
    here = far.browser("127.0.0.1", "127.0.0.1")
    here.get("/?token=server-token")
    links = _links(here, on=True)
    assert mesh_share.share_token(config_dir) not in str(links)
    for client, address, network in (
        ("192.168.1.66", WIFI, "lan"),
        ("100.99.1.1", TAIL, "tailscale"),
    ):
        device = far.browser(client, address)
        assert device.get("/api/projects").status_code in (401, 403)
        assert device.get(links[network]["url"]).status_code == 200
        assert device.get("/api/projects").status_code == 200


def test_the_terminal_shares_and_prints_codes(
    config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    up: list[int] = []
    state = {"pid": 1, "port": 8765}
    monkeypatch.setattr(server, "up", lambda: up.append(1) or 8765)
    monkeypatch.setattr(server, "running", lambda: state if up else None)
    run = CliRunner().invoke

    closed = run(cli_app, ["serve", "share", "--no-qr"])
    assert "`lgit serve share on` opens it" in closed.output and "lgit up" in closed.output
    assert run(cli_app, ["serve", "share", "maybe"]).exit_code == 2
    refused = run(cli_app, ["serve", "share", "on"])  # an agent has no terminal
    assert refused.exit_code == 1 and not mesh_share.share_token()

    monkeypatch.setattr("typer.testing._NamedTextIOWrapper.isatty", lambda _s: True, raising=False)
    monkeypatch.setattr("click.testing._NamedTextIOWrapper.isatty", lambda _s: True, raising=False)
    shared = run(cli_app, ["serve", "share", "on"])
    assert shared.exit_code == 0 and up == [1]
    assert f"http://{WIFI}:8765/?token={mesh_share.share_token()}" in shared.output
    assert "█" in shared.output and "keep it private" in shared.output
    assert run(cli_app, ["serve", "share", "off", "--no-qr"]).exit_code == 0
    assert not mesh_share.share_token()


def test_both_codes_hold_the_same_squares() -> None:
    rows = mesh_share._qr("http://10.0.0.1:8765").get_matrix()
    drawn = mesh_share.qr_text("http://10.0.0.1:8765").split("\n")
    light = {"█": (False, False), "▀": (False, True), "▄": (True, False), " ": (True, True)}
    back = [[light[c][half] for c in line] for line in drawn for half in (0, 1)]
    assert back[: len(rows)] == rows
    assert mesh_share.qr_svg("http://10.0.0.1:8765").count("h1v1h-1z") == sum(map(sum, rows))


@pytest.mark.parametrize(
    ("card", "ip", "label"),
    [
        ("wlp1s0", "192.168.1.5", "Local LAN (Wi-Fi)"),
        ("wlan0", "100.70.1.2", "Local LAN (Wi-Fi)"),  # a hotspot with Tailscale's addresses
        ("enp3s0", "192.168.1.6", "Local LAN (cable)"),
        ("enx00e04c680001", "10.0.0.7", "Local LAN (cable)"),
        ("eth0", "172.20.0.2", "Local LAN (cable)"),
    ],
)
def test_wifi_and_cable_are_both_the_local_lan(card: str, ip: str, label: str) -> None:
    from leafgit import mesh_share

    found = mesh_share._classify_interface(card, ip)
    assert found is not None
    assert (found.network, found.label) == ("lan", label)
    assert mesh_share.came_from("192.168.1.9", ip, []) == "other"  # closed until shared
