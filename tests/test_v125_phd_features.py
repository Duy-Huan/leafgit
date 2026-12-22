"""Comprehensive tests for v1.25.0 optional PhD Researcher features (100% line & branch)."""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit import (
    latex_ocr,
    mcp_server,
    pre_submit,
    presentation,
    submissions,
    synctex_mapper,
)
from leafgit.agent_runner import AgentError
from leafgit.cli import app as cli_app
from leafgit.compiler import CompileErrorItem, CompileResult, LatexCompiler
from leafgit.registry import ProjectConfig, ProjectRegistry
from leafgit.reviews_manager import ReviewsManager
from leafgit.web.app import create_app

runner = CliRunner()


def _make_repo(path: Path, body: str = "") -> ProjectConfig:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.email", "qa@leafgit.local"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.name", "QA"], cwd=path, check=True)
    tex = body or (
        "\\documentclass{article}\n"
        "\\title{Sample Paper}\n"
        "\\author{Anonymous Authors}\n"
        "\\begin{document}\n"
        "\\begin{abstract}We propose a fast method. It improves accuracy.\\end{abstract}\n"
        "\\section{Introduction}\n"
        "This paper studies an important problem. Our approach is simple.\n"
        "\\end{document}\n"
    )
    (path / "main.tex").write_text(tex, encoding="utf-8")
    subprocess.run(["git", "add", "main.tex"], cwd=path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=path, check=True)
    return ProjectConfig(name="paper", local_path=str(path), overleaf_id="", main_tex="main.tex")


def _register(cfg: Path, proj: ProjectConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LEAFGIT_CONFIG_DIR", str(cfg))
    reg = ProjectRegistry(config_dir=cfg)
    reg.add_project(proj.name, proj.local_path, proj.overleaf_id)
    reg.set_active(proj.name)


def _fake_png(width: int, height: int = 100) -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", width, height)
    )


def _fake_jpeg(width: int, height: int = 100) -> bytes:
    # SOI + APP0 (length 4) + SOF0 (length 11, precision 8, height, width)
    return (
        b"\xff\xd8"
        b"\xff\xe0\x00\x04xx"
        b"\xff\xd0"
        b"\xff\xc0\x00\x0b\x08" + struct.pack(">HH", height, width) + b"\x03\x01\x11\x00"
    )


