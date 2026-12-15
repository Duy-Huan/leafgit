"""Tests for v1.26.0 features: Offline-First vendor assets, Advisor Pack, and Mesh Share."""

from __future__ import annotations

import io
import subprocess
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
    # No PDFs yet -> still creates summary + zip
    res0 = advisor.build_advisor_review_pack(repo, project_name="demo")
    assert (repo / res0["zip_path"]).is_file()
    assert res0["files"] == ["SUMMARY_FOR_ADVISOR.md"]

    # Lock a submission so baseline_sha branch is exercised, then edit main.tex
    proj = ProjectRegistry(config_dir=cfg_dir).get_project()
    submissions.submit_paper(proj, venue="NeurIPS", version_label="v1", auto_commit=True)
    (repo / "main.tex").write_text("\\documentclass{article}\\begin{document}V2\\end{document}\n")

    # With clean PDF, revise PDF, and rebuttal PDF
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


# --- 2. Direct Mesh Share (leafgit/mesh_share.py) ---


def test_mesh_share_config_and_classification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "cfg"
    assert mesh_share.is_mesh_share_enabled(cfg) is False
    mesh_share.set_mesh_share_enabled(True, cfg)
    assert mesh_share.is_mesh_share_enabled(cfg) is True

    # Corrupt JSON returns False
    (cfg / "mesh_share.json").write_text("{bad", encoding="utf-8")
    assert mesh_share.is_mesh_share_enabled(cfg) is False

    # Token lifecycle
    assert mesh_share.read_share_token(cfg) == ""
    tok1 = mesh_share.ensure_share_token(cfg)
    assert len(tok1) >= 20
    assert mesh_share.ensure_share_token(cfg) == tok1
    tok2 = mesh_share.ensure_share_token(cfg, rotate=True)
    assert tok2 != tok1

    # Interface classification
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

    # _run_text paths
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

    # detect_mesh_interfaces with mocked tailscale + ip output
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

    # Missing binaries
    monkeypatch.setattr(mesh_share.shutil, "which", lambda _name: None)
    assert mesh_share.detect_mesh_interfaces() == []

    # build_share_status
    monkeypatch.setattr(mesh_share, "detect_mesh_interfaces", lambda: ifaces)
    status = mesh_share.build_share_status(8765, config_dir=cfg, bind_host="0.0.0.0")
    assert status["listening_all"] is True
    assert status["token_active"] is True
    assert f"?token={tok2}" in status["links"][0]["url"]

    status_no_tok = mesh_share.build_share_status(
        8765, config_dir=cfg, active_token="", bind_host="127.0.0.1"
    )
    assert status_no_tok["listening_all"] is False
    assert "?token=" not in status_no_tok["links"][0]["url"]


# --- 3. Web API: /vendor/, Advisor endpoints, Remote Share endpoints ---


def test_web_v126_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_dir, _ = _init_project(tmp_path)
    client = TestClient(create_app(config_dir=cfg_dir, auth_token=""))

    # Offline-First vendor assets
    r_js = client.get("/vendor/tailwindcss.js")
    assert r_js.status_code == 200
    assert "javascript" in r_js.headers["content-type"]

    r_css = client.get("/vendor/xterm.css")
    assert r_css.status_code == 200
    assert "text/css" in r_css.headers["content-type"]

    r_404 = client.get("/vendor/does-not-exist.js")
    assert r_404.status_code == 404
    r_trav = client.get("/vendor/..%2Findex.html")
    assert r_trav.status_code == 404

    # Advisor PDF comments import (200 + 400)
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

    # Advisor Review Pack (404 before build, 200 after build)
    assert client.get("/api/reviews/advisor-pack-zip").status_code == 404
    r_pack = client.post("/api/reviews/advisor-pack")
    assert r_pack.status_code == 200
    assert "SUMMARY_FOR_ADVISOR.md" in r_pack.json()["files"]
    r_zip = client.get("/api/reviews/advisor-pack-zip")
    assert r_zip.status_code == 200
    assert r_zip.headers["content-type"] == "application/zip"

    # Remote share endpoints
    monkeypatch.setattr(
        mesh_share,
        "detect_mesh_interfaces",
        lambda: [mesh_share.MeshInterface("tailscale", "Tailscale", "tailscale0", "100.64.0.9")],
    )
    monkeypatch.setattr(server, "running", lambda: None)

    r_get = client.get("/api/remote/share")
    assert r_get.status_code == 200
    assert r_get.json()["enabled"] is False

    r_en = client.post("/api/remote/share/enable")
    assert r_en.status_code == 200
    assert r_en.json()["enabled"] is True
    assert r_en.json()["restarting"] is False
    assert "100.64.0.9" in r_en.json()["links"][0]["url"]

    r_rot = client.post("/api/remote/share/rotate")
    assert r_rot.status_code == 200
    assert r_rot.json()["links"][0]["url"] != r_en.json()["links"][0]["url"]

    r_dis = client.post("/api/remote/share/disable")
    assert r_dis.status_code == 200
    assert r_dis.json()["enabled"] is False

    # Restart=true branch when server.running() is active (uses detached schedule_share_restart)
    called: list[str] = []
    monkeypatch.setattr(server, "running", lambda: {"pid": 123, "port": 8765, "version": "1.26.1"})
    monkeypatch.setattr(server, "schedule_share_restart", lambda action: called.append(action))

    r_en2 = client.post("/api/remote/share/enable?restart=true")
    assert r_en2.json()["restarting"] is True
    assert "leafgit_token_" in r_en2.headers.get("set-cookie", "")
    r_rot2 = client.post("/api/remote/share/rotate?restart=true")
    assert r_rot2.json()["restarting"] is True
    assert "leafgit_token_" in r_rot2.headers.get("set-cookie", "")
    assert client.post("/api/remote/share/disable?restart=true").json()["restarting"] is True
    assert called == ["serve_share_on", "serve_share_rotate", "serve_share_off"]


