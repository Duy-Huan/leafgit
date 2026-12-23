"""TDD tests for leafgit.cli."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

from leafgit import cli
from leafgit.compiler import CompileErrorItem, CompileResult
from leafgit.overleaf_wrapper import OverleafAuthError

runner = CliRunner()


def test_project_add_list_use_remove_cli(config_dir: Path, sample_git_repo: Path) -> None:
    res = runner.invoke(
        cli.app,
        [
            "project",
            "add",
            "paper1",
            str(sample_git_repo),
            "--overleaf-id",
            "ol_123",
            "--main-tex",
            "main.tex",
            "--engine",
            "pdflatex",
        ],
    )
    assert res.exit_code == 0, res.output
    assert "paper1" in res.output

    # Duplicate fails cleanly
    res_dup = runner.invoke(
        cli.app,
        ["project", "add", "paper1", str(sample_git_repo), "--overleaf-id", "ol_123"],
    )
    assert res_dup.exit_code == 1

    res_list = runner.invoke(cli.app, ["project", "list"])
    assert res_list.exit_code == 0
    assert "paper1" in res_list.output
    assert "ol_123" in res_list.output

    res_use = runner.invoke(cli.app, ["project", "use", "paper1"])
    assert res_use.exit_code == 0

    res_use_bad = runner.invoke(cli.app, ["project", "use", "missing"])
    assert res_use_bad.exit_code == 1

    res_rm = runner.invoke(cli.app, ["project", "remove", "paper1"])
    assert res_rm.exit_code == 0

    res_rm_bad = runner.invoke(cli.app, ["project", "remove", "paper1"])
    assert res_rm_bad.exit_code == 1

    res_list_empty = runner.invoke(cli.app, ["project", "list"])
    assert res_list_empty.exit_code == 0
    assert "No projects" in res_list_empty.output


def test_login_and_status_cli(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_ol = MagicMock()
    fake_ol.login_cookie.return_value = {"ok": True}
    fake_ol.check_session.return_value = True
    monkeypatch.setattr(cli, "OverleafClient", lambda: fake_ol)

    res_login = runner.invoke(cli.app, ["login", "--cookie", "overleaf_session2=xyz"])
    assert res_login.exit_code == 0

    # Status with no project
    res_st_empty = runner.invoke(cli.app, ["status"])
    assert res_st_empty.exit_code == 0

    # Add project and check status
    runner.invoke(
        cli.app,
        ["project", "add", "paper1", str(sample_git_repo), "--overleaf-id", "ol_123"],
    )
    res_st = runner.invoke(cli.app, ["status"])
    assert res_st.exit_code == 0
    assert "paper1" in res_st.output

    # The active project's folder deleted outside LeafGit: a clear message, not Git's error
    gone = sample_git_repo.parent / "gone-paper"
    subprocess.run(["git", "init", "-q", str(gone)], check=True)
    assert runner.invoke(cli.app, ["project", "add", "gone", str(gone)]).exit_code == 0
    assert runner.invoke(cli.app, ["project", "use", "gone"]).exit_code == 0
    shutil.rmtree(gone)
    res_gone = runner.invoke(cli.app, ["status"], terminal_width=200)
    assert res_gone.exit_code == 1
    assert "Its folder is missing" in res_gone.output
    assert "lgit project remove gone" in res_gone.output
    assert "cannot change to" not in res_gone.output
    runner.invoke(cli.app, ["project", "use", "paper1"])

    # Login failure
    fake_ol.login_cookie.side_effect = OverleafAuthError("expired")
    res_login_fail = runner.invoke(cli.app, ["login", "--cookie", "bad"])
    assert res_login_fail.exit_code == 1


def test_pull_push_compile_sync_cli(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner.invoke(
        cli.app,
        ["project", "add", "paper1", str(sample_git_repo), "--overleaf-id", "ol_123"],
    )

    fake_ol = MagicMock()
    fake_ol.pull.return_value = ["main.tex"]
    fake_ol.push.return_value = ["main.tex"]
    monkeypatch.setattr(cli, "OverleafClient", lambda: fake_ol)

    fake_compiler = MagicMock()
    fake_compiler.compile.return_value = CompileResult(
        success=True,
        pdf_path=str(sample_git_repo / "main.pdf"),
        engine="pdflatex",
        duration_ms=50,
        errors=[],
        warnings=[],
        raw_log_excerpt="ok",
    )
    monkeypatch.setattr(cli, "LatexCompiler", lambda: fake_compiler)

    # Pull with backup
    (sample_git_repo / "main.tex").write_text("local edit\n", encoding="utf-8")
    res_pull = runner.invoke(cli.app, ["pull"])
    assert res_pull.exit_code == 0, res_pull.output
    assert "Pulled 1 file(s)" in res_pull.output

    # Pull without backup
    res_pull_nb = runner.invoke(cli.app, ["pull", "--no-backup"])
    assert res_pull_nb.exit_code == 0

    # Push (--no-github so no remote needed)
    (sample_git_repo / "main.tex").write_text("push edit\n", encoding="utf-8")
    res_push = runner.invoke(cli.app, ["push", "--message", "Sync edit", "--no-github"])
    assert res_push.exit_code == 0, res_push.output
    assert "Pushed 1 file(s)" in res_push.output

    # Push with GitHub push mocked
    fake_gm = MagicMock()
    fake_gm.commit.return_value = "abc1234"
    fake_gm.push.return_value = "pushed"
    fake_gm.auto_backup.return_value = None
    monkeypatch.setattr(cli, "GitManager", lambda _p: fake_gm)
    res_push_gh = runner.invoke(cli.app, ["push", "--message", "With GH"])
    assert res_push_gh.exit_code == 0
    fake_gm.push.assert_called_once()

    # Compile success
    res_comp = runner.invoke(cli.app, ["compile"])
    assert res_comp.exit_code == 0
    assert "Compiled successfully" in res_comp.output

    # Compile failure
    fake_compiler.compile.return_value = CompileResult(
        success=False,
        pdf_path=None,
        engine="pdflatex",
        duration_ms=20,
        errors=[CompileErrorItem(file="main.tex", line=3, message="Undefined", severity="error")],
        warnings=[],
        raw_log_excerpt="err",
    )
    res_comp_fail = runner.invoke(cli.app, ["compile"])
    assert res_comp_fail.exit_code == 1
    assert "Undefined" in res_comp_fail.output

    # Sync pull, push, both, invalid
    assert runner.invoke(cli.app, ["sync", "--direction", "pull"]).exit_code == 0
    assert runner.invoke(cli.app, ["sync", "--direction", "push"]).exit_code == 0
    assert runner.invoke(cli.app, ["sync", "--direction", "both"]).exit_code == 0
    assert runner.invoke(cli.app, ["sync", "--direction", "invalid"]).exit_code == 1


def test_cli_ui_mcp_and_main(monkeypatch: pytest.MonkeyPatch) -> None:
    uvicorn_run = MagicMock()
    monkeypatch.setattr(cli.uvicorn, "run", uvicorn_run)
    res_ui = runner.invoke(cli.app, ["ui", "--host", "127.0.0.1", "--port", "9999"])
    assert res_ui.exit_code == 0
    uvicorn_run.assert_called_once()

    mcp_run = MagicMock()
    monkeypatch.setattr(cli, "run_mcp_server", mcp_run)
    res_mcp = runner.invoke(cli.app, ["mcp"])
    assert res_mcp.exit_code == 0
    mcp_run.assert_called_once()

    app_mock = MagicMock()
    monkeypatch.setattr(cli, "app", app_mock)
    cli.main()
    app_mock.assert_called_once()


def test_monitor_cli(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit.event_bus import EventBus, SyncEvent
    from leafgit.overleaf_wrapper import WorktreeParity

    runner.invoke(
        cli.app,
        ["project", "add", "paper1", str(sample_git_repo), "--overleaf-id", "ol_123"],
    )
    EventBus(config_dir=config_dir).publish_sync(
        SyncEvent(event_type="overleaf_pull", project="paper1", message="Synced 2 files")
    )

    fake_ol = MagicMock()
    fake_ol.check_parity.return_value = WorktreeParity(
        in_sync=True, matched=["main.tex", "refs.bib"], only_local=[], only_remote=[]
    )
    monkeypatch.setattr(cli, "OverleafClient", lambda: fake_ol)

    res = runner.invoke(cli.app, ["monitor"])
    assert res.exit_code == 0, res.output
    assert "paper1" in res.output
    assert "In Sync" in res.output
    assert "Initial paper commit" in res.output

    # Auth error gracefully shown as expired
    fake_ol.check_parity.side_effect = OverleafAuthError("expired")
    res_exp = runner.invoke(cli.app, ["monitor", "--events", "5"])
    assert res_exp.exit_code == 0
    assert "expired" in res_exp.output.lower()


def test_sync_3way_dry_run_and_daemon_cli(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    from leafgit import sync_engine

    runner.invoke(
        cli.app,
        ["project", "add", "paper1", str(sample_git_repo), "--overleaf-id", "ol_123"],
    )

    fake_engine = MagicMock()
    fake_engine.dry_run_plan.return_value = sync_engine.SyncPlan(
        to_push=["main.tex"], to_delete_remote=[], only_remote=[]
    )
    fake_engine.sync_bidirectional.return_value = sync_engine.SyncReport(
        status="synced", project="paper1", message="3-way synced OK"
    )
    monkeypatch.setattr(sync_engine, "SyncEngine", lambda *a, **kw: fake_engine)

    res_dry = runner.invoke(cli.app, ["sync", "--dry-run"])
    assert res_dry.exit_code == 0
    assert "Dry-Run Sync Plan" in res_dry.output

    res_3way = runner.invoke(cli.app, ["sync", "--direction", "3way", "--no-github"])
    assert res_3way.exit_code == 0
    assert "3-way synced OK" in res_3way.output

    fake_engine.sync_bidirectional.return_value = sync_engine.SyncReport(
        status="conflict", project="paper1", conflicts=["main.tex"], message="Conflict in main.tex"
    )
    res_conf = runner.invoke(cli.app, ["sync", "--direction", "3way", "--no-github"])
    assert res_conf.exit_code == 1
    assert "CONFLICT" in res_conf.output

    # Daemon --once and loop mode (exit on KeyboardInterrupt via mocked time.sleep)
    fake_daemon = MagicMock()
    fake_daemon.run_once.return_value = sync_engine.SyncReport(
        status="synced", project="paper1", message="Daemon synced"
    )
    monkeypatch.setattr(sync_engine, "AutoSyncDaemon", lambda *a, **kw: fake_daemon)

    res_once = runner.invoke(cli.app, ["daemon", "--once", "--no-github"])
    assert res_once.exit_code == 0
    assert "Daemon synced" in res_once.output

    monkeypatch.setattr(time, "sleep", MagicMock(side_effect=KeyboardInterrupt))
    res_loop = runner.invoke(cli.app, ["daemon", "--interval", "10", "--no-github"])
    assert res_loop.exit_code != 0


def test_bib_cli_commands(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit import bib_manager

    runner.invoke(
        cli.app,
        ["project", "add", "paper1", str(sample_git_repo), "--overleaf-id", "ol_123"],
    )

    # list existing & empty
    res_list = runner.invoke(cli.app, ["bib", "list"])
    assert res_list.exit_code == 0
    assert "smith2025" in res_list.output

    missing = runner.invoke(cli.app, ["bib", "list", "--bib", "empty.bib"])
    assert missing.exit_code == 1 and "no such file" in missing.output
    (sample_git_repo / "empty.bib").write_text("", encoding="utf-8")
    res_empty = runner.invoke(cli.app, ["bib", "list", "--bib", "empty.bib"])
    assert res_empty.exit_code == 0
    assert "No references" in res_empty.output

    # search + --add
    fake_client = MagicMock()
    fake_client.search_and_fetch_bibtex.return_value = bib_manager.ScholarResult(
        title="Attention Is All You Need",
        bibtex=(
            "@inproceedings{vaswani2017,\n  title={Attention Is All You Need},\n  year={2017}\n}"
        ),
        scholar_url="https://scholar.google.com/scholar?q=Attention",
        paper_url="https://arxiv.org/abs/1706.03762",
    )
    monkeypatch.setattr(bib_manager, "ScholarBibClient", lambda **kw: fake_client)

    res_search = runner.invoke(cli.app, ["bib", "search", "Attention", "--add"])
    assert res_search.exit_code == 0
    assert "vaswani2017" in res_search.output

    # search not found & rate limit error
    fake_client.search_and_fetch_bibtex.return_value = None
    assert runner.invoke(cli.app, ["bib", "search", "missing"]).exit_code == 1

    fake_client.search_and_fetch_bibtex.side_effect = bib_manager.ScholarRateLimitError("429")
    assert runner.invoke(cli.app, ["bib", "search", "blocked"]).exit_code == 1
    assert runner.invoke(cli.app, ["bib", "normalize"]).exit_code == 1

    # normalize local (--no-scholar)
    res_norm = runner.invoke(cli.app, ["bib", "normalize", "--no-scholar"])
    assert res_norm.exit_code == 0
    assert "Normalized" in res_norm.output


def test_materials_orchestra_and_bib_reader_cli(
    config_dir: Path, sample_git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit import bib_manager

    runner.invoke(
        cli.app,
        ["project", "add", "paper1", str(sample_git_repo), "--overleaf-id", "ol_123"],
    )

    # Materials import, list, remove, errors
    csv_file = tmp_path / "results.csv"
    csv_file.write_text("acc\n0.99\n", encoding="utf-8")
    assert (
        runner.invoke(cli.app, ["materials", "import", str(csv_file), "-k", "experiment"]).exit_code
        == 0
    )
    assert (
        runner.invoke(cli.app, ["materials", "import", str(csv_file), "-k", "bad"]).exit_code == 1
    )
    res_mlist = runner.invoke(cli.app, ["materials", "list"])
    assert res_mlist.exit_code == 0 and "results.csv" in res_mlist.output
    assert (
        runner.invoke(cli.app, ["materials", "remove", "experiment", "results.csv"]).exit_code == 0
    )
    assert (
        runner.invoke(cli.app, ["materials", "remove", "experiment", "results.csv"]).exit_code == 1
    )

    # Orchestra status, prompt, reset
    assert runner.invoke(cli.app, ["orchestra", "status"]).exit_code == 0
    assert runner.invoke(cli.app, ["orchestra", "prompt", "outline"]).exit_code == 0
    assert runner.invoke(cli.app, ["orchestra", "prompt", "bad"]).exit_code == 1
    assert runner.invoke(cli.app, ["orchestra", "reset"]).exit_code == 0

    # Bib enrich, read, verify
    fake_reader = MagicMock()
    fake_reader.enrich_bib.return_value = {
        "total": 2,
        "enriched": ["smith2025"],
        "failed": {"other": "Semantic Scholar rate limit (HTTP 429)."},
    }
    fake_reader.read_paper.return_value = {
        "cite_key": "smith2025",
        "title": "Local First LaTeX",
        "year": "2025",
        "citation_count": 42,
        "pdf_cached": True,
        "tldr": "Short summary",
        "abstract": "Full abstract text",
    }
    monkeypatch.setattr(bib_manager, "PaperReader", lambda _p: fake_reader)
    assert runner.invoke(cli.app, ["bib", "enrich"]).exit_code == 0
    res_read = runner.invoke(cli.app, ["bib", "read", "smith2025"])
    assert res_read.exit_code == 0 and "Short summary" in res_read.output

    # Verify valid & missing citations
    assert runner.invoke(cli.app, ["bib", "verify"]).exit_code == 0
    (sample_git_repo / "main.tex").write_text("\\cite{missing2099}\n", encoding="utf-8")
    assert runner.invoke(cli.app, ["bib", "verify"]).exit_code == 1


def test_ps_cli_table_and_json(config_dir: Path, sample_git_repo: Path, tmp_path: Path) -> None:
    import json
    import shutil
    import subprocess

    from leafgit.registry import ProjectRegistry

    # Empty registry
    empty_table = runner.invoke(cli.app, ["ps"])
    assert empty_table.exit_code == 0, empty_table.output
    assert "No projects registered" in empty_table.output

    empty_json = runner.invoke(cli.app, ["ps", "--json"])
    assert empty_json.exit_code == 0, empty_json.output
    assert json.loads(empty_json.stdout) == []

    # 1. Active Git repo with modified, staged, and untracked changes + linked Overleaf ID
    (sample_git_repo / "main.tex").write_text("modified\n", encoding="utf-8")
    (sample_git_repo / "untracked.tex").write_text("new\n", encoding="utf-8")
    (sample_git_repo / "staged.tex").write_text("staged\n", encoding="utf-8")
    subprocess.run(["git", "add", "staged.tex"], cwd=sample_git_repo, check=True)

    # 2. Existing directory without .git -> state "no git", unlinked Overleaf ("local_only")
    no_git_dir = tmp_path / "plain_folder"
    no_git_dir.mkdir()

    # 3. Deleted directory -> state "missing", unlinked Overleaf ("none")
    vanished_dir = tmp_path / "vanished_folder"
    vanished_dir.mkdir()

    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(
        name="active_paper",
        local_path=sample_git_repo,
        overleaf_id="ol_linked_1",
        main_tex="main.tex",
    )
    reg.add_project(name="plain_proj", local_path=no_git_dir, overleaf_id="local_only")
    reg.add_project(name="gone_proj", local_path=vanished_dir, overleaf_id="none")
    shutil.rmtree(vanished_dir)

    res_json = runner.invoke(cli.app, ["ps", "--json"])
    assert res_json.exit_code == 0, res_json.output
    rows = json.loads(res_json.stdout)
    by_name = {r["name"]: r for r in rows}
    assert set(by_name) == {"active_paper", "plain_proj", "gone_proj"}

    assert by_name["active_paper"] == {
        "name": "active_paper",
        "active": True,
        "path": str(sample_git_repo.resolve()),
        "main_tex": "main.tex",
        "overleaf_id": "ol_linked_1",
        "overleaf_name": None,
        "overleaf_locked": False,
        "notebook_id": None,
        "notebook_title": None,
        "notebook_locked": False,
        "state": "ok",
        "branch": "main",
        "changes": 3,
    }
    assert by_name["plain_proj"] == {
        "name": "plain_proj",
        "active": False,
        "path": str(no_git_dir.resolve()),
        "main_tex": "main.tex",
        "overleaf_id": None,
        "overleaf_name": None,
        "overleaf_locked": False,
        "notebook_id": None,
        "notebook_title": None,
        "notebook_locked": False,
        "state": "no git",
        "branch": None,
        "changes": None,
    }
    assert by_name["gone_proj"] == {
        "name": "gone_proj",
        "active": False,
        "path": str(vanished_dir.resolve()),
        "main_tex": "main.tex",
        "overleaf_id": None,
        "overleaf_name": None,
        "overleaf_locked": False,
        "notebook_id": None,
        "notebook_title": None,
        "notebook_locked": False,
        "state": "missing",
        "branch": None,
        "changes": None,
    }

    res_table = runner.invoke(cli.app, ["ps"])
    assert res_table.exit_code == 0, res_table.output
    assert "active_paper *" in res_table.output
    assert "plain_proj" in res_table.output and "plain_proj *" not in res_table.output
    assert "gone_proj" in res_table.output and "gone_proj *" not in res_table.output
    assert "no git" in res_table.output
    assert "missing" in res_table.output
    assert "linked" in res_table.output


def test_clean_cli_deletes_build_files(config_dir: Path, sample_git_repo: Path) -> None:
    runner.invoke(cli.app, ["project", "add", "paper1", str(sample_git_repo)])
    (sample_git_repo / "main.aux").write_text("stale", encoding="utf-8")

    res = runner.invoke(cli.app, ["clean"])

    assert res.exit_code == 0, res.output
    assert "removed main.aux" in res.output and "Deleted 1 build files" in res.output
    assert not (sample_git_repo / "main.aux").exists()
