"""Tests for Paper Submission Lifecycle & Revise Mode (domain, compiler, API, CLI)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit import submissions, versions
from leafgit.cli import app as cli_app
from leafgit.compiler import (
    CompileErrorItem,
    CompileResult,
    LatexCompiler,
    ReviseDiffOptions,
    inject_revise_preamble,
    pdf_path_for,
    revise_pdf_path_for,
)
from leafgit.event_bus import EventBus
from leafgit.git_ops import GitManager
from leafgit.github_repo import GitHubError
from leafgit.overleaf_wrapper import _is_private
from leafgit.registry import ProjectConfig, ProjectRegistry
from leafgit.web.app import create_app
from leafgit.web.submission_routes import submission_router

runner = CliRunner()


def _make_tex_repo(path: Path, body: str = "Initial manuscript text.") -> ProjectConfig:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Test Author"], check=True)
    subprocess.run(
        ["git", "-C", str(path), "config", "user.email", "author@example.com"], check=True
    )
    gm = GitManager(path)
    (path / "main.tex").write_text(
        f"\\documentclass{{article}}\n\\begin{{document}}\n{body}\n\\end{{document}}\n",
        encoding="utf-8",
    )
    gm.commit("init paper")
    return ProjectConfig(
        name="paper", local_path=str(path), overleaf_id="local_only", main_tex="main.tex"
    )


def _register(config_dir: Path, proj: ProjectConfig) -> None:
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(
        name=proj.name,
        local_path=str(proj.path),
        overleaf_id="local_only",
        main_tex=proj.main_tex,
    )
    reg.set_active(proj.name)


class TestTagAndColorHelpers:
    def test_normalize_color_hex(self) -> None:
        assert submissions.normalize_color_hex(" #1D4ED8 ") == "#1d4ed8"
        for bad in ("blue", "#12345", "#1234567", "#gggggg", "1d4ed8"):
            with pytest.raises(submissions.SubmissionError):
                submissions.normalize_color_hex(bad)

    def test_build_submission_tag_variants(self) -> None:
        assert (
            submissions.build_submission_tag(1, "IEEE TITS", "v1.0") == "submit-r1-ieee-tits-v1.0"
        )
        assert submissions.build_submission_tag(1, "", "") == "submit-r1-v1.0"
        assert submissions.build_submission_tag(2, "   ", "!!!") == "submit-r2-v2.0"
        long_venue = "International Conference on Extremely Long Academic Venue Names 2026"
        tag = submissions.build_submission_tag(3, long_venue, "v3.1")
        assert tag.startswith("submit-r3-")
        assert tag.endswith("-v3.1")
        assert len(tag) <= 60
        assert versions.NAME.fullmatch(tag)

    def test_build_submission_tag_rejects_invalid(self) -> None:
        with pytest.raises(submissions.SubmissionError, match="round must be 1"):
            submissions.build_submission_tag(0, "IEEE", "v1.0")
        with pytest.raises(submissions.SubmissionError, match="Invalid submission tag"):
            submissions.build_submission_tag(1, "", "v1.lock")


class TestStatePersistence:
    def test_load_save_and_errors(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        assert submissions.load_state(repo).status == "draft"
        assert _is_private(submissions.STATE_REL_PATH.parts)

        p = submissions.state_path(repo)
        p.parent.mkdir(parents=True)
        p.write_text("", encoding="utf-8")
        assert submissions.load_state(repo).status == "draft"

        p.write_text("- not-a-dict\n", encoding="utf-8")
        with pytest.raises(submissions.SubmissionError, match="Invalid format"):
            submissions.load_state(repo)

        p.write_text(":\n  - [\n", encoding="utf-8")
        with pytest.raises(submissions.SubmissionError, match="Cannot read"):
            submissions.load_state(repo)

        p.write_text("status: bogus_state\n", encoding="utf-8")
        with pytest.raises(submissions.SubmissionError, match="Invalid submission state"):
            submissions.load_state(repo)

        st = submissions.SubmissionState(status="submitted")
        submissions.save_state(repo, st)
        assert submissions.load_state(repo).status == "submitted"


class TestSubmissionLifecycle:
    def test_full_lifecycle_persists_across_commits_and_versions(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        proj = _make_tex_repo(tmp_path / "paper")
        gm = GitManager(proj.path)

        # Dirty working tree refused unless auto_commit=True (also test >5 files preview)
        for i in range(6):
            (proj.path / f"extra_{i}.tex").write_text("draft\n", encoding="utf-8")
        with pytest.raises(submissions.SubmissionError, match=r"\+1 more"):
            submissions.submit_paper(proj, venue="IEEE TITS")

        # Auto-commit locks cleanly as R1
        r1 = submissions.submit_paper(
            proj,
            venue="IEEE TITS",
            note="Initial submission",
            auto_commit=True,
        )
        assert r1["record"]["id"] == "sub-001"
        assert r1["record"]["tag"] == "submit-r1-ieee-tits-v1.0"
        assert r1["state"]["status"] == "submitted"
        r1_sha = r1["record"]["commit_sha"]

        # Make several new commits and a regular version tag; R1 lock stays immutable
        (proj.path / "main.tex").write_text(
            "\\documentclass{article}\n\\begin{document}\nRevised draft 1.\n\\end{document}\n",
            encoding="utf-8",
        )
        gm.commit("revise 1")
        versions.create(proj, "v1.1", "working checkpoint")
        (proj.path / "main.tex").write_text(
            "\\documentclass{article}\n\\begin{document}\nRevised draft 2.\n\\end{document}\n",
            encoding="utf-8",
        )
        gm.commit("revise 2")

        # Log major revision -> enters Revise Mode automatically
        rec, state = submissions.log_decision(
            proj.path, decision="major_revision", note="Address reviewer 2"
        )
        assert rec.decision.status == "major_revision"
        assert rec.decision.decided_at is not None
        assert state.status == "revising"
        assert state.revise.enabled is True
        assert state.revise.baseline_id == "sub-001"

        opts = submissions.revise_diff_options(proj.path)
        assert opts is not None
        assert opts.baseline_sha == r1_sha
        assert opts.color_hex == "#1d4ed8"
        assert opts.show_deletions is False

        # Submit Round 2 (clean tree, with publish_release mocked success)
        monkeypatch.setattr(
            versions,
            "release",
            lambda p, name, *, title=None: f"https://github.com/u/r/releases/{name}?t={title}",
        )
        r2 = submissions.submit_paper(
            proj,
            venue="IEEE TITS",
            version_label="v2.0",
            publish_release=True,
        )
        assert r2["record"]["id"] == "sub-002"
        assert r2["record"]["round"] == 2
        assert r2["record"]["tag"] == "submit-r2-ieee-tits-v2.0"
        assert "[Submit R2] IEEE TITS" in r2["release_url"]
        assert r2["state"]["status"] == "submitted"
        assert r2["state"]["revise"]["enabled"] is False

        # Can re-enable Revise Mode comparing against R1 baseline even after R2!
        st = submissions.configure_revise_mode(
            proj.path,
            enabled=True,
            baseline_id="sub-001",
            color_hex="#DC2626",
            show_deletions=True,
        )
        assert st.status == "revising"
        assert st.revise.baseline_id == "sub-001"
        assert st.revise.color_hex == "#dc2626"
        assert st.revise.show_deletions is True

        # Disable Revise Mode restores status based on active submission's decision
        st = submissions.configure_revise_mode(proj.path, enabled=False)
        assert st.status == "submitted"

        # Log Accepted
        rec_acc, st_acc = submissions.log_decision(
            proj.path, decision="accepted", note="Camera ready!"
        )
        assert rec_acc.id == "sub-002"
        assert st_acc.status == "accepted"

        # Turn Revise Mode ON then OFF when active decision is accepted -> restores accepted
        submissions.configure_revise_mode(proj.path, enabled=True)
        assert submissions.configure_revise_mode(proj.path, enabled=False).status == "accepted"

    def test_validation_and_decision_branches(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        proj = _make_tex_repo(tmp_path / "paper")

        # Cannot enable revise mode or log decision before any submission
        with pytest.raises(submissions.SubmissionError, match="Lock a submission first"):
            submissions.configure_revise_mode(proj.path, enabled=True)
        with pytest.raises(submissions.SubmissionError, match="No locked submission"):
            submissions.log_decision(proj.path, decision="accepted")
        with pytest.raises(submissions.SubmissionError, match="Unknown decision"):
            submissions.log_decision(proj.path, decision="bogus")
        with pytest.raises(submissions.SubmissionError, match="No locked submission baseline"):
            submissions.revise_diff_options(proj.path, force=True)

        # Invalid round / custom tag without prefix
        with pytest.raises(submissions.SubmissionError, match="round must be 1"):
            submissions.submit_paper(proj, round_num=0)
        with pytest.raises(submissions.SubmissionError, match="must start with 'submit-'"):
            submissions.submit_paper(proj, tag_name="v1.0")

        # Small dirty list (<5 files) without "+more"
        (proj.path / "note.tex").write_text("uncommitted", encoding="utf-8")
        with pytest.raises(submissions.SubmissionError, match="note.tex"):
            submissions.submit_paper(proj)
        (proj.path / "note.tex").unlink()

        # Custom tag with publish_release failure degrades gracefully
        monkeypatch.setattr(
            versions,
            "release",
            lambda p, name, *, title=None: (_ for _ in ()).throw(GitHubError("offline")),
        )
        res = submissions.submit_paper(
            proj,
            tag_name="submit-custom-r1",
            publish_release=True,
        )
        assert res["record"]["tag"] == "submit-custom-r1"
        assert res["release_error"] == "offline"

        # Duplicate tag raises SubmissionError
        with pytest.raises(submissions.SubmissionError, match="already a version"):
            submissions.submit_paper(proj, tag_name="submit-custom-r1")

        # Unknown submission_id
        with pytest.raises(submissions.SubmissionError, match="not found"):
            submissions.log_decision(proj.path, decision="accepted", submission_id="sub-999")

        # minor_revision with enter_revise_mode=False
        _, st = submissions.log_decision(
            proj.path, decision="minor_revision", enter_revise_mode=False
        )
        assert st.status == "submitted"
        assert st.revise.enabled is False

        # pending resets to submitted
        _, st = submissions.log_decision(proj.path, decision="pending")
        assert st.status == "submitted"

        # rejected default vs rejected with enter_revise_mode=True
        _, st = submissions.log_decision(proj.path, decision="rejected")
        assert st.status == "rejected"
        assert st.revise.enabled is False
        _, st = submissions.log_decision(proj.path, decision="rejected", enter_revise_mode=True)
        assert st.status == "revising"
        assert st.revise.enabled is True
        # Disabling when active decision is rejected restores rejected
        st = submissions.configure_revise_mode(proj.path, enabled=False)
        assert st.status == "rejected"
        # Disabling again when already not revising leaves status as-is
        st = submissions.configure_revise_mode(proj.path, enabled=False)
        assert st.status == "rejected"

        # Force revise_diff_options works even while disabled
        forced = submissions.revise_diff_options(proj.path, force=True)
        assert forced is not None

        # Hand-edited state: missing commit SHA refused on enable
        corrupted = submissions.load_state(proj.path)
        corrupted.history[0].commit_sha = "0" * 40
        submissions.save_state(proj.path, corrupted)
        with pytest.raises(submissions.SubmissionError, match="missing in Git"):
            submissions.configure_revise_mode(proj.path, enabled=True)

        # Hand-edited state: active_submission_id missing while revising -> disable restores draft
        corrupted.status = "revising"
        corrupted.revise.enabled = True
        corrupted.revise.baseline_id = "sub-ghost"
        corrupted.active_submission_id = None
        submissions.save_state(proj.path, corrupted)
        assert submissions.revise_diff_options(proj.path) is None
        assert submissions.configure_revise_mode(proj.path, enabled=False).status == "draft"

    def test_versions_release_custom_title(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        proj = _make_tex_repo(tmp_path / "paper")
        bare = tmp_path / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
        gm = GitManager(proj.path)
        gm._run(["remote", "add", "origin", str(bare)])
        versions.create(proj, "submit-r1-ieee-v1.0", "First submission")

        captured: list[list[str]] = []

        def fake_gh(args: list[str]) -> str:
            captured.append(args)
            return "https://github.com/u/r/releases/tag/submit-r1-ieee-v1.0\n"

        monkeypatch.setattr(versions, "repo_slug", lambda repo: "u/r")
        monkeypatch.setattr(versions, "run_gh", fake_gh)

        url = versions.release(proj, "submit-r1-ieee-v1.0", title="[Submit R1] IEEE")
        assert url.endswith("submit-r1-ieee-v1.0")
        assert "--title" in captured[0]
        assert captured[0][captured[0].index("--title") + 1] == "[Submit R1] IEEE"


def _install_fake_tex_toolchain(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Mock latexdiff and TeX engines so unit tests pass on CI runners without TeX Live."""
    real_run = subprocess.run

    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        if cmd and cmd[0] == "latexdiff":
            new_tex = Path(cmd[-1]).read_text(encoding="utf-8")
            diff_tex = new_tex.replace("\\end{document}", "\\DIFadd{revised}\n\\end{document}")
            return subprocess.CompletedProcess(cmd, 0, stdout=diff_tex, stderr="")
        if cmd and cmd[0] in {"pdflatex", "xelatex", "lualatex", "latexmk"}:
            cwd = Path(kwargs.get("cwd", "."))
            target_tex = cmd[-1]
            build_out = cwd / "build"
            build_out.mkdir(parents=True, exist_ok=True)
            stem = Path(target_tex).stem
            (build_out / f"{stem}.pdf").write_bytes(b"%PDF-1.4\n%fake-leafgit-test\n")
            (build_out / f"{stem}.log").write_text(
                f"Output written on {stem}.pdf (1 page).\n", encoding="utf-8"
            )
            return subprocess.CompletedProcess(
                cmd, 0, stdout=f"Output written on {stem}.pdf (1 page).\n", stderr=""
            )
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake_run)
    return fake_run