# --- 4. Server helpers, CLI commands, and MCP tool ---


def test_server_share_helpers_and_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_dir, _ = _init_project(tmp_path)
    monkeypatch.setenv("LEAFGIT_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("LEAFGIT_APP_DIR", str(tmp_path / "app"))

    # Mock server.running/down/up so no real subprocess is spawned
    monkeypatch.setattr(server, "running", lambda: {"pid": 999, "port": 8765, "version": "1.26.0"})
    monkeypatch.setattr(server, "down", lambda: True)
    monkeypatch.setattr(server, "up", lambda port=None: port or 8765)

    assert server.serve_share_on() == 8765
    assert mesh_share.is_mesh_share_enabled(cfg_dir) is True
    assert server.serve_share_rotate() == 8765
    assert server.serve_share_off() is True
    assert mesh_share.is_mesh_share_enabled(cfg_dir) is False

    monkeypatch.setattr(server, "running", lambda: None)
    assert server.serve_share_off() is False

    # schedule_share_restart spawns detached subprocess (installed and dev modes)
    spawned: list[dict[str, Any]] = []
    with patch(
        "subprocess.Popen",
        side_effect=lambda cmd, **kw: spawned.append({"cmd": cmd, "kw": kw}),
    ):
        monkeypatch.setattr(server, "is_installed", lambda: False)
        server.schedule_share_restart("serve_share_on")
        monkeypatch.setattr(server, "is_installed", lambda: True)
        server.schedule_share_restart("serve_share_off")
    assert len(spawned) == 2
    assert spawned[0]["kw"]["start_new_session"] is True
    assert "PYTHONPATH" in spawned[1]["kw"]["env"]

    # CLI: lgit serve share [links|on|off|rotate|bad]
    runner = CliRunner()
    monkeypatch.setattr(
        mesh_share,
        "detect_mesh_interfaces",
        lambda: [mesh_share.MeshInterface("zerotier", "ZeroTier", "zt0", "10.147.20.4")],
    )
    assert runner.invoke(cli_app, ["serve", "share", "on"]).exit_code == 0
    assert runner.invoke(cli_app, ["serve", "share", "links"]).exit_code == 0
    assert runner.invoke(cli_app, ["serve", "share", "rotate"]).exit_code == 0
    assert runner.invoke(cli_app, ["serve", "share", "off"]).exit_code == 0
    assert runner.invoke(cli_app, ["serve", "share", "invalid"]).exit_code == 1

    monkeypatch.setattr(mesh_share, "detect_mesh_interfaces", lambda: [])
    res_empty = runner.invoke(cli_app, ["serve", "share", "links"])
    assert res_empty.exit_code == 0
    assert "No Tailscale" in res_empty.output

    # CLI: lgit submit advisor-pack
    res_pack = runner.invoke(cli_app, ["submit", "advisor-pack"])
    assert res_pack.exit_code == 0
    assert "Advisor Review Pack" in res_pack.output

    # MCP tool: build_advisor_review_pack
    from leafgit import mcp_server

    mcp_res: Any = mcp_server.build_advisor_review_pack()
    assert "SUMMARY_FOR_ADVISOR.md" in mcp_res["files"]
