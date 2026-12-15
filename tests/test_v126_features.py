"""Tests for v1.26.x features: Offline-First vendor assets, Advisor Pack, and Direct Mesh Links."""

from __future__ import annotations

import io
import json
import socket
import subprocess
import urllib.request
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    TextStringObject,
)
from typer.testing import CliRunner

from leafgit import advisor, mesh_share, server, submissions
from leafgit.cli import app as cli_app
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app


def _make_annotated_pdf(comments: list[tuple[str, str, str]]) -> bytes:
    """Create a real PDF in memory with sticky-note / highlight annotations."""
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    annots = ArrayObject()
    for subtype, author, content in comments:
        annot = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Annot"),
                NameObject("/Subtype"): NameObject(subtype),
                NameObject("/Rect"): ArrayObject(
                    [FloatObject(72), FloatObject(700), FloatObject(200), FloatObject(720)]
                ),
                NameObject("/T"): TextStringObject(author),
                NameObject("/Contents"): TextStringObject(content),
            }
        )
        annots.append(writer._add_object(annot))
    if annots:
        page[NameObject("/Annots")] = annots
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _init_project(tmp_path: Path) -> tuple[Path, Path]:
    cfg_dir = tmp_path / "cfg"
    repo = tmp_path / "paper"
    repo.mkdir()
    (repo / "main.tex").write_text("\\documentclass{article}\\begin{document}Hi\\end{document}\n")
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "a@b.c"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True
    )
    reg = ProjectRegistry(config_dir=cfg_dir)
    reg.add_project("demo", str(repo), "")
    reg.set_active("demo")
    return cfg_dir, repo


# --- 1. Advisor Collaboration (leafgit/advisor.py) ---


def test_extract_pdf_comments_and_import(tmp_path: Path) -> None:
    pdf_bytes = _make_annotated_pdf(
        [
            ("/Text", "Prof. Tran", "Clarify Theorem 2 assumptions."),
            ("/Highlight", "", "Check baseline numbers in Table 1."),
            ("/FreeText", "Advisor", "   "),  # blank skipped
        ]
    )
    items = advisor.extract_pdf_comments(pdf_bytes)
    assert len(items) == 2
    assert items[0]["page"] == 1
    assert items[0]["author"] == "Prof. Tran"
    assert "Theorem 2" in items[0]["content"]
    assert items[1]["author"] == "Advisor"

    with pytest.raises(ValueError, match="PDF file is empty"):
        advisor.extract_pdf_comments(b"")
    with pytest.raises(ValueError, match="50 MB limit"):
        advisor.extract_pdf_comments(b"x" * (advisor.MAX_ADVISOR_PDF_BYTES + 1))
    with pytest.raises(ValueError, match="Invalid PDF file"):
        advisor.extract_pdf_comments(b"not-a-pdf")

    _, repo = _init_project(tmp_path)
    res = advisor.import_advisor_pdf_comments(repo, pdf_bytes, "advisor_draft.pdf")
    assert res["comment_count"] == 2
    assert (repo / res["rel_path"]).is_file()
    assert len(res["rows"]) == 2

    empty_pdf = _make_annotated_pdf([])
    with pytest.raises(ValueError, match="No text annotations"):
        advisor.import_advisor_pdf_comments(repo, empty_pdf, "empty.pdf")


def test_build_advisor_review_pack(tmp_path: Path) -> None:
    cfg_dir, repo = _init_project(tmp_path)
    res0 = advisor.build_advisor_review_pack(repo, project_name="demo")
    assert (repo / res0["zip_path"]).is_file()
    assert res0["files"] == ["SUMMARY_FOR_ADVISOR.md"]

    proj = ProjectRegistry(config_dir=cfg_dir).get_project()
    submissions.submit_paper(proj, venue="NeurIPS", version_label="v1", auto_commit=True)
    (repo / "main.tex").write_text("\\documentclass{article}\\begin{document}V2\\end{document}\n")

    (repo / "build").mkdir(parents=True, exist_ok=True)
    (repo / "build" / "main.pdf").write_bytes(b"%PDF-1.4 clean")
    (repo / "build" / "main_revise.pdf").write_bytes(b"%PDF-1.4 revise")
    from leafgit.reviews_manager import ReviewsManager

    rebuttal_pdf = ReviewsManager(repo).rebuttal_pdf_path()
    rebuttal_pdf.parent.mkdir(parents=True, exist_ok=True)
    rebuttal_pdf.write_bytes(b"%PDF-1.4 rebuttal")

    res1 = advisor.build_advisor_review_pack(repo, project_name="demo")
    assert "demo_clean.pdf" in res1["files"]
    assert "demo_revised_colored.pdf" in res1["files"]
    assert "demo_Response_to_Reviewers.pdf" in res1["files"]
    assert "SUMMARY_FOR_ADVISOR.md" in res1["files"]


