"""Whether the papers say what the text claims: verdicts, their proof, and who may overrule them."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from leafgit import claim_check, mcp_server, notebooklm_bridge
from leafgit.claim_check import ClaimCheck, Finding, Kept, _parts
from leafgit.claims import claims_in
from leafgit.git_ops import GitManager
from leafgit.notebooklm_bridge import NotebookLMBridge
from leafgit.orchestra import PaperOrchestra
from tests import papers
from tests.papers import Notebook, file_pdf, link_paper

MAIN = r"""\documentclass{article}
\begin{document}
The error is 3.5 percent~\cite{one}.
Traffic falls by 12 percent~\cite{two}.
\input{sections/more}
\end{document}
"""


@pytest.fixture
def repo(sample_git_repo: Path, config_dir: Path) -> Path:
    (sample_git_repo / "main.tex").write_text(MAIN, encoding="utf-8")
    (sample_git_repo / "sections").mkdir(exist_ok=True)
    (sample_git_repo / "sections" / "more.tex").write_text("Nothing.\n", encoding="utf-8")
    (sample_git_repo / "old_draft.tex").write_text(r"Old and wrong~\cite{one}.")
    return sample_git_repo


class Judge:
    """NotebookLM's verdict lines. `said` maps a part of a sentence to the rest of its line."""

    def __init__(self, **said: str) -> None:
        self.said = said
        self.questions: list[str] = []

    def __call__(self, args: list[str]) -> dict[str, Any]:
        self.questions.append(args[-1])
        lines = ["Here you go:"]
        for number, text in re.findall(r"^(\d+)\. (\[.+)$", args[-1], re.M):
            text = text.rpartition('") ')[2]  # Without the sentences that it follows on
            rest = next((rest for words, rest in self.said.items() if words in text), "")
            lines += [f"**{number}** | {rest}"] if rest else []
        return {"answer": "\n".join(lines)}


