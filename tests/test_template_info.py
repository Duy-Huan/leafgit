"""The form of a template: typed details become text in the paper, never LaTeX."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from leafgit.compiler import LatexCompiler
from leafgit.scaffold import DATA, ScaffoldError, create_project
from leafgit.template_info import (
    MAX_SPEC_BYTES,
    Author,
    InfoError,
    PaperInfo,
    format_authors,
    read_info,
    read_spec,
)

AUTHORS = [
    {
        "name": "Lê Văn A & B_1",
        "email": "a_b@uni.edu.vn",
        "orcid": "https://orcid.org/0000-0002-1825-0097",
        "affiliation": "Khoa 100% #1",
    },
    {"name": "Second Author"},
]
BUILT_IN = sorted(p.name for p in (DATA / "papers").iterdir() if p.is_dir())


@pytest.fixture(autouse=True)
def _git_identity(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "Researcher")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "researcher@example.com")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "no-gitconfig"))


@pytest.mark.parametrize("language", ["en", "vi"])
@pytest.mark.parametrize("template", BUILT_IN)
def test_every_built_in_takes_the_details(
    template: str, language: str, tmp_path: Path, config_dir: Path
) -> None:
    info = read_info(
        {
            "title": "Cost of 5$ {x}",
            "authors": AUTHORS,
            "school": "Trường X & Y",
            "supervisor": "TS. C_D",
            "major": "M #1",
            "city": "Huế",
            "date": "07/2028",
            "keywords": "a_b, c",
        }
    )
    create_project("p", tmp_path, config_dir, template=template, language=language, info=info)
    repo = tmp_path / "p"
    text = "".join(p.read_text() for p in repo.rglob("*.tex"))
    assert r"Cost of 5\$ \{x\}" in text and r"Lê Văn A \& B\_1" in text
    assert "@" not in text.replace(r"a\_b@uni.edu.vn", "")
    assert not (repo / "template.yaml").exists()
    spec = read_spec(DATA / "papers" / template)
    if "school" in spec.fields:
        assert r"Trường X \& Y" in text
    if spec.authors not in ("thesis", "slides"):
        assert "ORCID: 0000-0002-1825-0097" in text
    if shutil.which("pdflatex") and shutil.which("latexmk"):
        result = LatexCompiler().compile(repo, engine=spec.engine)
        assert result.success, result.errors


def test_a_tag_is_a_short_plain_word(tmp_path: Path) -> None:
    (tmp_path / "template.yaml").write_text("tags: ['Not A Tag']\n")
    with pytest.raises(InfoError, match="a tag is"):
        read_spec(tmp_path)


def test_author_styles() -> None:
    two = [Author(name="A", email="a@b.vn"), Author(name="B")]
    assert format_authors(two, "slides") == "A\\\\ {\\scriptsize a@b.vn} \\and B"
    assert format_authors(two, "thesis") == "A \\\\ B"
    assert format_authors(two, "plain") == "A\\thanks{e-mail: a@b.vn}\n\\and\nB"
    assert format_authors(two, "ieee-journal") == "A,~B%\n\\thanks{A: e-mail: a@b.vn.}"
    assert "\\IEEEauthorblockA{e-mail: a@b.vn}" in format_authors(two, "ieee-conference")


def test_authors_of_the_signal_processing_conference_template() -> None:
    authors = [
        Author(name="A", affiliation="Uni", email="a@b.vn", orcid="0000-0002-1825-0097"),
        Author(name="B", affiliation="Uni", email="b@b.vn"),
        Author(name="C", email="c@b.vn"),
        Author(name="D"),
    ]
    assert format_authors(authors, "ieee-sps").split("\n") == [
        "\\addauthor{A\\thanks{A: ORCID: 0000-0002-1825-0097.}}{1}",
        "\\addauthor{B}{1}",
        "\\addauthor{C\\thanks{C: e-mail: c@b.vn.}}{}",
        "\\addauthor{D}{}",
        "\\addaffiliation{1}{Uni}",
        "\\addemail{1}{a@b.vn, b@b.vn}",
    ]


@pytest.mark.parametrize(
    "data",
    [
        {"authors": [{"name": ""}]},
        {"authors": [{"name": "A", "email": "nobody"}]},
        {"authors": [{"name": "A", "orcid": "123"}]},
        {"authors": [{"name": "A", "phone": "1"}]},
        {"school": "two\nlines"},
        {"school": "x" * 301},
        {"unknown": "x"},
        {"covers": "3"},
    ],
)
def test_what_cannot_be_used_is_refused(data: dict[str, object]) -> None:
    with pytest.raises(InfoError):
        read_info(data)


def test_nothing_typed_is_fine() -> None:
    assert read_info(None) == PaperInfo()


def test_a_users_template_declares_its_own_form(tmp_path: Path, config_dir: Path) -> None:
    mine = config_dir / "templates" / "lab"
    mine.mkdir(parents=True)
    (mine / "main.tex").write_text("\\documentclass{article}\n% @SCHOOL@ @CITY@ @TITLE@\n")
    create_project("plain", tmp_path, config_dir, template="lab")
    # Without a form, only what has a value is replaced.
    assert "@SCHOOL@ @CITY@ plain" in (tmp_path / "plain" / "main.tex").read_text()

    (mine / "template.yaml").write_text("fields: [school]\ndefaults: {en: {school: Lab}}\n")
    create_project("formed", tmp_path, config_dir, template="lab", language="vi")
    assert "% Lab  formed" in (tmp_path / "formed" / "main.tex").read_text()


@pytest.mark.parametrize(
    "text",
    ["fields: [phone]", "authors: other", "command: rm", "[", "#" * (MAX_SPEC_BYTES + 1)],
)
def test_a_broken_form_stops_before_anything_is_made(
    text: str, tmp_path: Path, config_dir: Path
) -> None:
    mine = config_dir / "templates" / "lab"
    mine.mkdir(parents=True)
    (mine / "main.tex").write_text("\\documentclass{article}\n")
    (mine / "template.yaml").write_text(text)
    with pytest.raises(ScaffoldError, match="template.yaml"):
        create_project("p", tmp_path, config_dir, template="lab")
    assert not (tmp_path / "p" / "main.tex").exists()


def test_a_linked_form_is_ignored(tmp_path: Path) -> None:
    (tmp_path / "outside").write_text("fields: [school]\n")
    (tmp_path / "template.yaml").symlink_to(tmp_path / "outside")
    assert read_spec(tmp_path).fields == []


def test_vietnamese_names_in_an_english_paper(tmp_path: Path, config_dir: Path) -> None:
    """Only a document gets the font encoding, not a file it includes."""
    mine = config_dir / "templates" / "lab"
    mine.mkdir(parents=True)
    (mine / "main.tex").write_text(
        "\\documentclass{article}\n\\usepackage[T1]{fontenc}\n\\author{@AUTHORS@}\n"
    )
    (mine / "part.tex").write_text("Text.\n")
    info = read_info({"authors": [{"name": "Trương Đình"}]})
    create_project("p", tmp_path, config_dir, template="lab", info=info)
    assert "[T5]{fontenc}" in (tmp_path / "p" / "main.tex").read_text()
    assert (tmp_path / "p" / "part.tex").read_text() == "Text.\n"
