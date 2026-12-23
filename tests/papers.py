"""A paper with references, some of them in a NotebookLM that answers from Python."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from leafgit.notebooklm_bridge import NotebookLMBridge, NotebookLMError
from leafgit.ref_query import RefQuery
from leafgit.registry import ProjectRegistry
from tests.qa.tiny_pdf import Line, fake_poppler, write_pdf

BIB = """@article{one,
  title={Low Power Transformers},
  doi={10.1109/ONE.1}
}
@article{two,
  title={Graph Networks for Traffic}
}
@article{three,
  title={Paywalled Results},
  doi={10.1109/THREE.3}
}
@article{four,
  title={Results Without a Link},
  abstract={We measure four things.}
}
"""
# The real one takes a little more than this, or refuses with these words.
LONGEST_QUESTION = 4300
REFUSED = "Error: Chat request was rejected by the server (status 3). This usually means the ..."
ANSWER = {
    "answer": "**A** uses COCO [1, 2]. B reaches 91.2% [2-3]. Nobody says why [9].",
    "references": [
        {"source_id": "s1", "citation_number": 1},
        {"source_id": "s2", "citation_number": 2},
        {"source_id": "elsewhere", "citation_number": 3},
        {"source_id": "s1", "citation_number": "x"},
        "noise",
    ],
}


class Notebook:
    """What the `notebooklm` command answers. An answer may be a function of the arguments."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.answer: Any = ANSWER
        self.guide: Any = {"summary": "It is **about** COCO.", "keywords": ["COCO", "power"]}
        self.found: Any = []
        self.text: Any = {"content": ""}
        self.next: Any = {"suggestions": [{"question": "Which is fastest?"}, "noise", {}]}
        self.fail = ""

    def run(self, args: list[str], timeout: int = 60) -> str:
        self.calls.append(args)
        if self.fail:
            raise NotebookLMError(self.fail)
        kind = args[1] if args[0] == "source" else args[0]
        if kind == "ask" and len(args[-1].encode()) > LONGEST_QUESTION:
            raise NotebookLMError(REFUSED)
        said = {
            "ask": self.answer,
            "guide": self.guide,
            "search": self.found,
            "fulltext": self.text,
            "suggest-next-steps": self.next,
        }[kind]
        said = said(args) if callable(said) else said
        return said if isinstance(said, str) else json.dumps(said)

    def asked(self, kind: str = "ask") -> list[list[str]]:
        return [call for call in self.calls if kind in call[:2]]


def link_paper(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Notebook:
    """`one` and `two` are in the notebook; nothing has a PDF here."""
    book = Notebook()
    monkeypatch.setattr(NotebookLMBridge, "_run_once", book.run)
    monkeypatch.setenv("PATH", str(fake_poppler(tmp_path / "poppler")), prepend=":")
    (repo / "refs.bib").write_text(BIB, encoding="utf-8")
    bridge = NotebookLMBridge(repo)
    bridge.bind_notebook("nb-1", title="Reading")
    cfg = bridge._load_config()
    cfg.synced_sources = [
        {"source": ".ref/pdfs/one.pdf", "remote_id": "s1", "title": "one", "cite_key": "one"},
        {"source": "x", "url": "https://x/two", "remote_id": "s2", "title": "", "cite_key": "two"},
    ]
    bridge._save_config(cfg)
    ProjectRegistry().add_project("paper", repo, "")
    return book


def file_pdf(repo: Path, tmp_path: Path, key: str, *pages: list[Line]) -> None:
    asked = RefQuery(repo, repo / "refs.bib")
    asked.store.adopt(write_pdf(tmp_path / f"{key}.pdf", *pages), asked.entries[key])
