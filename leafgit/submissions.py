"""Paper submission lifecycle and Revise Mode state.

Per-repository state lives in `.agents/submissions.yaml`, tracked in Git so it syncs
with GitHub across machines while staying excluded from Overleaf (`.agents/` is ignored
by Overleaf sync). Every Submit & Lock creates an immutable annotated Git tag with the
`submit-` prefix via `leafgit.versions`.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, ValidationError

from leafgit import versions
from leafgit.compiler import ReviseDiffOptions
from leafgit.fsutil import atomic_write_text, one_writer, writing
from leafgit.git_ops import GitError, GitManager
from leafgit.github_repo import GitHubError
from leafgit.registry import ProjectConfig

STATE_REL_PATH = Path(".agents") / "submissions.yaml"
SUBMIT_TAG_PREFIX = "submit-"
DEFAULT_REVISE_COLOR = "#1d4ed8"

PRESET_COLORS: tuple[tuple[str, str], ...] = (
    ("#1d4ed8", "IEEE Blue"),
    ("#dc2626", "Journal Red"),
    ("#059669", "Emerald"),
    ("#7c3aed", "Violet"),
    ("#d97706", "Amber"),
    ("#0891b2", "Cyan"),
)

SubmissionStatus = Literal["draft", "submitted", "revising", "accepted", "rejected"]
DecisionKind = Literal["pending", "major_revision", "minor_revision", "accepted", "rejected"]

DECISION_KINDS: tuple[DecisionKind, ...] = (
    "pending",
    "major_revision",
    "minor_revision",
    "accepted",
    "rejected",
)

_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_SLUG_RE = re.compile(r"[^a-z0-9]+")
_VER_CLEAN_RE = re.compile(r"[^A-Za-z0-9._-]+")


class SubmissionError(ValueError):
    """Action refused for the paper's submission lifecycle; message is for the author."""


class SubmissionDecision(BaseModel):
    """Reviewer/editor outcome logged against a locked submission round."""

    status: DecisionKind = "pending"
    decided_at: str | None = None
    note: str = ""


class SubmissionRecord(BaseModel):
    """Immutable snapshot created when the author clicks Submit & Lock."""

    id: str
    venue: str = ""
    round: int = 1
    version_label: str = "v1.0"
    tag: str
    commit_sha: str
    submitted_at: str
    note: str = ""
    release_url: str = ""
    decision: SubmissionDecision = Field(default_factory=SubmissionDecision)


class ReviseConfig(BaseModel):
    """Revise Mode colored PDF diff settings for a paper repository."""

    enabled: bool = False
    baseline_id: str | None = None
    color_hex: str = DEFAULT_REVISE_COLOR
    show_deletions: bool = False


class SubmissionState(BaseModel):
    """Top-level lifecycle state stored in `.agents/submissions.yaml`."""

    status: SubmissionStatus = "draft"
    active_submission_id: str | None = None
    revise: ReviseConfig = Field(default_factory=ReviseConfig)
    history: list[SubmissionRecord] = Field(default_factory=list)


def _now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def normalize_color_hex(color: str) -> str:
    """Validate and normalize a `#RRGGBB` hex color string."""
    cleaned = color.strip()
    if not _COLOR_RE.fullmatch(cleaned):
        raise SubmissionError("Color must be a 6-digit hex code such as #1d4ed8.")
    return cleaned.lower()


def _slugify_venue(venue: str, max_len: int) -> str:
    slug = _SLUG_RE.sub("-", venue.lower()).strip("-")
    if len(slug) > max_len:
        slug = slug[:max_len].rstrip("-")
    return slug


def _clean_version_label(version_label: str, round_num: int) -> str:
    cleaned = _VER_CLEAN_RE.sub("-", version_label.strip()).strip(".-_")
    cleaned = re.sub(r"\.{2,}", ".", cleaned)
    if not cleaned:
        return f"v{round_num}.0"
    return cleaned[:16].rstrip(".")


def build_submission_tag(round_num: int, venue: str = "", version_label: str = "") -> str:
    """Build a `versions.NAME`-compatible tag with the enforced `submit-` prefix."""
    if round_num < 1:
        raise SubmissionError("Submission round must be 1 or greater.")
    ver = _clean_version_label(version_label, round_num)
    prefix = f"{SUBMIT_TAG_PREFIX}r{round_num}"
    # versions.NAME allows up to 60 characters total.
    budget = 60 - len(prefix) - len(ver) - 2
    slug = _slugify_venue(venue, max(0, budget))
    tag = f"{prefix}-{slug}-{ver}" if slug else f"{prefix}-{ver}"
    if not versions.NAME.fullmatch(tag) or ".." in tag or tag.endswith(".lock"):
        raise SubmissionError(f"Invalid submission tag generated: '{tag}'.")
    return tag