# --- 2. Direct Mesh Links (leafgit/mesh_share.py) ---


def test_mesh_share_classification_and_links(monkeypatch: pytest.MonkeyPatch) -> None:
    ts = mesh_share._classify_interface("tailscale0", "100.88.1.2")
    assert ts is not None and ts.network == "tailscale"
    ts2 = mesh_share._classify_interface("utun3", "100.100.1.5")
    assert ts2 is not None and ts2.network == "tailscale"
    zt = mesh_share._classify_interface("ztks4abc", "10.147.20.5")
    assert zt is not None and zt.network == "zerotier"
    lan = mesh_share._classify_interface("wlan0", "192.168.1.42")
    assert lan is not None and lan.network == "lan"
    assert mesh_share._classify_interface("lo", "127.0.0.1") is None
    assert mesh_share._classify_interface("docker0", "172.17.0.1") is None
    assert mesh_share._classify_interface("eth0", "8.8.8.8") is None
    assert mesh_share._classify_interface("eth0", "not-an-ip") is None

    with patch("subprocess.run", side_effect=OSError("no bin")):
        assert mesh_share._run_text(["ip"]) == ""
    with patch(
        "subprocess.run",
        return_value=subprocess.CompletedProcess(["ip"], 1, stdout="err", stderr=""),
    ):
        assert mesh_share._run_text(["ip"]) == ""
    with patch(
        "subprocess.run",
        return_value=subprocess.CompletedProcess(["ip"], 0, stdout="ok", stderr=""),
    ):
        assert mesh_share._run_text(["ip"]) == "ok"

    ip_out = (
        "1: lo    inet 127.0.0.1/8 scope host lo\n"
        "2: wlp2s0    inet 192.168.1.50/24 brd 192.168.1.255 scope global wlp2s0\n"
        "3: zt12345    inet 10.147.20.9/24 scope global zt12345\n"
        "4: tailscale0    inet 100.77.2.3/32 scope global tailscale0\n"
        "malformed line without match\n"
    )
    monkeypatch.setattr(mesh_share.shutil, "which", lambda name: f"/usr/bin/{name}")

    def _fake_run_text(cmd: list[str]) -> str:
        if cmd[0] == "tailscale":
            return "100.77.2.3\ninvalid\n"
        return ip_out

    monkeypatch.setattr(mesh_share, "_run_text", _fake_run_text)
    ifaces = mesh_share.detect_mesh_interfaces()
    assert [i.network for i in ifaces] == ["tailscale", "zerotier", "lan"]

    monkeypatch.setattr(mesh_share.shutil, "which", lambda _name: None)
    assert mesh_share.detect_mesh_interfaces() == []

    monkeypatch.setattr(mesh_share, "detect_mesh_interfaces", lambda: ifaces)
    status = mesh_share.build_share_status(8765, bind_host="0.0.0.0")
    assert status["listening_all"] is True
    assert status["links"][0]["url"] == "http://100.77.2.3:8765"
    assert "?token=" not in status["links"][0]["url"]


# --- 3. Web API: /vendor/, Advisor endpoints, Direct Share Link ---


