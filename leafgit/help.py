"""What each part of LeafGit does, `lgit help`, `/api/help` and the
Web UI's Help window show the same text."""

from __future__ import annotations

from pathlib import Path
from typing import Any

# name -> (what it does, when it is used). Names of skills match the folders and files they
# describe (tests/test_help.py).
AGENT_SKILLS: dict[str, tuple[str, str]] = {
    "paper-workflow-orchestrator": (
        "Runs the writing: loads the project context, follows five gated steps and calls the "
        "other skills in turn so sections do not drift apart.",
        "Before writing or restructuring the paper (e.g. 'write the Method section').",
    ),
    "academic-prose-guard": (
        "Keeps the prose academic: removes AI boilerplate and unsupported superlatives, checks "
        "abbreviations, the abstract and micro-typography.",
        "When writing or polishing text.",
    ),
    "fact-and-citation-lock": (
        "Locks every number to the project's data files, forbids invented citations and "
        "hard-coded numbering, enforces math typesetting.",
        "When the paper has numbers, result tables, citations or equations.",
    ),
    "latex-figure-craft": (
        "Journal-quality figures and tables: float placement, captions, booktabs, best-result "
        "marking, vector output, readable fonts.",
        "When creating or editing a figure, TikZ diagram, plot or table.",
    ),
    "critical-peer-reviewer": (
        "Acts as a strict Q1 journal reviewer: reads the compile log and PDF layout, blocks "
        "template hacking, repeats until no critical issue is left.",
        "Before calling the paper finished, before submission, or when you ask for a review.",
    ),
    "git-overleaf-release-guard": (
        "Safety checks before publishing: cleans build files, size limits, double-blind scan; "
        "refuses to push with conflicts or without a passed review.",
        "Before pushing or syncing to GitHub or Overleaf, and before submitting.",
    ),
    "leafgit-ask": (
        "Answers a question about the paper without changing any file.",
        "To only ask.",
    ),
}

PAPER_SKILLS: dict[str, tuple[str, str]] = {
    "ieee_conference": (
        "Rules for IEEE papers: two-column IEEEtran, abstract under 200 words, standalone TikZ "
        "figures.",
        "IEEE conference or journal papers.",
    ),
    "acm_sigconf": (
        "Rules for ACM sigconf: CCS concepts, keywords, limitations and ethics section.",
        "ACM submissions.",
    ),
    "thesis_monograph": (
        "Thesis structure: one file per chapter in chapters/, consistent notation, figures in "
        "images/.",
        "Theses and dissertations.",
    ),
    "tikz_diagram": (
        "Draws a TikZ diagram as its own file in images/, compiles it to PDF and includes it.",
        "For diagrams, architectures and flow charts.",
    ),
    "scoped_inline_edit": (
        "Changes only the selected lines; nothing outside them can change.",
        "When you use AI edit on a selection.",
    ),
    "leafgit_revise": (
        "Reads what the reviewers are worried about, asks you about the direction, revises the "
        "paper as a whole without inventing results, and writes the letter to the reviewers.",
        "When you have a review to answer.",
    ),
    "leafgit_remote": (
        "Attaches an agent session running in a terminal to LeafGit's chat tab.",
        "After typing /leafgit-remote.",
    ),
    "notebooklm_research": (
        "Asks the paper's NotebookLM notebook for sourced facts and checks citations; falls "
        "back to the local .bib and notes when NotebookLM is unavailable.",
        "Related work, baseline comparisons, answering reviewers.",
    ),
}

COMMANDS: dict[str, tuple[str, str]] = {
    "/leafgit-ask": ("Answers only, changes no file (/ask still works).", "In the chat."),
    "?": (
        "Attaches a reviewer's review item (for example ROUND_1_IEEE-C3) to the message: "
        "the agent reads it as it is when the turn starts.",
        "In the chat, at the start of the message or after a space.",
    ),
    "!": (
        "Attaches a revision ticket (for example REV-004) to the message: the agent reads it "
        "as it is when the turn starts and hands the fix in with leafgit_issue_submit_fix.",
        "In the chat, at the start of the message or after a space.",
    ),
    "/leafgit-remote": (
        "Lets LeafGit follow a Claude, agy or codex session you started elsewhere.",
        "In the agent's terminal.",
    ),
    "/remote-control": (
        "Claude Code's own command: drive the running session from claude.ai.",
        "Claude only.",
    ),
}


def _items(table: dict[str, tuple[str, str]]) -> list[dict[str, str]]:
    return [{"name": name, "does": does, "when": when} for name, (does, when) in table.items()]


def help_groups(repo: Path | None = None) -> list[dict[str, Any]]:
    """The Help window's groups; a paper's own skills are listed when a repo is given."""
    groups = [
        {"title": "Chat and terminal commands", "items": _items(COMMANDS)},
        {"title": "Agent skills (used while writing)", "items": _items(AGENT_SKILLS)},
        {"title": "Paper skills (the skills/ folder)", "items": _items(PAPER_SKILLS)},
    ]
    if repo is not None:
        from leafgit.skills_manager import SkillsManager

        own = [
            {"name": s["name"], "does": s["title"], "when": s["rel_path"]}
            for s in SkillsManager.at(repo).list_skills()
            if s["source"] == "repo" and s["name"] not in PAPER_SKILLS
        ]
        if own:
            groups.append({"title": "This paper's own skills", "items": own})
    return groups
