"""Advisor Collaboration: import PDF annotations into Revision Matrix & export Review Pack."""

from __future__ import annotations

import io
import subprocess
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pypdf import PdfReader
from pypdf.errors import FileNotDecryptedError

from leafgit import submissions
from leafgit.compiler import pdf_path_for, revise_pdf_path_for
from leafgit.git_ops import PLAIN_NAMES
from leafgit.refs import main_checkout
from leafgit.reviews_manager import ReviewsManager

MAX_ADVISOR_PDF_BYTES = 50 * 1024 * 1024  # 50 MB


def extract_pdf_comments(pdf_bytes: bytes) -> list[dict[str, Any]]:
    """Extract sticky-note, highlight, and free-text annotations from an annotated PDF."""
    if not pdf_bytes:
        raise ValueError("PDF file is empty.")
    if len(pdf_bytes) > MAX_ADVISOR_PDF_BYTES:
        raise ValueError("PDF exceeds the 50 MB limit.")
    try:
        pages = list(PdfReader(io.BytesIO(pdf_bytes)).pages)
    except FileNotDecryptedError as exc:
        raise ValueError("The PDF is protected by a password.") from exc
    except Exception as exc:
        raise ValueError(f"Invalid PDF file: {exc}") from exc

    comments: list[dict[str, Any]] = []
    for page_idx, page in enumerate(pages, start=1):
        annots = page.get("/Annots")
        if not annots:
            continue
        for ref in annots:
            obj = ref.get_object()
            raw_text = str(obj.get("/Contents") or "").strip()
            if not raw_text:
                continue
            subtype = str(obj.get("/Subtype") or "/Note").lstrip("/")
            author = str(obj.get("/T") or "Advisor").strip() or "Advisor"
            comments.append(
                {
                    "page": page_idx,
                    "subtype": subtype,
                    "author": author,
                    "content": " ".join(raw_text.splitlines()),
                }
            )
    return comments


def import_advisor_pdf_comments(
    project_dir: Path,
    pdf_bytes: bytes,
    filename: str = "advisor_comments.pdf",
) -> dict[str, Any]:
    """Import annotations from an advisor's PDF into `.paper_materials/reviews/` + Matrix."""
    comments = extract_pdf_comments(pdf_bytes)
    if not comments:
        raise ValueError("No text annotations or comments found in this PDF.")

    stem = Path(filename).stem or "advisor_comments"
    safe_stem = "".join(c if c.isalnum() or c in "._-" else "_" for c in stem)
    review_name = f"{safe_stem}_pdf_comments.md"

    lines = [
        f"# Advisor PDF Comments ({Path(filename).name})",
        "",
        f"Imported {len(comments)} annotation(s) on {datetime.now(UTC).strftime('%Y-%m-%d')}.",
        "",
    ]
    for idx, c in enumerate(comments, start=1):
        lines.append(f"{idx}. [Page {c['page']} · {c['author']} · {c['subtype']}] {c['content']}")
    md_content = "\n".join(lines) + "\n"

    rm = ReviewsManager(project_dir)
    saved = rm.save_review(review_name, md_content)
    parsed = rm.parse_review_markdown(saved["name"])
    return {
        "review_file": saved["name"],
        "rel_path": saved["rel_path"],
        "comment_count": len(comments),
        "comments": comments,
        "rows": parsed["rows"],
    }


def advisor_pack_zip_path(project_dir: Path, project_name: str = "") -> Path:
    root = project_dir.resolve()
    name = project_name or root.name
    return root / "others" / "review_packs" / f"{name}_advisor_pack.zip"


def build_advisor_review_pack(
    project_dir: Path,
    main_tex: str = "main.tex",
    *,
    project_name: str = "",
) -> dict[str, Any]:
    """Bundle Clean PDF, Revise Colored PDF (if any), Response PDF (if any), and Summary ZIP."""
    root = project_dir.resolve()
    name = project_name or root.name
    main = main_checkout(root)  # a worktree has neither the submissions nor the reviews
    state = submissions.load_state(main)

    clean_pdf = pdf_path_for(root, main_tex)
    revise_pdf = revise_pdf_path_for(root, main_tex)
    rebuttal_pdf = ReviewsManager(main).rebuttal_pdf_path()

    # Collect changed files since active submission baseline (or recent commit)
    baseline_sha = ""
    active_id = state.revise.baseline_id or state.active_submission_id
    rec = next((r for r in state.history if r.id == active_id), None)
    if rec is not None:
        baseline_sha = rec.commit_sha
    diff_args = ["git", "--no-optional-locks", *PLAIN_NAMES, "-C", str(root), "diff", "--name-only"]
    if baseline_sha:
        diff_args.append(baseline_sha)
    diff_proc = subprocess.run(
        diff_args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        check=False,
    )
    changed_files = [ln.strip() for ln in diff_proc.stdout.splitlines() if ln.strip()]

    included: list[str] = ["SUMMARY_FOR_ADVISOR.md"]
    attachments: list[tuple[Path, str]] = []
    if clean_pdf.is_file():
        attachments.append((clean_pdf, f"{name}_clean.pdf"))
        included.append(f"{name}_clean.pdf")
    if revise_pdf.is_file():
        attachments.append((revise_pdf, f"{name}_revised_colored.pdf"))
        included.append(f"{name}_revised_colored.pdf")
    if rebuttal_pdf.is_file():
        attachments.append((rebuttal_pdf, f"{name}_Response_to_Reviewers.pdf"))
        included.append(f"{name}_Response_to_Reviewers.pdf")

    summary_lines = [
        f"# Advisor Review Pack — {name}",
        "",
        f"- **Generated:** {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')}",
        f"- **Lifecycle Status:** {state.status}",
        f"- **Included Files:** {', '.join(included)}",
        "",
        "## Modified Files",
        "",
        *(
            [f"- `{f}`" for f in changed_files[:30]]
            if changed_files
            else ["- No uncommitted/diff changes detected since baseline."]
        ),
        "",
    ]

    out_zip = advisor_pack_zip_path(root, name)
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("SUMMARY_FOR_ADVISOR.md", "\n".join(summary_lines))
        for src, arcname in attachments:
            zf.write(src, arcname=arcname)

    return {
        "zip_path": out_zip.relative_to(root).as_posix(),
        "files": included,
        "size_bytes": out_zip.stat().st_size,
    }
