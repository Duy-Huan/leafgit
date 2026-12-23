"""Sync \\cite{} with the paper: the rename history and the keys the .tex no longer finds."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from leafgit import cli
from leafgit.bib_manager import (
    BibManager,
    cite_sync_plan,
    cited_key_counts,
    load_renames,
    record_renames,
    sync_cites,
    verify_citations,
)
from leafgit.registry import ProjectRegistry

runner = CliRunner()

BIB = (
    "@article{vaswani2017attention, title={Attention Is All You Need}, year={2017}}\n"
    "@misc{bert, title={BERT}, year={2019}}\n"
)
TEX = (
    "A \\cite{draft1} and \\parencite[p.~2]{draft1}. B \\Citep{bert}. "
    "C \\textcites{vaswani2017}{bert}. D \\cite{ghost}.\n"
)


def _paper(root: Path) -> Path:
    (root / "refs.bib").write_text(BIB, encoding="utf-8")
    (root / "main.tex").write_text(TEX, encoding="utf-8")
    return root / "refs.bib"


def test_cited_keys_cover_every_citation_command(tmp_path: Path) -> None:
    bib = _paper(tmp_path)
    assert cited_key_counts(tmp_path) == {
        "draft1": 2,
        "bert": 2,
        "vaswani2017": 1,
        "ghost": 1,
    }
    # \parencite / \Citep / multicite are now seen by the citation check too
    assert verify_citations(tmp_path, bib)["missing_in_bib"] == ["draft1", "ghost", "vaswani2017"]


def test_the_check_reads_what_latex_reads(tmp_path: Path) -> None:
    bib = _paper(tmp_path)
    (tmp_path / "sections").mkdir()
    (tmp_path / "sections" / "a.tex").write_text(
        "% \\cite{old}\n\\setcitestyle{square}\\citestyle{acmauthoryear}\n"
        "50\\% of \\cite{bert,\n  lost}\n"
        "\\begin{verbatim}\n\\cite{sample}\n\\end{verbatim}\n"
        "\\citetext{see \\citealp{bert}} \\parencites{bert}[p.~2]{lost}\n",
        encoding="utf-8",
    )
    report = verify_citations(tmp_path, bib)
    assert report["missing_in_bib"] == ["draft1", "ghost", "lost", "vaswani2017"]
    assert report["missing_at"]["lost"] == [
        {"file": "sections/a.tex", "line": 3},
        {"file": "sections/a.tex", "line": 8},
    ]
    assert report["uncited_in_tex"] == ["vaswani2017attention"]
    assert cited_key_counts(tmp_path)["bert"] == 5
    # \nocite{*} is no key, and it uses every entry.
    (tmp_path / "main.tex").write_text("\\nocite{*} \\cite{bert}\n" * 2, encoding="utf-8")
    (tmp_path / "sections" / "a.tex").unlink()
    report = verify_citations(tmp_path, bib)
    assert report["all_valid"] and report["uncited_in_tex"] == []
    (tmp_path / "main.tex").write_text("\\cite{gone} " * 9, encoding="utf-8")
    assert len(verify_citations(tmp_path, bib)["missing_at"]["gone"]) == 5


def test_cli_verify_names_the_lines(tmp_path: Path, config_dir: Path) -> None:
    _paper(tmp_path)
    ProjectRegistry().add_project("paper", tmp_path, "")
    said = runner.invoke(cli.app, ["bib", "verify"])
    assert said.exit_code == 1 and "Missing: ghost  (main.tex:1)" in said.output
    said = runner.invoke(cli.app, ["bib", "verify", "--bib", "other.bib"])
    assert said.exit_code == 1 and "There is no other.bib." in said.output


def test_rename_history_follows_chains_and_survives_bad_files(tmp_path: Path) -> None:
    assert load_renames(tmp_path) == {}
    record_renames(tmp_path, {})
    record_renames(tmp_path, {"a": "b", "same": "same"}, "refs.bib")
    record_renames(tmp_path, {"b": "c", "x": "y", "y": "x"})
    renames = load_renames(tmp_path)
    assert renames["a"] == "c" and renames["b"] == "c"
    assert "same" not in renames
    assert "x" not in renames and "y" not in renames  # x->y->x is back where it was
    log = tmp_path / ".leafgit" / "bib_renames.json"
    assert json.loads(log.read_text("utf-8"))[0] == {
        "old": "a",
        "new": "b",
        "bib_file": "refs.bib",
        "at": json.loads(log.read_text("utf-8"))[0]["at"],
    }
    log.write_text("{not json", encoding="utf-8")
    assert load_renames(tmp_path) == {}
    record_renames(tmp_path, {"p": "q"})  # a broken file is started again
    assert load_renames(tmp_path) == {"p": "q"}
    log.write_text('{"a": 1}', encoding="utf-8")
    assert load_renames(tmp_path) == {}
    record_renames(tmp_path, {"m": "n"})
    assert load_renames(tmp_path) == {"m": "n"}


def test_plan_and_sync_only_ever_write_keys_that_are_in_the_bib(tmp_path: Path) -> None:
    bib = _paper(tmp_path)
    record_renames(tmp_path, {"draft1": "vaswani2017attention", "ghost": "gone2020"})
    plan = cite_sync_plan(tmp_path, bib)
    assert plan["renames"] == {"draft1": "vaswani2017attention"}
    assert plan["suggestions"] == {"vaswani2017": ["vaswani2017attention"]}
    assert plan["missing"] == ["ghost"]  # renamed to a key the .bib does not have
    assert plan["uses"] == {"draft1": 2, "vaswani2017": 1, "ghost": 1}
    assert plan["in_sync"] is False

    with pytest.raises(ValueError, match="Not in refs.bib: nope"):
        sync_cites(tmp_path, bib, {"ghost": "nope"})
    done = sync_cites(tmp_path, bib)  # the safe renames only, never the suggestions
    assert done == {
        "applied": {"draft1": "vaswani2017attention"},
        "tex_updates": {"main.tex": 2},
    }
    text = (tmp_path / "main.tex").read_text("utf-8")
    assert "\\cite{vaswani2017attention} and \\parencite[p.~2]{vaswani2017attention}" in text
    assert "\\textcites{vaswani2017}{bert}" in text  # suggestion left for the author
    assert sync_cites(tmp_path, bib, {"vaswani2017": "vaswani2017attention"})["tex_updates"] == {
        "main.tex": 1
    }
    assert sync_cites(tmp_path, bib, {}) == {"applied": {}, "tex_updates": {}}
    (tmp_path / "main.tex").write_text("\\cite{bert}\n", encoding="utf-8")
    assert cite_sync_plan(tmp_path, bib)["in_sync"] is True


def test_save_remembers_a_key_change_even_when_cites_are_left_alone(tmp_path: Path) -> None:
    bib = _paper(tmp_path)
    BibManager().add_or_rename_entry(
        bib,
        "@misc{devlin2019bert, title={BERT}, year={2019}}",
        replace_cite_key="bert",
        log_root=tmp_path,
    )
    assert load_renames(tmp_path) == {"bert": "devlin2019bert"}
    assert "\\Citep{bert}" in (tmp_path / "main.tex").read_text("utf-8")
    assert cite_sync_plan(tmp_path, bib)["renames"] == {"bert": "devlin2019bert"}
    # the unique key can come back to the old one: then nothing was renamed
    bib.write_text("@misc{smitha, title={Deep Things}}\n@misc{smith, title={Other}}\n", "utf-8")
    entry, renamed, _ = BibManager().add_or_rename_entry(
        bib, "@misc{smith, title={Deep things}}", replace_cite_key="smitha"
    )
    assert entry.cite_key == "smitha" and renamed == {}


def _project(config_dir: Path, repo: Path) -> None:
    from leafgit.registry import ProjectRegistry

    ProjectRegistry(config_dir).add_project("paper", repo, overleaf_id="ol")


def test_sync_cites_routes_and_kept_separate(config_dir: Path, sample_git_repo: Path) -> None:
    from fastapi.testclient import TestClient

    from leafgit.web.app import create_app

    _paper(sample_git_repo)
    _project(config_dir, sample_git_repo)
    client = TestClient(create_app(config_dir))
    record_renames(sample_git_repo, {"draft1": "vaswani2017attention"})
    plan = client.get("/api/bib/sync-cites").json()
    assert plan["renames"] == {"draft1": "vaswani2017attention"} and plan["bib_file"] == "refs.bib"
    assert client.get("/api/bib/sync-cites?bib_file=../x.bib").status_code == 400
    done = client.post("/api/bib/sync-cites", json={}).json()
    assert done["tex_updates"] == {"main.tex": 2}
    bad = client.post("/api/bib/sync-cites", json={"mapping": {"ghost": "nope"}})
    assert bad.status_code == 400 and "nope" in bad.json()["detail"]

    # Save on the selected entry with another paper's BibTeX: added beside it
    other = client.post(
        "/api/bib/add",
        json={
            "raw_bibtex": "@misc{devlin2019bert, title={Totally different paper}, year={2019}}",
            "replace_cite_key": "bert",
        },
    ).json()
    assert other["kept_separate"] == "bert" and other["cite_key"] == "devlin2019bert"
    same = client.post(
        "/api/bib/add",
        json={"raw_bibtex": "@misc{bert, title={BERT}, year={2019}}", "replace_cite_key": "bert"},
    ).json()
    assert same["kept_separate"] is None


def test_cli_sync_cites(config_dir: Path, sample_git_repo: Path) -> None:
    _paper(sample_git_repo)
    _project(config_dir, sample_git_repo)
    record_renames(sample_git_repo, {"draft1": "vaswani2017attention"})
    dry = runner.invoke(cli.app, ["bib", "sync-cites", "--dry-run"])
    assert dry.exit_code == 0, dry.output
    assert "draft1 -> vaswani2017attention  (2 use(s))" in dry.output
    assert "vaswani2017: close to vaswani2017attention" in dry.output
    assert "ghost: not in refs.bib" in dry.output
    assert "\\cite{draft1}" in (sample_git_repo / "main.tex").read_text("utf-8")
    bad = runner.invoke(cli.app, ["bib", "sync-cites", "--map", "nonsense"])
    assert bad.exit_code == 1 and "OLD=NEW" in bad.output
    wrong = runner.invoke(cli.app, ["bib", "sync-cites", "--map", "ghost=nope"])
    assert wrong.exit_code == 1 and "nope" in wrong.output
    done = runner.invoke(
        cli.app, ["bib", "sync-cites", "--map", "vaswani2017=vaswani2017attention"]
    )
    assert done.exit_code == 0 and "Updated 3" in done.output
    (sample_git_repo / "main.tex").write_text("\\cite{bert}\n", encoding="utf-8")
    ok = runner.invoke(cli.app, ["bib", "sync-cites"])
    assert ok.exit_code == 0 and "Every \\cite{} key is in refs.bib" in ok.output
    (sample_git_repo / "main.tex").write_text("\\cite{ghost}\n", encoding="utf-8")
    nothing = runner.invoke(cli.app, ["bib", "sync-cites"])
    assert nothing.exit_code == 0 and "ghost: not in refs.bib" in nothing.output
