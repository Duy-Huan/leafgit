"""Skill auto: LeafGit picks the skills of a chat message itself.

It looks at two things, the request and the state of the paper, and asks no model: the choice
costs no tokens, is the same every time, and says why. Off until the author turns it on
(the switch under the chat box, or `lgit skills auto on`). It only adds instructions: what the
agent may do does not change.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from leafgit.skills_manager import THESIS_SKILL, SkillsManager, suggest_skills

MAX_AUTO = 3  # more would bury the request under instructions
MAX_AUTO_LOCAL = 2  # a local model has less room
_HEAD, _TAIL = 500, 300  # a pasted passage is not the request: it stands at the start or the end

_THESIS_CLASS = re.compile(
    r"(?m)^[^%\n]*\\documentclass(?:\[[^\]]*\])?\{(?:report|book|memoir|scrbook|scrreprt)\}"
)
_ACM_CLASS = re.compile(r"(?m)^[^%\n]*\\documentclass(?:\[[^\]]*\])?\{acmart\}")
_ATTACHED = re.compile(r'@"?\.paper_materials/chat_attachments/\S+')
_CODE = re.compile(r"```.*?(?:```|\Z)", re.DOTALL)

ACADEMIC = "ieee-academic-style"
PROTOCOL = "notebooklm-query-protocol"


@dataclass(frozen=True)
class Rule:
    """What a request is about, in words, and the skills for it in a paper and in a thesis."""

    words: str
    paper: tuple[str, ...] = ()
    thesis: tuple[str, ...] = ()
    reads: tuple[str, ...] = ()  # for a question that changes nothing


_PAPERS = (
    r"(?:bài(?: báo| viết)?|bản thảo|luận (?:án|văn)|chương|paper|draft|manuscript|thesis|chapter)"
)
_MAKE = r"(?:viết|sửa|rút gọn|chỉnh|dịch|cải thiện|trau chuốt|hoàn thiện|phần|mục|bản|đoạn)"

# From the most telling to the most general: the first ones that match fill the places.
RULES: tuple[Rule, ...] = (
    Rule(
        r"bảo vệ (?:luận|đề tài|thử)|buổi bảo vệ|hội đồng|viva|(?:thesis|phd|my) defen[cs]e",
        thesis=("thesis-viva-defense-prep",),
        reads=("thesis-viva-defense-prep",),
    ),
    Rule(
        r"(?:đóng|close|closing|resolve)(?: \S+){0,3} (?:góp ý|nhận xét|comments?|review items?)",
        ("revision-closing-check",),
        ("revision-closing-check",),
    ),
    Rule(
        r"thư (?:phản hồi|trả lời|gửi (?:reviewer|phản biện|biên tập))|(?:response|rebuttal) letter"
        r"|rebuttal|letter to the (?:reviewers?|editor)",
        ("revision-response-letter", "leafgit_revise"),
        ("revision-response-letter", "leafgit_revise"),
    ),
    Rule(
        rf"(?:tự |thử )?(?:đánh giá|review|phản biện|chấm)(?: \S+){{0,3}} {_PAPERS}|self-?review"
        r"|đóng vai (?:reviewer|phản biện|giám khảo)",
        ("self-review-orchestrator",),
        ("thesis-coherence-audit", "self-review-orchestrator"),
    ),
    Rule(
        r"reviewers?|phản biện|decision letter|(?:major|minor) revision|associate editor"
        r"|review-?matrix",
        ("leafgit_revise", "revision-manuscript"),
        ("leafgit_revise", "revision-manuscript"),
        reads=("leafgit_revise",),
    ),
    Rule(
        r"(?:bài báo|papers?|publications?)(?: \S+){0,8} (?:thành|vào|sang|into)(?: \S+){0,3}"
        r" (?:chương|luận án|luận văn|chapters?|thesis)",
        thesis=("thesis-paper-compilation", "thesis-method-expansion"),
    ),
    Rule(
        r"câu hỏi nghiên cứu|research questions?|đề cương|dàn ý|outline"
        r"|cấu trúc (?:luận án|luận văn|bài báo|các chương)",
        ("orchestra_outline_graph",),
        ("thesis-blueprint-and-rq",),
    ),
    Rule(
        r"mạch lạc|nhất quán|coheren(?:t|ce)|consisten(?:t|cy)|đọc (?:lại )?toàn bộ"
        r"|toàn bộ (?:luận án|luận văn|bài)",
        ("self-review-clarity-and-framing",),
        ("thesis-coherence-audit", "thesis-global-state-sync"),
    ),
    Rule(
        r"related works?|literature(?: review)?|tổng quan (?:tài liệu|nghiên cứu|lý thuyết)"
        r"|(?:công trình|nghiên cứu) liên quan|tình hình nghiên cứu|cơ sở lý thuyết"
        r"|khoảng trống nghiên cứu|research gap|prior (?:art|work)|background chapter",
        ("ieee-literature-synthesis", PROTOCOL, "notebooklm-grounded-synthesis"),
        ("thesis-lit-review-matrix", PROTOCOL),
        reads=(PROTOCOL,),
    ),
    Rule(
        rf"{_MAKE} tóm tắt|tóm tắt (?:của )?(?:bài báo|luận án|luận văn)|abstract|index terms",
        ("ieee-abstract-craft",),
        ("thesis-intro-and-conclusion",),
    ),
    Rule(
        r"sơ đồ|lưu đồ|tikz|diagrams?|flow ?charts?|vẽ (?:lại )?(?:hình|kiến trúc|pipeline)"
        r"|hình vẽ|architecture figure",
        ("ieee-tikz-design-system", "ieee-tikz-architecture-layout", "ieee-tikz-visual-qa"),
        ("ieee-tikz-design-system", "ieee-tikz-architecture-layout"),
    ),
    Rule(
        r"biểu đồ|đồ thị|pgfplots|plots?|(?:bar|line) (?:chart|graph)s?|charts?",
        ("ieee-pgfplots-scientific-charts", "ieee-tikz-design-system"),
        ("ieee-pgfplots-scientific-charts", "ieee-tikz-design-system"),
    ),
    Rule(
        r"(?:kẻ|tạo|sửa|thêm|làm|vẽ|chỉnh|lập|trình bày)(?: lại)?(?: cái| một| các)? bảng"
        r"|bảng (?:số liệu|kết quả|so sánh|\d+)|tables?|booktabs|tabular",
        ("ieee-table-architecture", "ieee-scientific-data-representation"),
        ("ieee-table-architecture", "thesis-typesetting-layout"),
    ),
    Rule(
        r"ký hiệu|kí hiệu|notation|thuật ngữ|terminology|từ viết tắt|danh mục viết tắt"
        r"|abbreviations?|acronyms?",
        ("ieee-math-notation",),
        ("thesis-global-state-sync", "ieee-math-notation"),
    ),
    Rule(
        r"\.bib|bibtex|refs\.bib|danh mục (?:tài liệu )?tham khảo|bibliography"
        r"|tài liệu tham khảo",
        ("ieee-bibtex-hygiene",),
        ("ieee-bibtex-hygiene",),
    ),
    Rule(
        r"trích dẫn|citations?|cited?|đạo văn|plagiarism|fact-?check"
        r"|(?:kiểm tra|đối chiếu)(?: \S+){0,3} nguồn",
        ("notebooklm-claim-verifier",),
        ("notebooklm-claim-verifier",),
        reads=("notebooklm-claim-verifier",),
    ),
    Rule(
        r"tham chiếu|cross-?references?|\\(?:eq)?ref|\?\?|nhãn hình|labels?",
        ("ieee-latex-typesetting-qa",),
        ("thesis-cross-ref-verifier",),
    ),
    Rule(
        r"overfull|underfull|lỗi (?:latex|biên dịch|compile)|biên dịch|compile errors?|dàn trang"
        r"|canh lề|căn lề|tràn lề|typesetting|page layout|vỡ (?:trang|layout)",
        ("ieee-latex-typesetting-qa",),
        ("thesis-typesetting-layout",),
    ),
    Rule(
        r"thí nghiệm|thực nghiệm|experiments?|ablation|baselines?|kết quả|results?"
        r"|evaluation|thảo luận|discussion",
        ("ieee-experiment-analysis", "ieee-scientific-data-representation"),
        ("thesis-method-expansion", "ieee-experiment-analysis"),
    ),
    Rule(
        r"phương pháp|methods?|methodology|thuật toán|algorithms?|pseudocode|mã giả|công thức"
        r"|phương trình|equations?|chứng minh|proofs?|derivations?|độ phức tạp",
        ("ieee-math-notation", ACADEMIC),
        ("thesis-method-expansion", "ieee-math-notation"),
    ),
    Rule(
        r"(?:phần|mục|chương|viết|sửa|đoạn) (?:mở đầu|mở bài|giới thiệu|tổng quan|kết luận)"
        r"|mở đầu|introduction|conclusions?|kết luận|đóng góp|contributions?|hướng phát triển"
        r"|future work",
        (ACADEMIC,),
        ("thesis-intro-and-conclusion",),
    ),
    Rule(
        r"văn phong|hành văn|trau chuốt|chau chuốt|diễn đạt|câu văn|ngữ pháp|lủng củng|polish"
        r"|proofread(?:ing)?|grammar|wording|rewrite|rephrase|paraphrase|viết lại|tự nhiên hơn"
        r"|academic style",
        (ACADEMIC,),
        (THESIS_SKILL, ACADEMIC),
    ),
)

_WORK = re.compile(
    r"viết|sửa|vẽ|tạo|thêm|làm|chỉnh|kiểm tra|rà soát|soát|đánh giá|dịch|rút gọn|mở rộng|bổ sung"
    r"|cải thiện|trả lời|soạn|chuyển|gộp|xoá|xóa|lập|kẻ|đóng|trau chuốt|hoàn thiện|chuẩn bị"
    r"|write|draft|fix|add|draw|make|create|rewrite|polish|check|verify|revise|improve|expand"
    r"|shorten|edit|update|answer|prepare|convert|turn|close|review|proofread"
)
_QUESTION = re.compile(
    r"là gì|bao nhiêu|mấy|tại sao|vì sao|thế nào|ở đâu|khi nào|what|why|how|where|when|which|who"
)
_GO_ON = re.compile(r"tiếp tục|làm tiếp|viết tiếp|tiếp đi|continue|go on|next step|bước tiếp theo")
_WHOLE_PAPER = re.compile(
    r"(?:viết|soạn|draft|write)(?: \S+){0,3} (?:bài báo|bản thảo|full paper|paper|manuscript)"
    r"|(?:cả|toàn bộ) bài(?: báo)?"
)
_WRITES = re.compile(
    r"viết|soạn|bổ sung|mở rộng|rút gọn|draft|write|rewrite|expand|shorten|revise|cải thiện|improve"
)
_FEEDBACK = re.compile(r"góp ý|nhận xét|comments?|feedback")


def _plain(text: str) -> str:
    """Without Vietnamese accents: "viet phan mo dau" is typed by hurried people."""
    text = unicodedata.normalize("NFD", text.replace("đ", "d").replace("Đ", "D"))
    return "".join(c for c in text if not unicodedata.combining(c))


@dataclass(frozen=True)
class _Request:
    text: str
    plain: bool

    def find(self, words: str | re.Pattern[str]) -> str:
        """The first words of the request that match, whole words only, or ""."""
        pattern = words if isinstance(words, str) else words.pattern
        if self.plain:
            pattern = _plain(pattern)
        found = re.search(rf"(?<![\w\\])(?:{pattern})(?!\w)", self.text)
        return found[0] if found else ""


def _read(prompt: str) -> _Request:
    text = _CODE.sub(" ", _ATTACHED.sub(" ", unicodedata.normalize("NFC", prompt)))
    if len(text) > _HEAD + _TAIL:
        text = f"{text[:_HEAD]} … {text[-_TAIL:]}"
    text = " ".join(text.replace("_", " ").lower().split())
    return _Request(text, plain=text == _plain(text))


def paper_status(
    repo: Path, main_tex: str = "main.tex", workspace: Path | None = None
) -> dict[str, Any]:
    """What the choice depends on: kind of paper, PaperOrchestra stage, reviews to answer."""
    from leafgit.orchestra import PaperOrchestra
    from leafgit.reviews_manager import ReviewsManager

    root = workspace or repo
    try:
        source = (root / main_tex).read_text(encoding="utf-8", errors="replace")
    except OSError:
        source = ""
    thesis = (root / "chapters").is_dir() or bool(_THESIS_CLASS.search(source))
    kind = "thesis" if thesis else "acm" if _ACM_CLASS.search(source) else "paper"
    return {
        "kind": kind,
        "stage": PaperOrchestra(repo).status().current_stage,
        "reviews": bool(ReviewsManager(repo).list_reviews()),
    }


def _own_skills(manager: SkillsManager, ask: _Request) -> list[tuple[str, str]]:
    """The paper's own skills whose whole name stands in the request."""
    said = set(re.findall(r"\w+", _plain(ask.text)))
    found = []
    for skill in manager.repo_skills().values():
        name = skill.id.rsplit("/", 1)[-1]
        words = [w for w in re.split(r"[\W_]+", _plain(name.lower())) if w]
        if words and max(map(len, words)) >= 4 and said.issuperset(words):
            found.append((skill.id, f"“{name}”, a skill of this paper"))
    return found