@pytest.fixture(autouse=True)
def notebook(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Notebook:
    book = link_paper(repo, tmp_path, monkeypatch)
    book.text = {"content": "The error is 3.5 percent. Traffic falls by 12 percent on roads."}
    book.answer = Judge(
        error='SUPPORTED | "The error is 3.5 percent." [1] | none',
        Traffic="SUPPORTED | Traffic falls by 12 percent on roads. | none",
    )
    return book


def check_of(repo: Path) -> ClaimCheck:
    return ClaimCheck(repo, repo / "refs.bib")


def verdict(repo: Path, text: str) -> Any:
    """What is found out about one sentence."""
    check = check_of(repo)
    report = check.check(claims_in(text))
    return report.findings[0] if report.findings else report


def test_right_sentences_are_only_counted(repo: Path, notebook: Notebook) -> None:
    found = mcp_server.ref_check()
    assert found == {"project": "paper", "ok": 2}  # `old_draft.tex` is not part of the paper
    (question,) = notebook.answer.questions
    assert "1. [one] The error is 3.5 percent [one]." in question
    assert notebook.asked()[0][1:5] == ["-s", "s1", "-s", "s2"]
    # Verdicts are kept for each source and travel with Git; only a changed sentence is asked again.
    kept = repo / ".paper_materials" / "claim_checks"
    assert sorted(path.name for path in kept.iterdir()) == ["s1.json", "s2.json"]
    assert mcp_server.ref_check()["ok"] == 2 and len(notebook.asked()) == 1
    (repo / "main.tex").write_text(MAIN.replace("falls by 12", "went down by 12"))
    assert mcp_server.ref_check(file="main.tex")["ok"] == 2
    assert "error" not in notebook.answer.questions[1]


def test_wrong_sentences_come_with_the_papers_words(repo: Path, notebook: Notebook) -> None:
    notebook.answer = Judge(
        error="PARTLY | The error is 3.5 percent on COCO. | Only on COCO",
        Traffic="NOT FOUND | none | The source is about errors",
    )
    notebook.found = [{"source_id": "s2", "text": "x"}, {"source_id": "s1", "text": "x"}]
    found = mcp_server.ref_check()
    assert found["ok"] == 0 and found["problems"] == [
        {
            "text": "The error is 3.5 percent [one].",
            "verdict": "overstated",
            "quote": "The error is 3.5 percent on COCO.",
            "note": "Only on COCO",
            "citekey": "one",
            "file": "main.tex",
            "line": 3,
        },
        {
            "text": "Traffic falls by 12 percent [two].",
            "verdict": "not_found",
            "note": "The source is about errors",
            "closest": "one",
            "citekey": "two",
            "file": "main.tex",
            "line": 4,
        },
    ]
    notebook.found = []
    assert verdict(repo, r"Traffic is one thing~\cite{two}.").closest == ""


def test_leafgit_checks_the_quote_and_the_numbers_itself(
    repo: Path, notebook: Notebook, tmp_path: Path
) -> None:
    notebook.answer = Judge(error="SUPPORTED | The error is zero on every known dataset. | none")
    finding = verdict(repo, r"The error is 3.5 percent~\cite{one}.")
    assert finding.verdict == "unproven" and "quote is not in the paper" in finding.note
    notebook.answer = Judge(error="SUPPORTED | The error is 3.5 percent. | none")
    finding = verdict(repo, r"The error is 3.6 percent~\cite{one}.")
    assert finding.verdict == "unproven" and finding.note == "The paper does not contain 3.6."
    # Without a quote the numbers still have to be there.
    notebook.answer = Judge(error="GENERAL | none | none")
    assert verdict(repo, r"The error is 9.9 here~\cite{one}.").verdict == "unproven"
    # The author's own numbers, and those of a second paper, are not this paper's.
    notebook.answer = Judge(error="SUPPORTED | The error is 3.5 percent. | none")
    for text in (
        r"Our error is 2.2, better than~\cite{one}.",
        r"The error is 3.5~\cite{one}, or 7.7~\cite{three}.",
    ):
        assert check_of(repo).check(claims_in(text)).ok == 1
    # The quote lacks the number, but the PDF has it: the page is kept for the author.
    file_pdf(repo, tmp_path, "one", [(9, "Cover.")], [(9, "The error is 3.5 percent of 48 cases.")])
    check = check_of(repo)
    assert check.check(claims_in(r"The error of 48 cases is 3.5 percent~\cite{one}.")).ok == 1
    kept = check._kept("s1")
    assert [(k.page, k.quote) for k in kept.values() if "48" in k.text] == [
        (2, "The error is 3.5 percent of 48 cases.")
    ]
    # Two numbers of the paper in one sentence, which it never puts together: no page is named.
    text = r"The error is 3.5 percent~\cite{one}. The error is 3.5 percent on 7 roads~\cite{one}."
    file_pdf(repo, tmp_path, "two", [(9, "The error is 3.5 percent.")], [(9, "The 7 roads.")])
    check = check_of(repo)
    assert check.check(claims_in(text.replace("one", "two"))).ok == 2
    assert [k.page for k in check._kept("s2").values() if "7 roads" in k.text] == [0]


def test_sentences_that_follow_on_a_citation(repo: Path, notebook: Notebook) -> None:
    long = "It is a long story. " * 40
    (repo / "main.tex").write_text(
        r"The paper~\cite{one} is good. It has an error of 4 percent. " + long + "Then 8 GB. "
        "It fell to 3.5.",
        encoding="utf-8",
    )
    notebook.answer = Judge(
        error="CONTRADICTED | The error is 3.5 percent. | It is 3.5",
        fell="SUPPORTED | The error is 3.5 percent. | none",
        good="GENERAL | none | none",
        GB="NOT FOUND | none | Not about memory",
    )
    found = mcp_server.ref_check()
    (question,) = notebook.answer.questions
    assert '2. [one] (It follows on "The paper [one] is good.") It has an error of 4' in question
    assert " ... " in question and len(question) < 4500
    assert found["ok"] == 2 and [p["text"] for p in found["problems"]] == [
        "It has an error of 4 percent."
    ]
    assert "after" not in found["problems"][0]
    # A number of the writers themselves is no mistake; an agent hears of it all the same.
    assert [(row["text"], row["verdict"]) for row in found["uncited"]] == [
        ("Then 8 GB.", "uncited")
    ]


PAPER = """The error is 3.5 percent. We found that drivers rarely notice the new signs before
they have passed the second crossing of the old road."""


def test_sentences_have_to_be_in_the_writers_own_words(repo: Path, notebook: Notebook) -> None:
    notebook.text = {"content": PAPER}
    notebook.answer = Judge(drivers="SUPPORTED | drivers rarely notice the new signs | none")
    same = "drivers rarely notice the new signs before they have passed the second crossing"
    text = rf"""Yet {same}. In short, drivers see them late~\cite{{one}}. Then {same}~\cite{{one}}.
But this sentence says it in quite a different way, and nobody minds."""
    found = mcp_server.ref_check(text=text)
    assert found["ok"] == 1  # what claims nothing is not counted
    asked = notebook.answer.questions
    assert len(asked) == 1 and "Yet" not in asked[0] and "nobody" not in asked[0]
    aside, cited = found["problems"]
    assert aside["quote"].rstrip(".") == cited["quote"].rstrip(".") == same
    assert aside["verdict"] == cited["verdict"] == "copied" and "in your own" in aside["note"]
    assert mcp_server.ref_check(text=text) == found and len(asked) == 1
    # The author may keep it, like any other.
    check = check_of(repo)
    wrong = check.report(claims_in(text)).wrong
    check.accept(wrong[0].id, "It is our own paper")
    assert len(check.report(claims_in(text)).wrong) == 1


def test_the_title_of_a_paper_is_no_copy(repo: Path, notebook: Notebook) -> None:
    check = check_of(repo)
    title = "Why Drivers Rarely Notice the New Signs Before They Have Passed"
    check.query.entries["one"].title = f"{{{title}}}"
    notebook.text = {"content": f"{title}. {PAPER}"}
    text = f"The study {title} is about roads and their many users~\\cite{{one}}. Good."
    notebook.answer = Judge(study="GENERAL | none | none")
    assert check.check(claims_in(text)).ok == 1
    check.query.entries["one"].title = ""
    assert check._wording(check_finding(text)).verdict == "copied"


def check_finding(text: str) -> Finding:
    return Finding(id="one:x", citekey="one", text=text, verdict="new")


def test_wording_never_pushes_out_verdicts(
    repo: Path, notebook: Notebook, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(claim_check, "MAX_KEPT", 2)
    check, row = check_of(repo), Kept(text="", verdict="ok")
    check._keep("s1", {"a": row, "b": row, "c": row})
    check._keep("s1", {"1w": row, "2w": row, "3w": row})
    assert list(check._kept("s1")) == ["b", "c", "2w", "3w"]


def test_wording_waits_when_the_author_stops(repo: Path, notebook: Notebook) -> None:
    long = "Nobody has ever asked them why they do not look at it"
    claims, check = claims_in(rf"{long}. So~\cite{{one}}."), check_of(repo)
    notebook.answer = Judge(So="GENERAL | none | none")
    said = iter([False] * 1)
    list(check.checking(claims, lambda: next(said, True)))
    assert [f.aside for f in check.report(claims).findings if f.verdict == "new"][:1] == [True]


def test_a_source_without_text_is_believed(repo: Path, notebook: Notebook) -> None:
    notebook.text = "not JSON"
    assert mcp_server.ref_check()["ok"] == 2


def test_what_cannot_be_asked(repo: Path, notebook: Notebook) -> None:
    text = r"It is so~\cite{ghost}. And so~\cite{three}."
    found = mcp_server.ref_check(text=text)
    assert found["unchecked"] == {
        "ghost": "This key is not in the .bib.",
        "three": "The paper is not in NotebookLM.",
    }
    assert notebook.calls == [] and "problems" not in found
    with pytest.raises(ValueError, match="not both"):
        mcp_server.ref_check(text="x", file="main.tex")
    for name in ("../x.tex", "refs.bib", "none.tex"):
        with pytest.raises(ValueError, match="Not a .tex file"):
            mcp_server.ref_check(file=name)


def test_a_sentence_without_a_verdict_is_asked_about_twice(repo: Path, notebook: Notebook) -> None:
    notebook.answer = Judge(error="SUPPORTED | The error is 3.5 percent. | none")
    found = mcp_server.ref_check()
    assert found["ok"] == 1 and len(notebook.answer.questions) == 2
    (problem,) = found["problems"]
    assert problem["verdict"] == "unproven" and "gave no verdict" in problem["note"]


def test_notebooklm_that_answers_something_else_or_nothing(repo: Path, notebook: Notebook) -> None:
    notebook.answer = {"answer": "I cannot do that."}
    found = mcp_server.ref_check()
    assert found["pending"] == 2 and "gave no verdict" in found["degraded"]
    notebook.fail = "signed out"
    assert mcp_server.ref_check()["degraded"] == "signed out"
    assert list(check_of(repo).checking(check_of(repo).claims(), lambda: True)) == []


def test_verdicts_that_cannot_be_read_are_asked_for_again(repo: Path, notebook: Notebook) -> None:
    mcp_server.ref_check()
    path = repo / ".paper_materials" / "claim_checks" / "s1.json"
    path.write_text(json.dumps({"x": 1}))
    (path.parent / "s2.json").write_text("[]")
    assert mcp_server.ref_check()["ok"] == 2 and len(notebook.asked()) == 2


def test_only_the_author_keeps_a_sentence(repo: Path, notebook: Notebook) -> None:
    notebook.answer = Judge(
        error="CONTRADICTED | The error is 3.5 percent. | It is lower",
        Traffic="SUPPORTED | Traffic falls by 12 percent. | none",
    )
    check = check_of(repo)
    (finding,) = check.check(check.claims()).findings
    assert finding.blocks and finding.place == "main.tex:3 [one]"
    check.accept(finding.id, "  Read off \n Figure 3. ")
    report = check.report(check.claims())
    assert not report.wrong and report.findings[0].accepted == "Read off Figure 3."
    assert mcp_server.ref_check() == {"project": "paper", "ok": 1, "accepted": 1}
    # It is this sentence that the author kept, not what an agent makes of it.
    (repo / "main.tex").write_text(MAIN.replace("3.5", "2.5"))
    assert mcp_server.ref_check()["problems"]
    (repo / "main.tex").write_text(MAIN)
    check.accept(finding.id, "")
    assert mcp_server.ref_check()["problems"]
    for ident in ("two:x", "ghost:x", "nothing", finding.id.replace("one", "two")):
        with pytest.raises(ValueError, match="nothing to accept"):
            check.accept(ident, "Because.")


def test_a_renamed_neighbour_does_not_change_a_sentence() -> None:
    ident = claim_check._sentence_id
    assert ident("A [x, one] b.", "one") == ident("A [y, one]  B.", "one")
    assert ident("A [one] b [x].", "one") != ident("A [one] b [x].", "x")


def test_questions_have_a_limited_size(repo: Path) -> None:
    many = [
        claim_check.Finding(text="T", verdict="new", id=f"k{n // 2}:{n}", citekey=f"k{n // 2}")
        for n in range(30)
    ]
    assert [len(part) for part in _parts(many)] == [20, 10]
    one_each = [f.model_copy(update={"citekey": f.id}) for f in many]
    assert [len(part) for part in _parts(one_each)] == [12, 12, 6]
    # Longer sentences, or the same length with accents: fewer of them.
    for text, most in (("T" * 280, 10), ("ế" * 280, 3)):
        parts = _parts([f.model_copy(update={"text": text}) for f in many])
        assert max(len(part) for part in parts) == most and sum(map(len, parts)) == 30


def test_a_long_section_is_checked(
    repo: Path, notebook: Notebook, monkeypatch: pytest.MonkeyPatch
) -> None:
    long = ", which holds for every road and every hour of the day that was measured" * 4
    text = " ".join(
        rf"Traffic falls by 12 percent in case {n}{long}~\cite{{two}}." for n in "abcdefghijkl"
    )
    (repo / "main.tex").write_text(MAIN + text)
    assert mcp_server.ref_check() == {"project": "paper", "ok": 14}
    assert len(notebook.asked()) == 2
    # What is refused all the same is asked in halves, down to a sentence that nobody can check.
    monkeypatch.setattr(papers, "LONGEST_QUESTION", 1900)
    monkeypatch.setattr(notebooklm_bridge, "ASK_BYTES", 1500)
    (repo / "main.tex").write_text(MAIN.replace("falls", "fell") + text.replace("falls", "fell"))
    found = mcp_server.ref_check(
        text=f"{text.replace('falls', 'fell')} It is so{long * 12}~\\cite{{one}}."
    )
    assert found["ok"] == 12
    (problem,) = found["problems"]
    assert "Make it simpler" in problem["note"] and problem["verdict"] == "unproven"


# -- the way from Literature to Writing ------------------------------------------------------------


def test_writing_waits_for_the_literature(repo: Path, notebook: Notebook) -> None:
    notebook.answer = Judge(
        error="CONTRADICTED | The error is 3.5 percent. | It is 4.5",
        Traffic="SUPPORTED | Traffic falls by 12 percent. | none",
    )
    orchestra = PaperOrchestra(repo)
    for refused in (
        lambda: orchestra.get_stage_prompt("writing"),
        lambda: mcp_server.orchestra_get_stage_prompt("refinement"),
        lambda: orchestra.record_review("improvement", "Good."),
    ):
        with pytest.raises(ValueError, match=r"(?s)do not support 1 .*main\.tex:3 \[one\]: contra"):
            refused()
    assert orchestra.status().current_stage == "materials"
    assert orchestra.get_stage_prompt("literature")  # to correct it
    assert orchestra.record_review("neutral", "Fine.")
    # Nothing else waits for it.
    assert GitManager(repo).commit("Draft", add_all=True)
    check = check_of(repo)
    check.accept(check.report(check.claims()).wrong[0].id, "Table 2 says so.")
    assert "Step 4" in orchestra.get_stage_prompt("writing")
    assert orchestra.record_review("improvement", "Good.")
    assert orchestra.record_review("improvement", "Better.")


def test_the_gate_waits_for_the_answers_but_not_for_a_broken_notebooklm(
    repo: Path, notebook: Notebook, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits = PaperOrchestra(repo, patience=0)
    monkeypatch.setattr(claim_check.JOBS, "start", lambda *_a, **_k: None)
    with pytest.raises(ValueError, match=r"2 sentence\(s\) are still being checked"):
        waits.get_stage_prompt("writing")


def test_a_notebooklm_that_does_not_answer_stops_nothing(repo: Path, notebook: Notebook) -> None:
    notebook.fail = "signed out"
    prompt = PaperOrchestra(repo).get_stage_prompt("writing")
    assert prompt.endswith("2 sentence(s) could not be checked: signed out")
    assert GitManager(repo).commit("Draft", add_all=True)


def test_nothing_but_paperorchestra_has_the_gate() -> None:
    """Compiling, Git and every sync go on whatever the check says."""
    package = Path(claim_check.__file__).parent
    texts = {path.name: path.read_text(encoding="utf-8") for path in package.rglob("*.py")}
    assert {name for name, text in texts.items() if "literature_gate" in text} == {
        "claim_check.py",
        "orchestra.py",
    }


def test_a_paper_without_a_notebook_has_no_gate(repo: Path, notebook: Notebook) -> None:
    config = repo / ".paper_materials" / "notebooklm_config.json"
    config.write_text("{}")
    assert not NotebookLMBridge(repo).status()["bound"]
    assert "Step 4" in PaperOrchestra(repo).get_stage_prompt("writing")
    assert notebook.calls == []


def test_the_gate_reads_every_bib_of_the_paper(repo: Path, notebook: Notebook) -> None:
    (repo / "extra.bib").write_text("@misc{unused,\n  title={Unused}\n}\n")
    (repo / ".ref").mkdir(exist_ok=True)
    (repo / ".ref" / "copy.bib").write_text("@misc{one,\n  title={Other}\n}\n")
    assert "could not" not in PaperOrchestra(repo).get_stage_prompt("writing")


def test_no_question_ever_opens_a_new_conversation(repo: Path, notebook: Notebook) -> None:
    """`ask --new` deletes the conversation that the author has in the notebook."""
    mcp_server.ref_check()
    mcp_server.ref_query(["one"], "What?")
    mcp_server.ref_query(["one"], "What else?", each=True)
    mcp_server.ref_search("words")
    mcp_server.notebooklm_query("And now?", use_cache=False)
    mcp_server.notebooklm_query()
    assert notebook.calls and not [call for call in notebook.calls if "--new" in call]
    source = (Path(claim_check.__file__).parent).rglob("*.py")
    assert not [path.name for path in source if '"--new"' in path.read_text(encoding="utf-8")]