class TestCompilerReviseMode:
    def test_inject_revise_preamble(self) -> None:
        sample = "\\documentclass{article}\n\\begin{document}\nHi\n\\end{document}\n"
        hidden = inject_revise_preamble(sample, "#dc2626", False)
        assert "\\definecolor{leafgitrevise}{HTML}{DC2626}" in hidden
        assert "\\renewcommand{\\DIFdel}[1]{}" in hidden
        assert "\\sout" not in hidden

        shown = inject_revise_preamble(sample, "invalid", True)
        assert "\\definecolor{leafgitrevise}{HTML}{1D4ED8}" in shown
        assert "\\RequirePackage[normalem]{ulem}" in shown
        assert "\\sout{#1}" in shown

        no_marker = inject_revise_preamble("plain fragment", "#059669", False)
        assert no_marker.startswith("% LEAFGIT REVISE MODE OVERRIDE")

    def test_real_latexdiff_compile_and_dual_pdfs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install_fake_tex_toolchain(monkeypatch)
        proj = _make_tex_repo(tmp_path / "paper", "Original introduction sentence.")
        r1 = submissions.submit_paper(proj, venue="IEEE")
        baseline_sha = r1["record"]["commit_sha"]

        edited_src = (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "Original introduction sentence. Added revised paragraph for reviewers.\n"
            "\\end{document}\n"
        )
        (proj.path / "main.tex").write_text(edited_src, encoding="utf-8")

        compiler = LatexCompiler()
        # 1. Clean compile writes build/main.pdf
        clean_res = compiler.compile(proj.path, "main.tex", engine="pdflatex")
        assert clean_res.success is True
        assert clean_res.mode == "clean"
        assert pdf_path_for(proj.path, "main.tex").is_file()

        # 2. Revise compile (deletions hidden) writes build/main_revise.pdf, keeps main.tex clean
        rev_res = compiler.compile(
            proj.path,
            "main.tex",
            engine="pdflatex",
            revise_diff=ReviseDiffOptions(
                baseline_sha=baseline_sha, color_hex="#dc2626", show_deletions=False
            ),
        )
        assert rev_res.success is True
        assert rev_res.mode == "revise"
        rev_pdf = revise_pdf_path_for(proj.path, "main.tex")
        assert rev_pdf.is_file()
        assert rev_pdf.read_bytes().startswith(b"%PDF-")
        rev_tex = (proj.path / "build" / "main_revise.tex").read_text(encoding="utf-8")
        assert "\\definecolor{leafgitrevise}{HTML}{DC2626}" in rev_tex
        assert "\\renewcommand{\\DIFdel}[1]{}" in rev_tex
        assert (proj.path / "main.tex").read_text(encoding="utf-8") == edited_src

        # 3. Revise compile with show_deletions=True also compiles cleanly
        rev_del = compiler.compile(
            proj.path,
            "main.tex",
            engine="pdflatex",
            revise_diff=ReviseDiffOptions(
                baseline_sha=baseline_sha, color_hex="#059669", show_deletions=True
            ),
        )
        assert rev_del.success is True
        assert rev_del.mode == "revise"
        rev_tex_del = (proj.path / "build" / "main_revise.tex").read_text(encoding="utf-8")
        assert "\\definecolor{leafgitrevise}{HTML}{059669}" in rev_tex_del
        assert "\\sout{#1}" in rev_tex_del

    def test_revise_fallback_paths(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        base_run = _install_fake_tex_toolchain(monkeypatch)
        proj = _make_tex_repo(tmp_path / "paper", "Hello baseline.")
        r1 = submissions.submit_paper(proj, venue="Venue")
        sha = r1["record"]["commit_sha"]
        compiler = LatexCompiler()
        opts = ReviseDiffOptions(baseline_sha=sha)

        # 1. Bad baseline SHA -> git archive non-zero -> falls back to clean compile
        res = compiler.compile(
            proj.path, "main.tex", revise_diff=ReviseDiffOptions(baseline_sha="deadbeef")
        )
        assert res.success is True
        assert res.mode == "clean"
        assert any("Revise diff unavailable" in w.message for w in res.warnings)

        # 2. git archive raises OSError
        def fail_archive_os(cmd: list[str], *a: Any, **kw: Any) -> Any:
            if cmd[0] == "git" and "archive" in cmd:
                raise OSError("git boom")
            return base_run(cmd, *a, **kw)

        monkeypatch.setattr(subprocess, "run", fail_archive_os)
        res = compiler.compile(proj.path, "main.tex", revise_diff=opts)
        assert res.mode == "clean"
        assert any("git archive failed" in w.message for w in res.warnings)

        # 3. Corrupted tar stdout from git archive
        def bad_tar(cmd: list[str], *a: Any, **kw: Any) -> Any:
            if cmd[0] == "git" and "archive" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout=b"not-a-tar", stderr=b"")
            return base_run(cmd, *a, **kw)

        monkeypatch.setattr(subprocess, "run", bad_tar)
        res = compiler.compile(proj.path, "main.tex", revise_diff=opts)
        assert res.mode == "clean"
        assert any("cannot unpack baseline archive" in w.message for w in res.warnings)

        # 4. Main tex did not exist in baseline commit
        (proj.path / "other.tex").write_text(
            "\\documentclass{article}\\begin{document}New\\end{document}\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(subprocess, "run", base_run)
        res = compiler.compile(proj.path, "other.tex", revise_diff=opts)
        assert res.mode == "clean"
        assert any("not found in baseline" in w.message for w in res.warnings)

        # 5. latexdiff missing (FileNotFoundError)
        def no_latexdiff(cmd: list[str], *a: Any, **kw: Any) -> Any:
            if cmd[0] == "latexdiff":
                raise FileNotFoundError("latexdiff")
            return base_run(cmd, *a, **kw)

        monkeypatch.setattr(subprocess, "run", no_latexdiff)
        res = compiler.compile(proj.path, "main.tex", revise_diff=opts)
        assert res.mode == "clean"
        assert any("latexdiff is not installed" in w.message for w in res.warnings)

        # 6. latexdiff timeout
        def timeout_latexdiff(cmd: list[str], *a: Any, **kw: Any) -> Any:
            if cmd[0] == "latexdiff":
                raise subprocess.TimeoutExpired(cmd, 1)
            return base_run(cmd, *a, **kw)

        monkeypatch.setattr(subprocess, "run", timeout_latexdiff)
        res = compiler.compile(proj.path, "main.tex", revise_diff=opts)
        assert res.mode == "clean"
        assert any("timed out" in w.message for w in res.warnings)

        # 7. latexdiff non-zero exit
        def bad_latexdiff(cmd: list[str], *a: Any, **kw: Any) -> Any:
            if cmd[0] == "latexdiff":
                return subprocess.CompletedProcess(cmd, 2, stdout="", stderr="parse failure")
            return base_run(cmd, *a, **kw)

        monkeypatch.setattr(subprocess, "run", bad_latexdiff)
        res = compiler.compile(proj.path, "main.tex", revise_diff=opts)
        assert res.mode == "clean"
        assert any("parse failure" in w.message for w in res.warnings)

        # 8. latexdiff succeeds, but revise compile itself fails -> fallback to clean compile
        monkeypatch.setattr(subprocess, "run", base_run)
        calls: list[str] = []
        orig_run_compile = LatexCompiler._run_compile

        def fail_revise_only(
            self: LatexCompiler,
            root: Path,
            target_tex: str,
            engine: str,
            timeout: int,
            highlight: bool,
            mode: Any,
            start: float,
        ) -> CompileResult:
            calls.append(mode)
            if mode == "revise":
                return CompileResult(
                    success=False,
                    engine=engine,
                    mode="revise",
                    duration_ms=1,
                    errors=[CompileErrorItem(message="macro clash")],
                )
            return orig_run_compile(self, root, target_tex, engine, timeout, highlight, mode, start)

        monkeypatch.setattr(LatexCompiler, "_run_compile", fail_revise_only)
        res = compiler.compile(proj.path, "main.tex", revise_diff=opts)
        assert calls == ["revise", "clean"]
        assert res.success is True
        assert res.mode == "clean"
        assert any("fell back to clean compile" in w.message for w in res.warnings)


class TestSubmissionWebApiAndCli:
    def test_web_api_and_dual_pdf_endpoints(
        self, tmp_path: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install_fake_tex_toolchain(monkeypatch)
        proj = _make_tex_repo(tmp_path / "paper", "Initial draft.")
        _register(config_dir, proj)

        app = create_app(config_dir=config_dir)
        client = TestClient(app)

        # Draft state
        r = client.get("/api/submissions")
        assert r.status_code == 200
        assert r.json()["status"] == "draft"
        assert len(r.json()["preset_colors"]) == 6

        # Compile revise before locking -> 400
        assert client.post("/api/compile", json={"mode": "revise"}).status_code == 400
        # Get revise PDF before compiling -> 404
        assert client.get("/api/pdf?mode=revise").status_code == 404
        assert client.get("/api/pdf?mode=clean").status_code == 404

        # Dirty working tree -> submit refused with 400
        (proj.path / "main.tex").write_text(
            "\\documentclass{article}\\begin{document}Edited before lock.\\end{document}\n",
            encoding="utf-8",
        )
        assert client.post("/api/submissions/submit", json={"venue": "IEEE"}).status_code == 400

        # Commit & Lock -> 201
        r = client.post(
            "/api/submissions/submit",
            json={"venue": "IEEE TITS", "note": "R1", "auto_commit": True},
        )
        assert r.status_code == 201
        assert r.json()["record"]["tag"] == "submit-r1-ieee-tits-v1.0"

        # Log major revision -> enables Revise Mode
        r = client.post(
            "/api/submissions/decision",
            json={"decision": "major_revision", "note": "Add ablation"},
        )
        assert r.status_code == 200
        assert r.json()["state"]["status"] == "revising"
        assert r.json()["state"]["revise"]["enabled"] is True

        # Update revise color and deletions
        r = client.patch(
            "/api/submissions/revise-mode",
            json={"color_hex": "#dc2626", "show_deletions": True},
        )
        assert r.status_code == 200
        assert r.json()["state"]["revise"]["color_hex"] == "#dc2626"

        # Invalid color -> 400
        assert (
            client.patch("/api/submissions/revise-mode", json={"color_hex": "nope"}).status_code
            == 400
        )

        # Edit paper after lock, then compile BOTH revise and clean PDFs
        (proj.path / "main.tex").write_text(
            "\\documentclass{article}\\begin{document}"
            "Edited before lock. Added ablation!\\end{document}\n",
            encoding="utf-8",
        )
        c_rev = client.post("/api/compile", json={"mode": "auto"})
        assert c_rev.status_code == 200
        assert c_rev.json()["success"] is True
        assert c_rev.json()["mode"] == "revise"

        c_cln = client.post("/api/compile", json={"mode": "clean"})
        assert c_cln.status_code == 200
        assert c_cln.json()["success"] is True
        assert c_cln.json()["mode"] == "clean"

        # Fetch all 3 modes via /api/pdf
        p_auto = client.get("/api/pdf")
        assert p_auto.status_code == 200
        assert "paper_revised_r1.pdf" in p_auto.headers["content-disposition"]

        p_rev = client.get("/api/pdf?mode=revise")
        assert p_rev.status_code == 200
        assert "paper_revised_r1.pdf" in p_rev.headers["content-disposition"]

        p_cln = client.get("/api/pdf?mode=clean")
        assert p_cln.status_code == 200
        assert "paper_clean_r1.pdf" in p_cln.headers["content-disposition"]

        # Disable revise mode -> /api/pdf (auto) serves clean PDF
        r = client.patch("/api/submissions/revise-mode", json={"enabled": False})
        assert r.status_code == 200
        p_off = client.get("/api/pdf")
        assert p_off.status_code == 200
        assert "main.pdf" in p_off.headers["content-disposition"]

        # Also exercise submission_router default workspace_root=None branch directly
        from fastapi import FastAPI

        mini = FastAPI()
        mini.include_router(submission_router(lambda: proj, EventBus()))
        assert TestClient(mini).get("/api/submissions").status_code == 200

    def test_cli_submit_commands(
        self, tmp_path: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        proj = _make_tex_repo(tmp_path / "paper")
        _register(config_dir, proj)

        # Draft status
        res = runner.invoke(cli_app, ["submit", "status"])
        assert res.exit_code == 0
        assert "Status: draft" in res.stdout
        assert "No locked submissions yet." in res.stdout

        # Lock R1
        res = runner.invoke(cli_app, ["submit", "lock", "IEEE TITS", "--note", "first"])
        assert res.exit_code == 0
        assert "submit-r1-ieee-tits-v1.0" in res.stdout

        # Status with history (Revise Mode OFF)
        res = runner.invoke(cli_app, ["submit", "status"])
        assert res.exit_code == 0
        assert "submit-r1-ieee-tits-v1.0" in res.stdout
        assert "Revise Mode: OFF" in res.stdout

        # Decision major -> turns Revise Mode ON
        res = runner.invoke(cli_app, ["submit", "decision", "major", "--note", "fix proofs"])
        assert res.exit_code == 0
        assert "revising" in res.stdout

        # Status with Revise Mode ON
        res = runner.invoke(cli_app, ["submit", "status"])
        assert res.exit_code == 0
        assert "Revise Mode: ON" in res.stdout

        # Revise command
        res = runner.invoke(
            cli_app,
            [
                "submit",
                "revise",
                "--on",
                "--baseline",
                "sub-001",
                "--color",
                "#dc2626",
                "--deletions",
            ],
        )
        assert res.exit_code == 0
        assert "#dc2626" in res.stdout
        assert "deletions=on" in res.stdout

        res = runner.invoke(cli_app, ["submit", "revise", "--off", "--no-deletions"])
        assert res.exit_code == 0
        assert "Revise Mode: OFF" in res.stdout

        # Lock R2 with mocked push error & release error / release url branches
        monkeypatch.setattr(
            submissions,
            "submit_paper",
            lambda *a, **kw: {
                "record": {"id": "sub-002", "tag": "submit-r2-v2.0", "commit_sha": "abcdef123456"},
                "push_error": "no network",
                "release_url": "https://example.com/rel",
                "release_error": "",
            },
        )
        res = runner.invoke(cli_app, ["submit", "lock", "--release"])
        assert res.exit_code == 0
        assert "push failed: no network" in res.stdout
        assert "GitHub Release: https://example.com/rel" in res.stdout

        monkeypatch.setattr(
            submissions,
            "submit_paper",
            lambda *a, **kw: {
                "record": {"id": "sub-003", "tag": "submit-r3-v3.0", "commit_sha": "abcdef123456"},
                "push_error": "",
                "release_url": "",
                "release_error": "offline",
            },
        )
        res = runner.invoke(cli_app, ["submit", "lock", "--release"])
        assert res.exit_code == 0
        assert "Release skipped: offline" in res.stdout

        # Error exit path
        res = runner.invoke(cli_app, ["submit", "decision", "invalid_kind"])
        assert res.exit_code == 1
        assert "Error:" in res.stdout
