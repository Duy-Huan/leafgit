"""Spell checking, with a fake `hunspell`: what is prose, and which dictionary judges it."""

import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit import cli, spelling
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app

WORDS = {
    "en_US": {
        "we",
        "propose",
        "a",
        "receiver",
        "table",
        "result",
        "title",
        "cafe\u0301",
        "caf\u00e9",
    },
    "vi_VN": {"ch\u00fang", "t\u00f4i", "ho\u00e0", "kh\u00f4ng", "xu\u1ea5t", "\u0111\u1ec1"},
}


def hunspell(cmd: list[str], **kwargs: Any) -> "subprocess.CompletedProcess[str]":
    known = WORDS[cmd[cmd.index("-d") + 1]]
    words = [w.lstrip("^") for w in kwargs["input"].split()]
    if cmd[-1] == "-l":
        out = "".join(f"{w}\n" for w in words if w.casefold() not in known)
    elif words == ["reciever"] and "en_US" in cmd:
        out = "@(#)\n& reciever 2 0: receiver, reliever\n"
    else:
        out = "@(#)\n#\n"
    return subprocess.CompletedProcess(cmd, 0, out, "")


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> None:
    real = subprocess.run
    monkeypatch.setattr(
        spelling.subprocess,
        "run",
        lambda cmd, **kw: hunspell(cmd, **kw) if cmd[0] == "hunspell" else real(cmd, **kw),
    )


def words(found: list[dict[str, Any]]) -> list[str]:
    return [p["word"] for p in found]


SOURCE = r"""\documentclass{article}
\usepackage{zzpackage}
\title{We propose a titel}
\begin{document}
We propose a reciever \cite{zzkey} \ref{sec:zz} $zzmath$ % zzcomment
\begin{tabular}{llzz} result \end{tabular} \textbf{recieve} 50\% LaTeX IEEE x2 a
\begin{equation} zzeq \end{equation} \url{http://zz.org} Schr\"odinger \href{zz}{table}
\end{document}
"""


def test_only_prose_is_checked(tmp_path: Path, fake: None) -> None:
    found = spelling.check(tmp_path, SOURCE, "en")
    assert words(found) == ["titel", "reciever", "recieve"]
    first = found[1]
    assert (first["line"], first["column"], first["end_column"]) == (5, 14, 22)
    assert first["language"] == "English" and first["suggestions"] == ["receiver", "reliever"]
    assert spelling.check(tmp_path, "", "en") == []


def test_vietnamese_and_english_words(tmp_path: Path, fake: None) -> None:
    # "h\u00f2a" is the older place of the tone mark of "ho\u00e0"; both are right.
    text = (
        "Ch\u00fang t\u00f4i \u0111\u1ec1 xu\u1ea5t h\u00f2a receiver reciever kh\u00f4g caf\u00e9"
    )
    assert words(spelling.check(tmp_path, text, "vi")) == ["reciever", "kh\u00f4g"]
    found = spelling.check(tmp_path, text, "vi")
    assert found[0]["suggestions"] == ["receiver", "reliever"]  # an English term misspelt
    assert found[1]["language"] == "Vietnamese"
    # In an English paper Vietnamese names are still judged as Vietnamese.
    assert words(spelling.check(tmp_path, "We propose Ch\u00fang", "en")) == []


def test_the_papers_own_dictionary(tmp_path: Path, fake: None) -> None:
    spelling.add_word(tmp_path, "Beamforming")
    spelling.add_word(tmp_path, "beamforming")
    spelling.add_word(tmp_path, "MIMO")
    assert (tmp_path / spelling.PERSONAL).read_text() == "Beamforming\nMIMO\n"
    assert spelling.check(tmp_path, "beamforming", "en") == []
    for bad in ("two words", "", "a" * 65, "x}y"):
        with pytest.raises(spelling.SpellingError, match="single word"):
            spelling.add_word(tmp_path, bad)
    (tmp_path / spelling.PERSONAL).write_text("no-newline")
    spelling.add_word(tmp_path, "next")
    assert (tmp_path / spelling.PERSONAL).read_text() == "no-newline\nnext\n"
    (tmp_path / spelling.PERSONAL).unlink()
    (tmp_path / spelling.PERSONAL).symlink_to(tmp_path / "elsewhere")
    assert spelling.personal_words(tmp_path) == set()
    with pytest.raises(spelling.SpellingError, match="symbolic link"):
        spelling.add_word(tmp_path, "word")


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (FileNotFoundError(), "needs the `hunspell`"),
        (subprocess.TimeoutExpired("hunspell", 1), "too long"),
        (subprocess.CompletedProcess([], 1, "", "no dictionary"), "hunspell-en-US"),
    ],
)
def test_without_hunspell_it_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Any, message: str
) -> None:
    def run(*args: object, **kwargs: object) -> Any:
        if isinstance(failure, BaseException):
            raise failure
        return failure

    monkeypatch.setattr(spelling.subprocess, "run", run)
    with pytest.raises(spelling.SpellingError, match=message):
        spelling.check(tmp_path, "word", "en")


def test_cli_and_web(
    tmp_path: Path, config_dir: Path, fake: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    paper = tmp_path / "paper"
    paper.mkdir()
    (paper / "main.tex").write_text("We propose a reciever and a titel.\n", encoding="utf-8")
    ProjectRegistry(config_dir).add_project("paper", paper, "")
    run = CliRunner().invoke
    out = run(cli.app, ["latex", "spell"]).output
    assert "main.tex:1:14: reciever (English): receiver, reliever" in out
    assert run(cli.app, ["latex", "spell", "ghost.tex"]).exit_code == 1
    assert "Added 'titel'" in run(cli.app, ["latex", "spell", "--add", "titel"]).output
    assert run(cli.app, ["latex", "spell", "--add", "two words"]).exit_code == 1

    client = TestClient(create_app(config_dir=config_dir))
    body = {"file": "main.tex", "text": "a reciever titel"}
    answer = client.post("/api/spelling", json=body).json()
    assert words(answer["problems"]) == ["reciever"] and answer["error"] == ""
    assert client.post("/api/spelling/words", json={"word": "reciever"}).status_code == 200
    assert client.post("/api/spelling", json=body).json()["problems"] == []
    assert client.post("/api/spelling/words", json={"word": "a b"}).status_code == 400

    def broken(*args: object, **kwargs: object) -> None:
        raise spelling.SpellingError("no hunspell here")

    monkeypatch.setattr(spelling, "check", broken)
    assert client.post("/api/spelling", json=body).json()["error"] == "no hunspell here"
