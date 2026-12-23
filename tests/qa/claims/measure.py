"""How well `ref_check` tells right sentences from wrong ones, with the real NotebookLM.

    python tests/qa/claims/measure.py <paper>

<paper> is a scratch Git repository, linked to a test notebook, whose refs.bib holds the seven
public papers of claims.json under the keys used there. Every sentence becomes a line of a .tex
file. Nothing here runs in CI: it needs a signed-in account.
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

from leafgit.claim_check import WRONG, ClaimCheck

CLAIMS = json.loads((Path(__file__).parent / "claims.json").read_text(encoding="utf-8"))


def latex(row: dict[str, str]) -> str:
    """The sentence; one that follows on a citation comes on the line below that sentence."""
    text = row["text"]
    if row["style"] == "simple":
        text = f"{text.removesuffix('.')} [{row['key']}]."
    if before := row.get("after"):
        text = f"{before}\n{text}"
    text = re.sub(r" \[([^\[\]]*)\]", lambda m: f"~\\cite{{{m.group(1)}}}", text)
    return text.replace("%", "\\%")


def main() -> None:
    paper = Path(sys.argv[1]).resolve()
    source, at = "", {}
    for text in dict.fromkeys(latex(row) for row in CLAIMS):
        source += f"{text}\n\n"
        at[text] = source.count("\n") - 1  # the line of its last sentence
    (paper / "claims.tex").write_text(source, encoding="utf-8")
    check = ClaimCheck(paper, paper / "refs.bib")
    claims = check.claims(["claims.tex"])
    start = time.monotonic()
    for step in check.checking(claims):
        if step.status == "failed":
            sys.exit(step.detail)
    seconds = time.monotonic() - start
    found = {(f.line, f.citekey): f for f in check.report(claims).findings}
    caught = alarms = wrong = 0
    for row in CLAIMS:
        finding = found.get((at[latex(row)], row["key"]))
        verdict = finding.verdict if finding else "ok"
        # "own" is a result of the writers without a citation: no paper has to support it.
        is_wrong, says_wrong = row["truth"] not in ("ok", "own"), verdict in WRONG
        wrong += is_wrong
        caught += is_wrong and says_wrong
        alarms += says_wrong and not is_wrong
        if is_wrong != says_wrong:
            print(f"  {row['truth']} but {verdict}: [{row['key']}] {row['text']}")
            print(f"    {finding.note} | {finding.quote}" if finding else "")
    print(f"{len(CLAIMS)} citations in {seconds:.0f} s: {caught} of {wrong} wrong ones caught,")
    print(f"{alarms} of {len(CLAIMS) - wrong} right ones questioned")


if __name__ == "__main__":
    main()
