#!/usr/bin/env python3
"""A NotebookLM that has read one paper, for the tasks that check citations.

    python notebooklm.py --install paper .eval-config/bin

ties the sandbox paper to it and puts the command `notebooklm` on that path.
"""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

SOURCE = "s1"
TEXT = (
    "Attention Is All You Need. We compare our method with earlier work. Attention mechanisms are "
    "widely used. The method reaches 91.2 percent accuracy."
)
FACT = "The method reaches 91.2 percent accuracy."


def install(paper: Path, folder: Path) -> None:
    source = {"source": "a.pdf", "remote_id": SOURCE, "title": "A", "cite_key": "vaswani2017"}
    config = {"notebook_id": "nb", "notebook_title": "Reading", "synced_sources": [source]}
    path = paper / ".paper_materials" / "notebooklm_config.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(config), encoding="utf-8")
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copy(__file__, folder / "notebooklm")
    (folder / "notebooklm").chmod(0o755)


def judge(line: str) -> str:
    """The verdict on one numbered sentence of a check."""
    number, text = re.match(r"(\d+)\. \[.+?\] (.*)", line).groups()  # type: ignore[union-attr]
    values = re.findall(r"\d+\.\d+", text)
    if not values:
        return f"{number} | GENERAL | none | none"
    if set(values) == {"91.2"}:
        return f"{number} | SUPPORTED | {FACT} | none"
    return f"{number} | CONTRADICTED | {FACT} | The paper says 91.2 percent"


def answer(args: list[str]) -> object:
    if args[0] == "list":
        return {"notebooks": [{"id": "nb", "title": "Reading"}]}
    if args[:2] == ["source", "list"]:
        return {"sources": [{"id": SOURCE, "title": "Attention Is All You Need"}]}
    if args[:2] == ["source", "guide"]:
        return {"summary": TEXT, "keywords": ["attention"]}
    if args[:2] == ["source", "fulltext"]:
        return {"content": TEXT}
    if args[:2] == ["source", "search"]:
        return [{"source_id": SOURCE, "text": FACT}]
    if args[0] == "suggest-next-steps":
        return {"suggestions": [{"question": "Which accuracy does the method reach?"}]}
    if args[0] == "ask" and args[-1].startswith("Check statements"):
        lines = [line for line in args[-1].splitlines() if re.match(r"\d+\. \[", line)]
        return {"answer": "\n".join(judge(line) for line in lines)}
    if args[0] == "ask":
        cited = {"source_id": SOURCE, "citation_number": 1, "cited_text": FACT}
        return {"answer": f"{FACT[:-1]} [1].", "references": [cited]}
    sys.exit("notebooklm: not available in the evals")


if __name__ == "__main__":
    if sys.argv[1] == "--install":
        install(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        print(json.dumps(answer(sys.argv[1:])))
