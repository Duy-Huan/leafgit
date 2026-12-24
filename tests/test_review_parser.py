"""Reviews are cut into comments word for word, whoever wrote them and however."""

from __future__ import annotations

import pytest

from leafgit.review_parser import same_words, split_review

DECISION = """Dear Authors,

Both reviewers feel that the paper claims more than it shows. Please address this.

The Associate Editor

Reviewer 1

The paper is pleasant to read. I have some concerns.

1. The claim does not follow from the experiments. The authors test
forms, and conclude that it works everywhere.
- on scans
- on photos

2) No speed is reported.

Reviewer 2 is right about the seeds, by the way.

Minor: "this results" in the conclusion.

**Referee #2:**
[Major] Why not more data?

Dear me.
"""


def test_a_decision_letter_with_two_reviewers() -> None:
    found = split_review(DECISION, "ROUND1")
    assert [(c.reviewer, c.remark, c.severity, c.text.split("\n")[0]) for c in found] == [
        ("AE", True, "", "Dear Authors,"),
        (
            "AE",
            False,
            "",
            "Both reviewers feel that the paper claims more than it shows. Please address this.",
        ),
        ("AE", True, "", "The Associate Editor"),
        ("R1", True, "", "The paper is pleasant to read. I have some concerns."),
        ("R1", False, "", "The claim does not follow from the experiments. The authors test"),
        ("R1", False, "", "No speed is reported."),
        ("R1", True, "", "Reviewer 2 is right about the seeds, by the way."),
        ("R1", False, "Minor", 'Minor: "this results" in the conclusion.'),
        ("R2", False, "Major", "[Major] Why not more data?"),
        ("R2", True, "", "Dear me."),
    ]
    first = next(c for c in found if "does not follow" in c.text)
    assert first.text.endswith(
        "forms, and conclude that it works everywhere.\n- on scans\n- on photos"
    )
    kept = "".join("".join(c.text.split()) for c in found)
    assert "conclusion" in kept and "everywhere" in kept


def test_a_review_with_headings() -> None:
    review = """# Reviewer 1
## Summary
It is about forms.

## Strengths
- clear writing

## Weaknesses
1. First weak point

   with a second paragraph
   1. and an inner list
* [Major] A bullet after a number

Minor issues:

- a typo in line 3
- ok

## Questions
Why does it work at all?

### Overall score
7 of 10 points
"""
    found = split_review(review, "R1")
    assert [(c.text, c.severity) for c in found if not c.remark] == [
        (
            "First weak point\n\nwith a second paragraph\n1. and an inner list\n"
            "* [Major] A bullet after a number",
            "",
        ),
        ("a typo in line 3", "Minor"),
        ("Why does it work at all?", ""),
    ]
    assert {c.text for c in found if c.remark} == {
        "It is about forms.",
        "clear writing",
        "ok",
        "7 of 10 points",
    }
    assert {c.reviewer for c in found} == {"R1"}


@pytest.mark.parametrize(
    ("review", "names"),
    [
        ("Comments from Reviewer 3:\nToo long by far.", ["X"]),
        (
            "## Associate Editor\nPlease shorten it a lot, thank you all.\n# Reviewer A\nWhy so?",
            ["AE", "RA"],
        ),
        (
            "Phản biện 1\n1. Thiếu thực nghiệm.\nPhản biện 2\nCâu hỏi 1: Vì sao như vậy?",
            ["R1", "R2"],
        ),
        ("", []),
    ],
)
def test_who_wrote_it(review: str, names: list[str]) -> None:
    found = split_review(review, "X")
    assert list(dict.fromkeys(c.reviewer for c in found)) == names


def test_parts_are_the_whole_again() -> None:
    assert same_words(["Add X. ", "And\n Y."], "Add X. And Y.")
    assert not same_words(["Add X."], "Add X. And Y.")
