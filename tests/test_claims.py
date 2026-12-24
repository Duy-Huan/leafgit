"""Finding the sentences that cite a paper, and comparing them with its words."""

from __future__ import annotations

import pytest

from leafgit.claims import claims_in, copied_from, is_quote_of, numbers, readable

PAPER = r"""\documentclass{article}
\newcommand{\nope}{not here \cite{preamble}}
\begin{document}
\section{Related work on \cite{heading}}
Deep nets help~\cite{he}. % a comment \cite{comment}
The \emph{Transformer} has 8 heads.~\cite{vas} It is fast, e.g.\ on GPUs \citep[p.~2]{vas, he}!
No citation here.

\begin{itemize}
  \item BERT~\cite{devlin} reaches 80.5\%, see Fig.~\ref{fig:x}
  \item \textbf{GPT-3} \cite{brown}
\end{itemize}
\begin{tabular}{l} 28.4~\cite{table} \end{tabular}
\begin{equation} x \cite{math} \end{equation}
\begin{figure}\caption{Speed after \cite{fig}. More.}\end{figure}
\nocite{hidden}
Two at once \parencites{a}{b}, as Smith et al. show.
\end{document}
"""


def test_the_sentences_that_cite() -> None:
    found = claims_in(PAPER, "main.tex")
    assert [(c.line, c.keys, c.text) for c in found] == [
        (5, ["he"], "Deep nets help [he]."),
        (6, ["vas"], "The Transformer has 8 heads. [vas]"),
        (6, ["vas", "he"], "It is fast, e.g. on GPUs [vas, he]!"),
        (10, ["devlin"], "BERT [devlin] reaches 80.5%, see Fig."),
        (11, ["brown"], "GPT-3 [brown]"),
        (15, ["fig"], "Speed after [fig]."),
        (17, ["a", "b"], "Two at once [a, b], as Smith et al. show."),
    ]
    assert {c.file for c in found} == {"main.tex"}


def test_a_fragment_without_a_document() -> None:
    (claim,) = claims_in("It holds.\n\\cite{late}\n\nNext.")
    assert (claim.text, claim.file, claim.line) == ("It holds. [late]", "", 1)
    assert claims_in("Nothing to see.") == []
    assert len(claims_in("word " * 400 + r"\cite{long}.")[0].text) == 700


def test_a_number_after_a_citation_belongs_to_that_paper() -> None:
    text = r"""BERT~\cite{devlin} reads both sides. It has 340M parameters. That is much.
It scores 80.5\%. Our model has 12M parameters. See~\cite{a,b}. They have 7 layers.

A new paragraph has 3 ideas."""
    found = [(c.text, c.keys, c.after) for c in claims_in(text)]
    first = "BERT [devlin] reads both sides."
    assert found == [
        (first, ["devlin"], ""),
        ("It has 340M parameters.", ["devlin"], first),
        ("It scores 80.5%.", ["devlin"], f"{first} It has 340M parameters. That is much."),
        ("See [a, b].", ["a", "b"], ""),
    ]


def test_latex_as_a_reader_sees_it() -> None:
    assert readable(r"$5\times10^3$ a\,b \href{http://x}{link} \& $\pm$ {\bf c}|d \\ e") == (
        "5×10^3 a b link & ± c/d e"
    )


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("60 000 and 60,000 and 28,4 and 28.40", {"60000", "28.4"}),
        ("1,234,567.5 and 0,125 and 1\u202f000", {"1234567.5", "0.125", "1000"}),
        ("LeNet-5 since 1998, v1.1 on WMT14 and 7.93%", {"7.93"}),
    ],
)
def test_numbers_that_are_results(text: str, found: set[str]) -> None:
    assert numbers(text) == found


def test_all_numbers_of_a_paper() -> None:
    assert numbers("LeNet-5 since 1998, two layers", everywhere=True) == {"5", "1998", "2"}
    assert numbers("4.33 26.4 213 28 512", everywhere=True) >= {"26.4", "213", "28", "512"}


SOURCE = (
    """The dominant models are based on complex recurrent or convolutional neural
networks that include an en-
coder and a decoder [5]. We show this."""
    + " Then comes something else." * 20
    + """
There is also a language model with 175 billion parameters."""
)


@pytest.mark.parametrize(
    ("text", "copied"),
    [
        # As it stands, over line breaks, hyphens and citation marks.
        (
            "Networks that include an encoder and a decoder. We show [a] this.",
            "Networks that include an encoder and a decoder. We show this.",
        ),
        # A few words changed.
        (
            "The leading models are based on complicated recurrent or convolutional neural nets "
            "that include an encoder.",
            "The dominant models are based on complex recurrent or convolutional neural networks "
            "that include an encoder",
        ),
        ("GPT-3 is a language model with 175 billion parameters [a].", ""),  # names and numbers
        ("Earlier work used recurrence or convolution in both halves of the network [a].", ""),
        # The same words, but from all over the paper or in another order.
        (
            "A language model with 175 billion parameters is unlike what others call complex "
            "recurrent or convolutional networks today.",
            "",
        ),
        ("They write that ``networks that include an encoder and a decoder'' win [a].", ""),
        ("They write: “networks that include an encoder and a decoder. We show", ""),
        ("networks that include an encoder and a decoder. We show a'' [a].", ""),
    ],
)
def test_words_taken_over_from_a_paper(text: str, copied: str) -> None:
    assert copied_from(text, SOURCE) == copied


def test_the_wording_of_a_paragraph_that_cites() -> None:
    long = "This one has no number and no citation but quite a few words."
    text = f"{long}\nIt is so~\\cite{{a}}. Short one. {long} And~\\cite{{b}}.\n\n{long}"
    found = [(c.text, c.keys, c.after) for c in claims_in(text) if c.aside]
    assert found == [(long, ["a", "b"], "")] * 2  # the last paragraph cites nothing


def test_a_quote_may_differ_in_layout_only() -> None:
    source = "We do not use drop-\nout [13], following the practice in [16]. " + "x" * 50
    assert is_quote_of("We do not use dropout, following the practice in [2].", source)
    assert not is_quote_of("We always use dropout and weight decay for every layer.", source)
    assert is_quote_of("dropout", source) and not is_quote_of("maxout", source)
    assert not is_quote_of("...", source)
    # NotebookLM puts places together, such as the cells of a table.
    assert is_quote_of("do not use dropout ... practice in | [16]", source)
    assert not is_quote_of("always use dropout ... on every layer | out", source)