def state_path(repo: Path) -> Path:
    """Absolute path of `.agents/submissions.yaml` inside `repo`."""
    return repo.resolve() / STATE_REL_PATH


def load_state(repo: Path) -> SubmissionState:
    """Load the paper's submission state, returning a fresh draft state if absent."""
    path = state_path(repo)
    if not path.is_file():
        return SubmissionState()
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise SubmissionError(f"Cannot read {STATE_REL_PATH}: {exc}") from exc
    if raw is None:
        return SubmissionState()
    if not isinstance(raw, dict):
        raise SubmissionError(f"Invalid format in {STATE_REL_PATH}.")
    try:
        return SubmissionState.model_validate(raw)
    except ValidationError as exc:
        raise SubmissionError(f"Invalid submission state in {STATE_REL_PATH}: {exc}") from exc


def save_state(repo: Path, state: SubmissionState) -> Path:
    """Atomically write `.agents/submissions.yaml` inside `repo`."""
    path = state_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(state.model_dump(mode="json"), sort_keys=False, allow_unicode=True)
    atomic_write_text(path, text)
    return path


def _dirty_manuscript_files(git: GitManager) -> list[str]:
    st = git.status()
    untracked = [
        p for p in git._run(["ls-files", "--others", "--exclude-standard", "-z"]).split("\0") if p
    ]
    state_rel = STATE_REL_PATH.as_posix()
    return sorted({*st.modified, *st.staged, *untracked} - {state_rel})


def _find_record(state: SubmissionState, submission_id: str | None) -> SubmissionRecord:
    target_id = submission_id or state.active_submission_id
    if not target_id:
        raise SubmissionError("No locked submission found. Lock a submission first.")
    for rec in state.history:
        if rec.id == target_id:
            return rec
    raise SubmissionError(f"Submission '{target_id}' not found.")


def _commit_exists(git: GitManager, sha: str) -> bool:
    return git.run_raw(["cat-file", "-e", f"{sha}^{{commit}}"]).returncode == 0


def submit_paper(
    proj: ProjectConfig,
    *,
    venue: str = "",
    round_num: int | None = None,
    version_label: str = "",
    note: str = "",
    auto_commit: bool = False,
    publish_release: bool = False,
    tag_name: str | None = None,
) -> dict[str, Any]:
    """Lock the current paper state as an immutable `submit-*` annotated Git tag."""
    repo = proj.path.resolve()
    git = GitManager(repo)
    state = load_state(repo)

    dirty = _dirty_manuscript_files(git)
    if dirty and not auto_commit:
        preview = ", ".join(dirty[:5])
        suffix = f" (+{len(dirty) - 5} more)" if len(dirty) > 5 else ""
        raise SubmissionError(
            f"Working tree has uncommitted changes ({preview}{suffix}). "
            "Commit first or enable Commit & Lock."
        )

    resolved_round = (
        round_num
        if round_num is not None
        else (max(r.round for r in state.history) + 1 if state.history else 1)
    )
    if resolved_round < 1:
        raise SubmissionError("Submission round must be 1 or greater.")

    clean_venue = venue.strip()
    clean_ver = _clean_version_label(version_label, resolved_round)
    if tag_name is not None:
        tag = tag_name.strip()
        if not tag.startswith(SUBMIT_TAG_PREFIX):
            raise SubmissionError(f"Submission tag must start with '{SUBMIT_TAG_PREFIX}'.")
    else:
        tag = build_submission_tag(resolved_round, clean_venue, clean_ver)

    venue_or_name = clean_venue or proj.name
    title = f"[Submit R{resolved_round}] {venue_or_name}"
    tag_msg = f"{title} — {note.strip()}" if note.strip() else title

    try:
        created = versions.create(proj, tag, tag_msg)
    except (versions.VersionError, GitError) as exc:
        raise SubmissionError(str(exc)) from exc

    commit_sha = git._run(["rev-parse", f"refs/tags/{tag}^{{commit}}"]).strip()

    release_url = ""
    release_error = ""
    if publish_release:
        try:
            release_url = versions.release(proj, tag, title=title)
        except (versions.VersionError, GitHubError) as exc:
            release_error = str(exc)

    with writing(repo):  # the release above took its time
        state = load_state(repo)
        record = SubmissionRecord(
            id=f"sub-{len(state.history) + 1:03d}",
            venue=clean_venue,
            round=resolved_round,
            version_label=clean_ver,
            tag=tag,
            commit_sha=commit_sha,
            submitted_at=_now_iso(),
            note=note.strip(),
            release_url=release_url,
        )
        state.history.append(record)
        state.active_submission_id = record.id
        state.status = "submitted"
        state.revise.enabled = False
        state.revise.baseline_id = record.id
        save_state(repo, state)

    return {
        "record": record.model_dump(mode="json"),
        "state": state.model_dump(mode="json"),
        "pushed": created["pushed"],
        "push_error": created["error"],
        "release_url": release_url,
        "release_error": release_error,
        "tracked_pdfs": created["tracked_pdfs"],
    }