def pick(
    manager: SkillsManager,
    prompt: str,
    status: dict[str, Any],
    *,
    worktree: str = "",
    attached: list[str] | None = None,
    review_attached: bool = False,
    local: bool = False,
) -> list[dict[str, str]]:
    """The skills for one message as ``{"id", "reason"}``, the most fitting first.

    `attached` are those the author picked: they come first, and LeafGit only fills up.
    A question that changes nothing gets a skill only where reading needs one too.
    """
    ask = _read(prompt)
    thesis = status["kind"] == "thesis"
    question = ask.text.startswith(("/leafgit-ask", "/ask")) or (
        ("?" in ask.text or bool(ask.find(_QUESTION))) and not ask.find(_WORK)
    )
    if ask.text.startswith("/") and not ask.text.startswith(("/leafgit-", "/ask", "/fix")):
        return []  # a command or a skill of the agent's own
    place = " in a thesis" if thesis else ""
    found: list[tuple[str, str]] = _own_skills(manager, ask)
    if review_attached:
        found += [("leafgit_revise", "a review item is attached")]
    first: list[tuple[str, str]] = []
    more: list[tuple[str, str]] = []
    rest = ask
    for rule in RULES:
        skills = rule.thesis if thesis else rule.paper
        if question and skills:
            skills = rule.reads
        if skills and (said := rest.find(rule.words)):
            # "Play the reviewer" is about one thing: a later rule does not read "reviewer" again.
            rest = _Request(rest.text.replace(said, " · "), rest.plain)
            reasons = [(name, f"“{said}”{place}") for name in skills]
            first.append(reasons[0])
            more += reasons[1:]
    found += first + more  # every subject gets a place before one of them gets two
    if not question:
        if status["reviews"] and (said := ask.find(_FEEDBACK)):
            found.append(("leafgit_revise", f"“{said}”, and the paper has reviews"))
        stage = str(status["stage"])
        if ask.find(_GO_ON):
            names = suggest_skills(stage, worktree, thesis=thesis)
            found += [(name, f"goes on; stage: {stage}") for name in names]
        if not thesis and ask.find(_WHOLE_PAPER):
            found.insert(0, ("leafgit-paper-workflow", "the whole paper"))
        if ask.find(_WRITES):
            if thesis:  # which paper rules do not hold in a thesis
                found.insert(min(1, len(found)), (THESIS_SKILL, "writing in a thesis"))
            else:
                found.append((ACADEMIC, "writing"))
            if status["kind"] == "acm":
                found.insert(min(2, len(found)), ("acm_sigconf", "the paper uses acmart"))
    taken = set(attached or [])
    room = (MAX_AUTO_LOCAL if local else MAX_AUTO) - len(taken)
    chosen: dict[str, str] = {}
    for name, reason in found:
        if len(chosen) >= room:
            break
        if name not in taken:
            chosen.setdefault(name, reason)
    return [{"id": name, "reason": reason} for name, reason in chosen.items()]


def auto_skills(
    manager: SkillsManager,
    prompt: str,
    main_tex: str,
    *,
    worktree: str = "",
    attached: list[str] | None = None,
    review_attached: bool = False,
    provider: str = "",
) -> list[dict[str, str]]:
    """`pick` for the paper as it is now, seen from the worktree the message works in."""
    return pick(
        manager,
        prompt,
        paper_status(manager.repo_path, main_tex, manager.workspace),
        worktree=worktree,
        attached=attached,
        review_attached=review_attached,
        local=provider.strip().lower() == "ollama",
    )
