"""`lgit submit ...`: paper submission lifecycle and Revise Mode controls."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator

import typer
from rich.table import Table

from leafgit import advisor, pre_submit, presentation, submissions
from leafgit.console import Console
from leafgit.registry import ProjectConfig, ProjectNotFoundError, ProjectRegistry

submit_app = typer.Typer(
    help="Paper submission lifecycle: lock rounds, log decisions, and toggle Revise Mode.",
    no_args_is_help=True,
)
console = Console()
_PROJECT = typer.Option(None, "--project", "-p", help="Target project name.")

_DECISION_ALIASES: dict[str, str] = {
    "accept": "accepted",
    "accepted": "accepted",
    "reject": "rejected",
    "rejected": "rejected",
    "major": "major_revision",
    "major_revision": "major_revision",
    "minor": "minor_revision",
    "minor_revision": "minor_revision",
    "pending": "pending",
}


@contextlib.contextmanager
def _project(project: str | None) -> Iterator[ProjectConfig]:
    try:
        yield ProjectRegistry().get_project(project)
    except (submissions.SubmissionError, ProjectNotFoundError, OSError) as exc:
        console.print(f"Error: {exc}", style="red", markup=False, soft_wrap=True)
        raise typer.Exit(code=1) from exc


def _say(text: str) -> None:
    console.print(text, markup=False, highlight=False, soft_wrap=True)


@submit_app.command("status")
def status_cmd(project: str | None = _PROJECT) -> None:
    """Show the current submission lifecycle state, Revise Mode config, and history."""
    with _project(project) as proj:
        state = submissions.load_state(proj.path)
        _say(f"Status: {state.status}")
        del_flag = "on" if state.revise.show_deletions else "off"
        if state.revise.enabled:
            _say(
                f"Revise Mode: ON (baseline={state.revise.baseline_id}, "
                f"color={state.revise.color_hex}, deletions={del_flag})"
            )
        else:
            _say(f"Revise Mode: OFF (color={state.revise.color_hex}, deletions={del_flag})")
        if not state.history:
            _say("No locked submissions yet.")
            return
        table = Table(box=None, pad_edge=False)
        for col in ("ID", "ROUND", "VENUE", "TAG", "DECISION", "SUBMITTED"):
            table.add_column(col, overflow="fold")
        for rec in state.history:
            table.add_row(
                rec.id,
                f"R{rec.round}",
                rec.venue or "-",
                rec.tag,
                rec.decision.status,
                rec.submitted_at[:10],
            )
        console.print(table)


@submit_app.command("lock")
def lock_cmd(
    venue: str = typer.Argument("", help="Journal or conference name (e.g. 'IEEE TITS')."),
    round_num: int | None = typer.Option(None, "--round", "-r", help="Submission round number."),
    version_label: str = typer.Option("", "--version", "-v", help="Version label (e.g. v1.0)."),
    note: str = typer.Option("", "--note", "-m", help="Submission note."),
    auto_commit: bool = typer.Option(
        False, "--auto-commit", help="Commit open changes before locking the submission tag."
    ),
    publish_release: bool = typer.Option(
        False, "--release", help="Also publish a GitHub Release with source and Overleaf ZIPs."
    ),
    tag_name: str | None = typer.Option(
        None, "--tag", help="Custom submit-* tag name (defaults to submit-r<N>-<venue>-<ver>)."
    ),
    project: str | None = _PROJECT,
) -> None:
    """Lock the current paper state as an immutable `submit-*` annotated Git tag."""
    with _project(project) as proj:
        res = submissions.submit_paper(
            proj,
            venue=venue,
            round_num=round_num,
            version_label=version_label,
            note=note,
            auto_commit=auto_commit,
            publish_release=publish_release,
            tag_name=tag_name,
        )
        rec = res["record"]
        _say(f"Locked {rec['id']} as tag {rec['tag']} ({rec['commit_sha'][:8]}).")
        if res["push_error"]:
            _say(f"Tag created locally, push failed: {res['push_error']}")
        if res["release_url"]:
            _say(f"GitHub Release: {res['release_url']}")
        elif res["release_error"]:
            _say(f"Release skipped: {res['release_error']}")


@submit_app.command("decision")
def decision_cmd(
    decision: str = typer.Argument(
        ..., help="accept | reject | major | minor | pending (or full names)."
    ),
    submission_id: str | None = typer.Option(None, "--id", help="Submission ID (e.g. sub-001)."),
    note: str = typer.Option("", "--note", "-m", help="Reviewer/editor decision note."),
    revise: bool | None = typer.Option(
        None, "--revise/--no-revise", help="Whether to enter Revise Mode automatically."
    ),
    project: str | None = _PROJECT,
) -> None:
    """Log a peer-review decision for a locked submission."""
    normalized = _DECISION_ALIASES.get(decision.strip().lower(), decision.strip().lower())
    with _project(project) as proj:
        rec, state = submissions.log_decision(
            proj.path,
            decision=normalized,
            submission_id=submission_id,
            note=note,
            enter_revise_mode=revise,
        )
        _say(
            f"Logged {rec.decision.status} for {rec.id} ({rec.tag}). "
            f"Lifecycle status: {state.status}."
        )


@submit_app.command("revise")
def revise_cmd(
    on: bool | None = typer.Option(
        None, "--on/--off", help="Turn Revise Mode (colored PDF diff) ON or OFF."
    ),
    baseline: str | None = typer.Option(
        None, "--baseline", help="Locked submission ID to diff against (e.g. sub-001)."
    ),
    color: str | None = typer.Option(
        None, "--color", help="Highlight hex color (e.g. #1d4ed8 or #dc2626)."
    ),
    deletions: bool | None = typer.Option(
        None,
        "--deletions/--no-deletions",
        help="Show deleted text as red strikethrough instead of hiding it.",
    ),
    project: str | None = _PROJECT,
) -> None:
    """Configure Revise Mode (colored PDF diff against a locked submission)."""
    with _project(project) as proj:
        state = submissions.configure_revise_mode(
            proj.path,
            enabled=on,
            baseline_id=baseline,
            color_hex=color,
            show_deletions=deletions,
        )
        flag = "ON" if state.revise.enabled else "OFF"
        _say(
            f"Revise Mode: {flag} (baseline={state.revise.baseline_id or '-'}, "
            f"color={state.revise.color_hex}, "
            f"deletions={'on' if state.revise.show_deletions else 'off'})."
        )


@submit_app.command("check")
def check_cmd(
    double_blind: bool | None = typer.Option(
        None, "--double-blind/--single-blind", help="Scan for double-blind anonymity leaks."
    ),
    max_pages: int | None = typer.Option(None, "--max-pages", help="Maximum allowed PDF pages."),
    max_words: int | None = typer.Option(None, "--max-words", help="Maximum allowed words."),
    preset: str = typer.Option(
        "custom", "--preset", help="Preset: custom | ieee_conf | neurips | ieee_trans | thesis"
    ),
    project: str | None = _PROJECT,
) -> None:
    """Run optional advisory pre-submission journal checks (never blocks locking)."""
    with _project(project) as proj:
        report = pre_submit.run_pre_submit_check(
            proj.path,
            proj.main_tex,
            double_blind=double_blind,
            max_pages=max_pages,
            max_words=max_words,
            venue_preset=preset,
        )
        _say(
            f"Pre-Submit Check ({report.venue_preset}): "
            f"{report.pass_count} pass, {report.warn_count} warn, {report.fail_count} fail"
        )
        for item in report.items:
            _say(f"  [{item.status.upper()}] {item.title}: {item.detail}")


@submit_app.command("advisor-pack")
def advisor_pack_cmd(project: str | None = _PROJECT) -> None:
    """Build a single-file Advisor Review Pack ZIP (PDFs + summary)."""
    with _project(project) as proj:
        res = advisor.build_advisor_review_pack(proj.path, proj.main_tex, project_name=proj.name)
        _say(f"Advisor Review Pack written to {res['zip_path']} ({len(res['files'])} files).")


present_app = typer.Typer(
    help="Optional generator: Beamer slides and Academic posters in others/.",
    no_args_is_help=True,
)


@present_app.command("slides")
def present_slides_cmd(
    theme: str = typer.Option(
        "Madrid", "--theme", help="Beamer theme (Madrid/Boadilla/Singapore/metropolis)."
    ),
    aspect: str = typer.Option("169", "--aspect", help="Aspect ratio: 169 or 43."),
    no_compile: bool = typer.Option(
        False, "--no-compile", help="Write .tex without compiling PDF."
    ),
    project: str | None = _PROJECT,
) -> None:
    """Generate an optional Beamer slide deck from the active paper in others/presentation/."""
    with _project(project) as proj:
        res = presentation.generate_presentation(
            proj.path,
            proj.main_tex,
            kind="slides",
            theme=theme,
            aspect="43" if aspect == "43" else "169",
            compile_pdf=not no_compile,
        )
        _say(f"Slides written to {res['tex_path']} (compiled={res['compile_success']}).")


@present_app.command("poster")
def present_poster_cmd(
    no_compile: bool = typer.Option(
        False, "--no-compile", help="Write .tex without compiling PDF."
    ),
    project: str | None = _PROJECT,
) -> None:
    """Generate an optional A0 Academic Poster from the active paper in others/poster/."""
    with _project(project) as proj:
        res = presentation.generate_presentation(
            proj.path,
            proj.main_tex,
            kind="poster",
            compile_pdf=not no_compile,
        )
        _say(f"Poster written to {res['tex_path']} (compiled={res['compile_success']}).")
