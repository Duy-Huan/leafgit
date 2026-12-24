"""Take the pictures of README.md (GitHub and npm) from an invented paper in a sandbox.

    python qa/make_screenshots.py            # writes docs/screenshots/intro-*.png

No account and no paper of the author is used: the paper, its authors, the reviews and the chat
are made up here, and the agents are the fakes of tests/qa. Needs TeX Live, the `e2e` extra and an
emoji font (google-noto-color-emoji-fonts); without the font the icons are empty boxes.
"""

from __future__ import annotations

import argparse
import json
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

from playwright.sync_api import Page, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests" / "qa"))
from sandbox import git, make, make_paper  # noqa: E402

from leafgit.reviews_manager import ReviewsManager  # noqa: E402

MAIN = r"""\documentclass[conference]{IEEEtran}
\usepackage{amsmath,amssymb,booktabs,pgfplots}
\pgfplotsset{compat=1.18}
\title{Sparse Routing for Long-Document Transformers}
\author{\IEEEauthorblockN{Alex Rivera, Sam Okafor}
\IEEEauthorblockA{Example University}}
\begin{document}
\maketitle
\begin{abstract}
Attention over long documents is dominated by tokens that change little from layer to layer.
We route only the tokens that still carry new information and leave the others as they are.
On a synthetic benchmark the router keeps the accuracy of full attention with less than half
of its cost.
\end{abstract}
\input{sections/introduction}
\input{sections/method}
\input{sections/results}
\bibliographystyle{IEEEtran}
\bibliography{refs}
\end{document}
"""
INTRO = r"""\section{Introduction}
The Transformer~\cite{vaswani2017} compares every token with every other one. For a document of
$n$ tokens this costs $O(n^2)$ time and memory. Sparse patterns lower the cost: Longformer combines
a sliding window with a few global tokens~\cite{beltagy2020}, and BigBird adds random
links~\cite{zaheer2020}. Both fix the pattern before the text is seen.

We ask a different question: which tokens still need attention at a given layer? Our router
answers it for each token, so the pattern follows the document.
"""
METHOD = r"""\section{Method}
Let $h_i^{(\ell)}$ be the state of token $i$ at layer $\ell$. The router scores how much the last
layer changed it,
\begin{equation}
  s_i^{(\ell)} = \sigma\!\left( w^\top \bigl( h_i^{(\ell)} - h_i^{(\ell-1)} \bigr) \right),
  \label{eq:score}
\end{equation}
and only the $k$ tokens with the highest score enter the attention of layer $\ell + 1$. The other
tokens keep their state. With $k \ll n$ the cost of a layer falls to $O(kn)$.
"""
RESULTS = r"""\section{Results}
Fig.~\ref{fig:cost} shows accuracy against the share of routed tokens.
\begin{figure}[!h]
  \centering
  \begin{tikzpicture}
    \begin{axis}[width=\columnwidth,height=4.6cm,xlabel={Routed tokens (\%)},
      ylabel={Accuracy (\%)},grid=major,legend pos=south east,legend style={font=\scriptsize}]
      \addplot[thick,mark=*,teal] coordinates {(10,71)(20,79)(30,84)(40,87)(60,88)(100,88)};
      \addplot[thick,mark=square*,orange] coordinates {(10,62)(20,69)(30,75)(40,79)(60,84)(100,88)};
      \legend{Ours,Fixed window}
    \end{axis}
  \end{tikzpicture}
  \caption{Accuracy on the synthetic benchmark.}
  \label{fig:cost}
\end{figure}
"""
BIB = """@inproceedings{vaswani2017,
  title={Attention Is All You Need},
  author={Vaswani, Ashish and Shazeer, Noam and Parmar, Niki and others},
  booktitle={Advances in Neural Information Processing Systems},
  year={2017}
}
@article{beltagy2020,
  title={Longformer: The Long-Document Transformer},
  author={Beltagy, Iz and Peters, Matthew E. and Cohan, Arman},
  journal={arXiv preprint arXiv:2004.05150},
  year={2020}
}
@inproceedings{zaheer2020,
  title={Big Bird: Transformers for Longer Sequences},
  author={Zaheer, Manzil and Guruganesh, Guru and Dubey, Avinava and others},
  booktitle={Advances in Neural Information Processing Systems},
  year={2020}
}
"""
SKILLS = {
    "writing/house-style/SKILL.md": """---
name: house-style
description: How we write in this paper. Use it before you touch any section.
---

# House style

- One idea per paragraph, and the first sentence says it.
- Give the number, then what it means.
- "We" for what we did, the cited work's name for what others did.
- See `references/terms.md` for the words we use.
""",
    "writing/house-style/references/terms.md": "router, routed token, budget k\n",
    "writing/notation.md": "---\ndescription: Symbols of this paper\n---\n# Notation\n",
    "figures/plot-colours.md": "---\ndescription: Teal is ours, orange is not\n---\n# Plots\n",
}
REVIEW = """# Reviewer 1

1. The introduction claims that fixed patterns ignore the text, but BigBird is not compared.
2. Equation 1 uses sigma before it is defined.

# Reviewer 2

1. How sensitive are the results to the choice of k?
"""
READINGS = {
    "R1-C1": {
        "concern": "Our claim about fixed patterns needs BigBird beside it.",
        "severity": "Major",
        "action_type": "text_edit",
        "response_plan": "Say what a pattern chosen in advance cannot do, with BigBird as example.",
        "target_location": "sections/introduction.tex:L7-L8",
    },
    "R1-C2": {
        "concern": "The reader meets sigma without knowing what it is.",
        "severity": "Minor",
        "action_type": "text_edit",
        "response_plan": "Name the logistic function right after Equation 1.",
        "target_location": "sections/method.tex:L4-L5",
    },
    "R2-C1": {
        "concern": "Our budget k may be tuned to this benchmark.",
        "severity": "Major",
        "action_type": "experiment_needed",
        "response_plan": "Sweep k from 10% to 100% and add the curve to the results.",
        "target_location": "sections/results.tex:L2",
    },
}
NEW_INTRO = (
    "We ask a different question: which tokens still need attention at a given layer? Our router\n"
    "answers it for each token, so the pattern follows the document."
)
BETTER_INTRO = (
    "Which tokens still need attention at a given layer? Fixed patterns cannot say, because they\n"
    "are chosen before the text is seen. Our router decides it for each token and each layer, so\n"
    "the pattern follows the document."
)
REPLY = """I revised the last paragraph of the introduction for comment **1 of Reviewer 1**.

- It now says what a fixed pattern cannot do before it names our router.
- BigBird stays cited where its random links are described.

The change is in this chat's worktree. Look at the diff and merge it when you agree."""