def test_web_v126_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_dir, _ = _init_project(tmp_path)
    client = TestClient(create_app(config_dir=cfg_dir, auth_token=""))

    r_js = client.get("/vendor/tailwindcss.js")
    assert r_js.status_code == 200
    assert "javascript" in r_js.headers["content-type"]

    r_css = client.get("/vendor/xterm.css")
    assert r_css.status_code == 200
    assert "text/css" in r_css.headers["content-type"]

    assert client.get("/vendor/does-not-exist.js").status_code == 404
    assert client.get("/vendor/..%2Findex.html").status_code == 404

    pdf_bytes = _make_annotated_pdf([("/Text", "Dr. Le", "Tighten abstract.")])
    r_imp = client.post(
        "/api/reviews/import-pdf-comments",
        files={"file": ("annotated.pdf", pdf_bytes, "application/pdf")},
    )
    assert r_imp.status_code == 200
    assert r_imp.json()["comment_count"] == 1

    r_bad = client.post(
        "/api/reviews/import-pdf-comments",
        files={"file": ("bad.pdf", b"not-pdf", "application/pdf")},
    )
    assert r_bad.status_code == 400

    assert client.get("/api/reviews/advisor-pack-zip").status_code == 404
    r_pack = client.post("/api/reviews/advisor-pack")
    assert r_pack.status_code == 200
    assert "SUMMARY_FOR_ADVISOR.md" in r_pack.json()["files"]
    r_zip = client.get("/api/reviews/advisor-pack-zip")
    assert r_zip.status_code == 200
    assert r_zip.headers["content-type"] == "application/zip"

    monkeypatch.setattr(
        mesh_share,
        "detect_mesh_interfaces",
        lambda: [mesh_share.MeshInterface("tailscale", "Tailscale", "tailscale0", "100.64.0.9")],
    )
    r_get = client.get("/api/remote/share")
    assert r_get.status_code == 200
    assert r_get.json()["links"][0]["url"] == "http://100.64.0.9:8765"


# --- 4. CLI commands & MCP tool ---


def test_cli_and_mcp_v126(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_dir, _ = _init_project(tmp_path)
    monkeypatch.setenv("LEAFGIT_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("LEAFGIT_APP_DIR", str(tmp_path / "app"))
    monkeypatch.setattr(server, "running", lambda: {"pid": 999, "port": 8765, "version": "1.26.1"})

    runner = CliRunner()
    monkeypatch.setattr(
        mesh_share,
        "detect_mesh_interfaces",
        lambda: [mesh_share.MeshInterface("zerotier", "ZeroTier", "zt0", "10.147.20.4")],
    )
    res_links = runner.invoke(cli_app, ["serve", "share"])
    assert res_links.exit_code == 0
    assert "http://10.147.20.4:8765" in res_links.output

    monkeypatch.setattr(mesh_share, "detect_mesh_interfaces", lambda: [])
    res_empty = runner.invoke(cli_app, ["serve", "share"])
    assert res_empty.exit_code == 0
    assert "No Tailscale" in res_empty.output

    res_pack = runner.invoke(cli_app, ["submit", "advisor-pack"])
    assert res_pack.exit_code == 0
    assert "Advisor Review Pack" in res_pack.output

    from leafgit import mcp_server

    mcp_res: Any = mcp_server.build_advisor_review_pack()
    assert "SUMMARY_FOR_ADVISOR.md" in mcp_res["files"]


# --- 5. Real-server regression gate: zero 401s, binds 0.0.0.0, accepts Tailscale IP Host ---


def test_real_server_direct_mesh_links_no_401(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real `lgit up` server must bind 0.0.0.0 without token lockouts, serve /api/projects
    with HTTP 200 on both 127.0.0.1 and Tailscale IP Host headers, and expose clean URLs."""
    cfg_dir, _ = _init_project(tmp_path)
    monkeypatch.setenv("LEAFGIT_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("LEAFGIT_APP_DIR", str(tmp_path / "app"))

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    base = f"http://127.0.0.1:{port}"
    server.up(port)
    try:
        # Localhost access works with 200 and lists registered project
        with urllib.request.urlopen(f"{base}/api/projects", timeout=5) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert data["active_project"] == "demo"

        # Simulated Tailscale IP Host header also returns 200 (no 401, no 403)
        req_ts = urllib.request.Request(
            f"{base}/api/projects",
            headers={"Host": f"100.64.0.9:{port}"},
        )
        with urllib.request.urlopen(req_ts, timeout=5) as resp_ts:
            assert resp_ts.status == 200
            data_ts = json.loads(resp_ts.read().decode("utf-8"))
            assert data_ts["active_project"] == "demo"

        # /api/remote/share reports listening_all=True and clean links with no ?token=
        with urllib.request.urlopen(f"{base}/api/remote/share", timeout=5) as resp_sh:
            assert resp_sh.status == 200
            sh = json.loads(resp_sh.read().decode("utf-8"))
            assert sh["listening_all"] is True
            for item in sh["links"]:
                assert "?token=" not in item["url"]
    finally:
        server.down()