class TestPreSubmitGate:
    def test_image_width_parser_branches(self, tmp_path: Path) -> None:
        p_png = tmp_path / "a.png"
        p_png.write_bytes(_fake_png(1200))
        assert pre_submit._image_pixel_width(p_png) == 1200

        p_jpg = tmp_path / "b.jpg"
        p_jpg.write_bytes(_fake_jpeg(640))
        assert pre_submit._image_pixel_width(p_jpg) == 640

        p_bad = tmp_path / "c.jpg"
        p_bad.write_bytes(b"\xff\xd8\x00\x01\xff\xe1\x00\x01" + b"\x00" * 16)
        assert pre_submit._image_pixel_width(p_bad) is None

        p_short = tmp_path / "d.jpg"
        p_short.write_bytes(b"\xff\xd8\xff\xe1\x00\x08xxxx")
        assert pre_submit._image_pixel_width(p_short) is None

        p_eof = tmp_path / "e.jpg"
        p_eof.write_bytes(b"\xff\xd8" + b"\x00" * 10)
        assert pre_submit._image_pixel_width(p_eof) is None

        p_tiny = tmp_path / "f.jpg"
        p_tiny.write_bytes(b"\xff\xd8\x00\x01")
        assert pre_submit._image_pixel_width(p_tiny) is None

        p_corrupt = tmp_path / "g.png"
        p_corrupt.write_bytes(b"not-a-png")
        assert pre_submit._image_pixel_width(p_corrupt) is None

        assert pre_submit._image_pixel_width(tmp_path / "missing.png") is None

    def test_pdf_info_branches(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        pdf = tmp_path / "x.pdf"
        assert pre_submit._pdf_info(pdf) == {}
        pdf.write_bytes(b"%PDF-1.4\n")
        monkeypatch.setattr(shutil, "which", lambda _n: None)
        assert pre_submit._pdf_info(pdf) == {}

        monkeypatch.setattr(shutil, "which", lambda _n: "/usr/bin/pdfinfo")
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda *a, **kw: subprocess.CompletedProcess(a[0], 1, stdout="", stderr="err"),
        )
        assert pre_submit._pdf_info(pdf) == {}

        monkeypatch.setattr(
            subprocess,
            "run",
            lambda *a, **kw: subprocess.CompletedProcess(
                a[0],
                0,
                stdout="Pages:          10\nAuthor:         Jane Doe\nno-colon\n",
                stderr="",
            ),
        )
        info = pre_submit._pdf_info(pdf)
        assert info["Pages"] == "10"
        assert info["Author"] == "Jane Doe"

    def test_all_pre_submit_checks_pass_warn_fail(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        tex = (
            "\\documentclass{article}\n"
            "\\author{Jane Doe}\n"
            "\\thanks{NSF Grant}\n"
            "\\begin{document}\n"
            "Contact jane@uni.edu or https://github.com/janedoe/repo and "
            "https://github.com/anonymous/repo.\n"
            "See [?] and TODO: finish.\n"
            "\\includegraphics{fig_small}\n"
            "\\includegraphics{fig_missing}\n"
            "\\includegraphics{fig_vec.pdf}\n"
            "\\section*{Acknowledgments}\n"
            "Thanks!\n"
            "\\end{document}\n"
        )
        proj = _make_repo(tmp_path / "paper", tex)
        (proj.path / "fig_small.png").write_bytes(_fake_png(400))
        (proj.path / "fig_vec.pdf").write_bytes(b"%PDF-1.4\n")
        build = proj.path / "build"
        build.mkdir()
        (build / "main.pdf").write_bytes(b"%PDF-1.4\n")
        (build / "main.log").write_text(
            "LaTeX Warning: Citation `foo' on page 1 undefined.\n"
            "LaTeX Warning: Reference `sec:x' on page 1 undefined.\n"
            "Overfull \\hbox (15.2pt too wide) in paragraph at lines 10--12\n"
            "Overfull \\hbox (2.0pt too wide) in paragraph at lines 14--15\n",
            encoding="utf-8",
        )
        # Make main.tex newer than build/main.pdf to trigger stale warning
        old_t = (build / "main.pdf").stat().st_mtime - 10
        os.utime(build / "main.pdf", (old_t, old_t))

        monkeypatch.setattr(
            pre_submit, "_pdf_info", lambda _p: {"Pages": "12", "Author": "Jane Doe"}
        )
        rep = pre_submit.run_pre_submit_check(
            proj.path, "main.tex", venue_preset="neurips", max_words=1
        )
        assert rep.passed is False
        by_id = {i.id: i for i in rep.items}
        assert by_id["anonymity"].status == "fail"
        assert by_id["unresolved_refs"].status == "fail"
        assert by_id["todo_markers"].status == "warn"
        assert by_id["overfull_hbox"].status == "warn"
        assert by_id["page_word_limits"].status == "fail"
        assert by_id["figure_quality"].status == "fail"
        assert by_id["build_freshness"].status == "warn"

        # Now test clean passing paper (single-blind + double-blind clean + low-res warn)
        proj2 = _make_repo(
            tmp_path / "clean_paper",
            "\\documentclass{article}\n\\author{Anonymous}\n\\begin{document}\n"
            "\\includegraphics{low.png}\nHello world.\n\\end{document}\n",
        )
        (proj2.path / "low.png").write_bytes(_fake_png(300))
        monkeypatch.setattr(pre_submit, "_pdf_info", lambda _p: {"Pages": "4", "Author": ""})
        rep2 = pre_submit.run_pre_submit_check(proj2.path, "main.tex", venue_preset="unknown_key")
        assert rep2.passed is True
        assert rep2.venue_preset == "custom"
        assert {i.id: i.status for i in rep2.items}["figure_quality"] == "warn"

        # Double-blind clean + fresh PDF + high-res image + corrupt png (width=None) + missing input
        (proj2.path / "low.png").write_bytes(_fake_png(1200))
        (proj2.path / "corrupt.png").write_bytes(b"not-an-image")
        (proj2.path / "main.tex").write_text(
            "\\documentclass{article}\n\\author{Anonymous}\n\\begin{document}\n"
            "\\input{ghost_sec}\n\\includegraphics{low.png}\n"
            "\\includegraphics{corrupt.png}\nHello world.\n\\end{document}\n",
            encoding="utf-8",
        )
        b2 = proj2.path / "build"
        b2.mkdir()
        (b2 / "main.pdf").write_bytes(b"%PDF-1.4\n")
        future_t = (proj2.path / "main.tex").stat().st_mtime + 10
        os.utime(b2 / "main.pdf", (future_t, future_t))
        rep3 = pre_submit.run_pre_submit_check(proj2.path, "main.tex", double_blind=True)
        assert rep3.passed is True
        assert rep3.warn_count == 0


class TestOcrPresentationRebuttalAndSynctex:
    def test_latex_ocr_unit_and_api(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        proj = _make_repo(tmp_path / "paper")
        cfg = tmp_path / "cfg"
        _register(cfg, proj, monkeypatch)

        with pytest.raises(ValueError, match="empty"):
            latex_ocr.ocr_image_to_latex(proj.path, b"", "a.png")
        with pytest.raises(ValueError, match="10 MB"):
            latex_ocr.ocr_image_to_latex(proj.path, b"x" * (10 * 1024 * 1024 + 1), "a.png")
        with pytest.raises(ValueError, match="Unsupported"):
            latex_ocr.ocr_image_to_latex(proj.path, b"abc", "a.bmp")

        monkeypatch.setattr(
            latex_ocr,
            "run_agent",
            lambda *a, **kw: "```latex\n\\begin{equation}E=mc^2\\end{equation}\n```",
        )
        out = latex_ocr.ocr_image_to_latex(proj.path, _fake_png(100), "eq.png", kind="equation")
        assert "E=mc^2" in out["latex"]

        monkeypatch.setattr(latex_ocr, "run_agent", lambda *a, **kw: "\\alpha + \\beta")
        out2 = latex_ocr.ocr_image_to_latex(proj.path, _fake_png(100), "eq.png", kind="auto")
        assert out2["latex"] == "\\alpha + \\beta"

        monkeypatch.setattr(latex_ocr, "run_agent", lambda *a, **kw: "   ")
        with pytest.raises(RuntimeError, match="empty"):
            latex_ocr.ocr_image_to_latex(proj.path, _fake_png(100), "eq.png")

        def fail_agent(*a: Any, **kw: Any) -> str:
            raise AgentError("cli offline")

        monkeypatch.setattr(latex_ocr, "run_agent", fail_agent)
        with pytest.raises(RuntimeError, match="cli offline"):
            latex_ocr.ocr_image_to_latex(proj.path, _fake_png(100), "eq.png")

        # Web API /api/latex/ocr (400, 502, 200)
        client = TestClient(create_app(config_dir=cfg))
        r400 = client.post("/api/latex/ocr", files={"file": ("bad.bmp", b"123", "image/bmp")})
        assert r400.status_code == 400
        r502 = client.post(
            "/api/latex/ocr", files={"file": ("ok.png", _fake_png(100), "image/png")}
        )
        assert r502.status_code == 502
        monkeypatch.setattr(latex_ocr, "run_agent", lambda *a, **kw: "x^2")
        r200 = client.post(
            "/api/latex/ocr",
            files={"file": ("ok.png", _fake_png(100), "image/png")},
            data={"kind": "table", "provider": "claude"},
        )
        assert r200.status_code == 200
        assert r200.json()["latex"] == "x^2"

    def test_presentation_generator_api_cli_and_mcp(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        tex = (
            "\\documentclass{article}\n"
            "\\title{Deep Vision}\n"
            "\\author{Alice}\n"
            "\\begin{document}\n"
            "\\begin{abstract}Short abstract sentence here. Second point.\\end{abstract}\n"
            "\\section{Method}\n"
            "Our method works well in practice.\n"
            "\\begin{figure}\\includegraphics{fig1.png}\\caption{Architecture}\\end{figure}\n"
            "\\begin{figure}\\caption{No image}\\end{figure}\n"
            "\\section{Empty}\n"
            "\\end{document}\n"
        )
        proj = _make_repo(tmp_path / "paper", tex)
        cfg = tmp_path / "cfg"
        _register(cfg, proj, monkeypatch)

        def fake_compile(
            self: LatexCompiler,
            project_dir: Path,
            main_tex: str = "main.tex",
            engine: str = "pdflatex",
            **kw: Any,
        ) -> CompileResult:
            out = project_dir / "build" / f"{Path(main_tex).stem}.pdf"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"%PDF-1.4\n%fake\n")
            return CompileResult(
                success=True, pdf_path=str(out), engine=engine, duration_ms=10, errors=[]
            )

        monkeypatch.setattr(LatexCompiler, "compile", fake_compile)

        client = TestClient(create_app(config_dir=cfg))
        assert client.get("/api/presentation/pdf?kind=slides").status_code == 404

        r_slides = client.post(
            "/api/presentation/generate",
            json={"kind": "slides", "theme": "Madrid", "aspect": "169", "compile_pdf": True},
        )
        assert r_slides.status_code == 200
        assert r_slides.json()["compile_success"] is True
        assert client.get("/api/presentation/pdf?kind=slides").status_code == 200

        r_poster = client.post(
            "/api/presentation/generate",
            json={"kind": "poster", "compile_pdf": True},
        )
        assert r_poster.status_code == 200
        assert client.get("/api/presentation/pdf?kind=poster").status_code == 200

        # CLI commands & MCP tool
        c1 = runner.invoke(cli_app, ["present", "slides", "--aspect", "43", "--no-compile"])
        assert c1.exit_code == 0
        c2 = runner.invoke(cli_app, ["present", "poster", "--no-compile"])
        assert c2.exit_code == 0
        c3 = runner.invoke(cli_app, ["submit", "check", "--preset", "ieee_conf"])
        assert c3.exit_code == 0

        m_pres = mcp_server.generate_paper_presentation(kind="slides", compile_pdf=False)
        assert m_pres["tex_path"] == "others/presentation/presentation.tex"
        m_pre = mcp_server.pre_submit_check(venue_preset="custom")
        assert m_pre["project"] == proj.name

        # Paper with no abstract + missing \input + empty section
        assert presentation._sentences("   ") == []
        proj_min = _make_repo(
            tmp_path / "min_paper",
            "\\documentclass{article}\\begin{document}\\input{missing_ch}\\end{document}\n",
        )
        assert presentation.generate_presentation(proj_min.path, kind="slides", compile_pdf=False)[
            "tex_path"
        ].endswith("presentation.tex")
        assert presentation.generate_presentation(proj_min.path, kind="poster", compile_pdf=False)[
            "tex_path"
        ].endswith("poster.tex")

    def test_rebuttal_diff_link_pdf_and_synctex_inverse(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        proj = _make_repo(tmp_path / "paper")
        cfg = tmp_path / "cfg"
        _register(cfg, proj, monkeypatch)

        # Lock submission R1, then edit main.tex so Revise diff has added lines
        submissions.submit_paper(proj, venue="IEEE")
        (proj.path / "main.tex").write_text(
            (proj.path / "main.tex")
            .read_text(encoding="utf-8")
            .replace("\\end{document}", "\nAdded ablation study paragraph.\n\\end{document}"),
            encoding="utf-8",
        )

        rm = ReviewsManager(proj.path)
        rm.save_review("r1.md", "1. Please add an ablation study.\n")
        parsed = rm.parse_review_markdown("r1.md")
        item_id = parsed["rows"][0]["item_id"]

        client = TestClient(create_app(config_dir=cfg))
        assert client.get("/api/reviews/rebuttal-pdf").status_code == 404
        assert (
            client.post(
                "/api/reviews/link-diff", json={"review_file": "missing.md", "item_id": "C1"}
            ).status_code
            == 404
        )
        assert (
            client.post(
                "/api/reviews/link-diff", json={"review_file": "r1.md", "item_id": "NOPE"}
            ).status_code
            == 404
        )

        r_link = client.post(
            "/api/reviews/link-diff",
            json={"review_file": "r1.md", "item_id": item_id, "file_path": "main.tex"},
        )
        assert r_link.status_code == 200
        assert "Added ablation" in r_link.json()["item"]["linked_diff_excerpt"]

        # MCP link tool + explicit baseline_sha branch
        m_link = mcp_server.link_review_to_revise_diff("r1.md", item_id)
        assert m_link["item"]["item_id"] == item_id
        row_exp = rm.auto_link_revise_diff("r1.md", item_id, baseline_sha="HEAD")
        assert row_exp["linked_baseline_sha"] == "HEAD"

        # Export rebuttal with mocked compile_pdf=True
        def fake_compile(
            self: LatexCompiler,
            project_dir: Path,
            main_tex: str = "main.tex",
            engine: str = "pdflatex",
            **kw: Any,
        ) -> CompileResult:
            out = project_dir / "build" / f"{Path(main_tex).stem}.pdf"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"%PDF-1.4\n%rebuttal\n")
            return CompileResult(
                success=True, pdf_path=str(out), engine=engine, duration_ms=5, errors=[]
            )

        monkeypatch.setattr(LatexCompiler, "compile", fake_compile)
        r_exp = client.post(
            "/api/reviews/export-rebuttal",
            json={"review_files": ["r1.md"], "compile_pdf": True},
        )
        assert r_exp.status_code == 200
        assert r_exp.json()["compile_success"] is True
        assert client.get("/api/reviews/rebuttal-pdf").status_code == 200

        # Precheck endpoint
        r_pre = client.post("/api/submissions/precheck", json={"venue_preset": "custom"})
        assert r_pre.status_code == 200

        # Inverse SyncTeX: clean hit, revise_mapped hit, and fallback
        monkeypatch.setattr(
            synctex_mapper,
            "_run_synctex_edit",
            lambda root, pdf, page, x, y: (root / "main.tex", 5),
        )
        r_inv1 = client.post(
            "/api/latex/synctex-inverse", json={"page": 1, "x_pt": 100, "y_pt": 100}
        )
        assert r_inv1.status_code == 200
        inv1 = r_inv1.json()
        assert (inv1["file"], inv1["line"], inv1["method"]) == ("main.tex", 5, "synctex")
        assert inv1["column"] is None

        rev_tex = proj.path / "build" / "main_revise.tex"
        rev_tex.parent.mkdir(parents=True, exist_ok=True)
        rev_tex.write_text("\\DIFadd{Added ablation study paragraph.}\n", encoding="utf-8")
        (proj.path / "build" / "main_revise.pdf").write_bytes(b"%PDF-1.4\n")
        (proj.path / "z_other.tex").write_text("unrelated content\n", encoding="utf-8")
        (proj.path / "a_partial.tex").write_text("Added ablation study.\n", encoding="utf-8")
        monkeypatch.setattr(
            synctex_mapper,
            "_run_synctex_edit",
            lambda root, pdf, page, x, y: (rev_tex, 1),
        )
        r_inv2 = client.post(
            "/api/latex/synctex-inverse",
            json={"page": 1, "x_pt": 100, "y_pt": 100, "mode": "revise"},
        )
        assert r_inv2.status_code == 200
        assert r_inv2.json()["file"] == "main.tex"
        assert r_inv2.json()["method"] == "revise_mapped"

        # Revise tex with empty snippet and unmatched snippet -> falls back cleanly
        rev_tex.write_text("   \n", encoding="utf-8")
        assert (
            synctex_mapper.synctex_inverse(proj.path, "main.tex", 1, 10, 10, mode="revise")["file"]
            == "build/main_revise.tex"
        )
        rev_tex.write_text("qqqjjjvvvkkk 1234567890\n", encoding="utf-8")
        assert (
            synctex_mapper.synctex_inverse(proj.path, "main.tex", 1, 10, 10, mode="revise")["file"]
            == "build/main_revise.tex"
        )

        monkeypatch.setattr(synctex_mapper, "_run_synctex_edit", lambda *a: None)
        r_inv3 = client.post(
            "/api/latex/synctex-inverse",
            json={
                "page": 1,
                "x_pt": 100,
                "y_pt": 100,
                "selected_text": "Added ablation study paragraph",
            },
        )
        assert r_inv3.status_code == 200
        # Clean-PDF synctex_inverse refines anchor line using selected_text when matched.
        monkeypatch.setattr(
            synctex_mapper,
            "_run_synctex_edit",
            lambda root, pdf, page, x, y: (proj.path / "main.tex", 1),
        )
        r_ref = synctex_mapper.synctex_inverse(
            proj.path, "main.tex", 1, 10, 10, selected_text="Added ablation study paragraph"
        )
        assert r_ref["file"] == "main.tex" and r_ref["method"] == "synctex"
        r_unmatched = synctex_mapper.synctex_inverse(
            proj.path, "main.tex", 1, 10, 10, selected_text="zzz_nomatch_token_999"
        )
        assert r_unmatched["file"] == "main.tex" and r_unmatched["line"] == 1
        assert r_inv3.json()["file"] == "main.tex"

        # Also test auto_link_revise_diff when no submission is locked & with comment line
        proj_nolock = _make_repo(tmp_path / "nolock_paper")
        (proj_nolock.path / "main.tex").write_text(
            (proj_nolock.path / "main.tex").read_text(encoding="utf-8") + "\n% comment only\n",
            encoding="utf-8",
        )
        rm_nl = ReviewsManager(proj_nolock.path)
        rm_nl.save_review("r_nl.md", "1. Clarify notation.\n")
        p_nl = rm_nl.parse_review_markdown("r_nl.md")
        row_nl = rm_nl.auto_link_revise_diff("r_nl.md", p_nl["rows"][0]["item_id"])
        assert row_nl["linked_baseline_sha"] == ""

        # Compile error branch coverage in presentation & reviews_manager
        def fail_compile(
            self: LatexCompiler, project_dir: Path, main_tex: str = "main.tex", **kw: Any
        ) -> CompileResult:
            return CompileResult(
                success=False,
                engine="pdflatex",
                duration_ms=1,
                errors=[CompileErrorItem(message="boom")],
            )

        monkeypatch.setattr(LatexCompiler, "compile", fail_compile)
        assert (
            presentation.generate_presentation(proj.path, compile_pdf=True)["compile_success"]
            is False
        )
        assert rm.export_rebuttal_letter(["r1.md"], compile_pdf=True)["compile_success"] is False