class Site:
    def __init__(self, page: Page, url: str, out: Path) -> None:
        self.page, self.url, self.out = page, url, out

    def api(self, method: str, path: str, body: Any = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        head = {"Content-Type": "application/json"}
        with urlopen(Request(self.url + path, data, head, method=method), timeout=120) as reply:
            return json.load(reply)

    def shot(self, name: str, height: int = 860) -> None:
        self.page.wait_for_timeout(900)
        self.page.evaluate(
            "document.querySelectorAll('[data-toast], #toast').forEach(t => t.remove())"
        )
        self.page.screenshot(
            path=str(self.out / f"intro-{name}.png"),
            clip={"x": 0, "y": 0, "width": 1440, "height": height},
        )
        print(f"intro-{name}.png")

    def tab(self, name: str) -> None:
        self.page.evaluate("(t) => switchTab(t)", name)


def paper(base: Path) -> Path:
    files = {
        "main.tex": MAIN,
        "sections/introduction.tex": INTRO,
        "sections/method.tex": METHOD,
        "sections/results.tex": RESULTS,
        "refs.bib": BIB,
        **{f"skills/{name}": text for name, text in SKILLS.items()},
    }
    return make_paper(base / "papers" / "sparse-routing", files)


def pictures(site: Site, folder: Path) -> None:
    page = site.page
    page.click("#btnCompile")
    page.wait_for_function(
        "!document.body.innerText.includes('Compiling...') && "
        "[...document.querySelectorAll('canvas')].some(c => c.offsetParent && c.width > 300)",
        timeout=90_000,
    )
    page.wait_for_timeout(1500)
    page.evaluate("document.getElementById('pdfViewport').scrollTop = 0")
    page.click('#fileList >> text="sections"')
    page.click('#fileList button[data-file="sections/introduction.tex"]')
    site.shot("ide")

    made = site.api("POST", "/api/worktrees", {"name": "revise-intro"})
    wid = made.get("worktree_id") or made["worktree"]["worktree_id"]
    side = folder / ".leafgit" / "worktrees" / "revise-intro"
    intro = side / "sections" / "introduction.tex"
    intro.write_text(intro.read_text("utf-8").replace(NEW_INTRO, BETTER_INTRO), "utf-8")
    session = site.api(
        "POST",
        "/api/agent/sessions",
        {
            "agent_name": "claude",
            "model_name": "",
            "session_title": "Revise the introduction",
            "user_intent": "",
            "agent_response_summary": "",
        },
    )
    ask = "Answer comment 1 of Reviewer 1: say why a fixed pattern falls short."
    for role, text in (("user", ask), ("assistant", REPLY)):
        site.api(
            "POST",
            f"/api/agent/sessions/{session['id']}/messages",
            {"role": role, "content": text},
        )
    site.api("POST", "/api/reviews", {"name": "round_1.md", "content": REVIEW})
    site.api("POST", "/api/reviews/round_1.md/parse")
    page.reload()
    page.wait_for_timeout(2500)
    site.tab("agents")
    page.wait_for_timeout(800)
    page.click('text="Revise the introduction"')
    page.evaluate("attachSkillChip('house-style', 'once')")
    page.evaluate("document.getElementById('ptyDrawerPanel').classList.add('hidden')")
    site.shot("chat")

    site.tab("worktrees")
    page.wait_for_timeout(1200)
    page.evaluate("(w) => loadWorktreesTab(w)", wid)
    site.shot("merge")

    site.tab("skills")
    page.wait_for_timeout(800)
    page.evaluate("openSkillFile('skills/writing/house-style/SKILL.md')")
    page.wait_for_timeout(500)
    page.evaluate(
        "for (const f of ['writing/house-style', 'figures'])"
        " skillOpenFolders.add(`false:skills/${f}`); renderSkillTree()"
    )
    site.shot("skills")

    for ident, read in READINGS.items():
        ReviewsManager(folder).update_item("round_1.md", ident, **read)
    site.tab("reviews")
    site.shot("reviews", 620)
    site.tab("bib")
    site.shot("references", 740)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "screenshots")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="lgit-shots-") as tmp:
        base = Path(tmp)
        env = make(base)
        folder = paper(base)
        for words in (["add", "sparse-routing", str(folder)], ["use", "sparse-routing"]):
            cli = [sys.executable, "-m", "leafgit.cli", "project", *words]
            subprocess.run(cli, env=env, check=True, capture_output=True)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        run = ["uvicorn", "leafgit.web.app:app", "--port", str(port), "--log-level", "warning"]
        server = subprocess.Popen([sys.executable, "-m", *run], env=env, cwd=base)
        try:
            for _ in range(150):
                with socket.socket() as sock:
                    if sock.connect_ex(("127.0.0.1", port)) == 0:
                        break
                time.sleep(0.1)
            url = f"http://127.0.0.1:{port}"
            with sync_playwright() as p:
                browser = p.chromium.launch(args=["--no-sandbox"])
                page = browser.new_page(
                    viewport={"width": 1440, "height": 860}, device_scale_factor=1.5
                )
                page.goto(url)
                page.wait_for_timeout(2500)
                pictures(Site(page, url, args.out), folder)
                browser.close()
        finally:
            server.terminate()
            server.wait(timeout=20)
            subprocess.run(["tmux", "-L", "leafgit", "kill-server"], env=env, capture_output=True)
        print(git(folder, "status", "--short") or "paper clean")


if __name__ == "__main__":
    main()