@one_writer(lambda repo, *_a, **_k: repo)
def log_decision(
    repo: Path,
    *,
    decision: str,
    submission_id: str | None = None,
    note: str = "",
    enter_revise_mode: bool | None = None,
) -> tuple[SubmissionRecord, SubmissionState]:
    """Record a reviewer/editor decision for a locked submission round."""
    if decision not in DECISION_KINDS:
        valid = ", ".join(DECISION_KINDS)
        raise SubmissionError(f"Unknown decision '{decision}'. Choose one of: {valid}.")
    kind: DecisionKind = decision  # type: ignore[assignment]
    state = load_state(repo)
    record = _find_record(state, submission_id)
    record.decision = SubmissionDecision(
        status=kind,
        decided_at=_now_iso(),
        note=note.strip(),
    )
    state.active_submission_id = record.id

    if kind == "accepted":
        state.status = "accepted"
        state.revise.enabled = False
    elif kind == "rejected":
        if enter_revise_mode is True:
            state.status = "revising"
            state.revise.enabled = True
            state.revise.baseline_id = record.id
        else:
            state.status = "rejected"
            state.revise.enabled = False
    elif kind in ("major_revision", "minor_revision"):
        if enter_revise_mode is False:
            state.status = "submitted"
            state.revise.enabled = False
        else:
            state.status = "revising"
            state.revise.enabled = True
            state.revise.baseline_id = record.id
    else:
        state.status = "submitted"
        state.revise.enabled = False

    save_state(repo, state)
    return record, state


@one_writer(lambda repo, *_a, **_k: repo)
def configure_revise_mode(
    repo: Path,
    *,
    enabled: bool | None = None,
    baseline_id: str | None = None,
    color_hex: str | None = None,
    show_deletions: bool | None = None,
) -> SubmissionState:
    """Update Revise Mode toggle, locked baseline selection, highlight color, or deletion style."""
    state = load_state(repo)
    if color_hex is not None:
        state.revise.color_hex = normalize_color_hex(color_hex)
    if show_deletions is not None:
        state.revise.show_deletions = show_deletions
    if baseline_id is not None:
        record = _find_record(state, baseline_id)
        state.revise.baseline_id = record.id

    if enabled is True:
        target = _find_record(state, state.revise.baseline_id or state.active_submission_id)
        git = GitManager(repo)
        if not _commit_exists(git, target.commit_sha):
            raise SubmissionError(
                f"Baseline commit {target.commit_sha[:8]} for '{target.tag}' is missing in Git."
            )
        state.revise.baseline_id = target.id
        state.revise.enabled = True
        state.status = "revising"
    elif enabled is False:
        state.revise.enabled = False
        if state.status == "revising":
            active = next((r for r in state.history if r.id == state.active_submission_id), None)
            if active is None:
                state.status = "draft"
            elif active.decision.status == "accepted":
                state.status = "accepted"
            elif active.decision.status == "rejected":
                state.status = "rejected"
            else:
                state.status = "submitted"

    save_state(repo, state)
    return state


def revise_diff_options(repo: Path, *, force: bool = False) -> ReviseDiffOptions | None:
    """Return ReviseDiffOptions when Revise Mode is ON (or when `force=True` with a baseline)."""
    state = load_state(repo)
    if not force and not state.revise.enabled:
        return None
    target_id = state.revise.baseline_id or state.active_submission_id
    for rec in state.history:
        if rec.id == target_id:
            return ReviseDiffOptions(
                baseline_sha=rec.commit_sha,
                color_hex=state.revise.color_hex,
                show_deletions=state.revise.show_deletions,
            )
    if force:
        raise SubmissionError("No locked submission baseline found for Revise Mode.")
    return None
