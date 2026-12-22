"""Multi-round reviewer feedback & Point-by-Point Revision Matrix manager."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from leafgit.fsutil import atomic_write_text
from leafgit.materials import MATERIALS_DIR_NAME
from leafgit.revision_guard import log_signature, new_logs

REVIEWS_SUBDIR = "reviews"
VALID_SEVERITIES = {"Major", "Minor"}
GENERATED_REBUTTAL_MD = "rebuttal_response.md"
_REVIEW_ITEM_RE = re.compile(r"^\s*(?:\d+[.)]|[-*+]|Comment\s+\d+:|Weakness\s+\d+:)\s+(.+)$")


def _escape_md_cell(value: str) -> str:
    return value.replace("\r\n", " ").replace("\n", " ").replace("\r", " ").replace("|", "\\|")


def _escape_latex_meta(value: str) -> str:
    return (
        value.replace("\\", "\\textbackslash{}")
        .replace("_", "\\_")
        .replace("%", "\\%")
        .replace("#", "\\#")
        .replace("&", "\\&")
    )


def _text_to_latex(value: str) -> str:
    """Typeset prose written in Markdown: escape specials and curl quotes, leaving math alone."""
    parts = re.split(r"(\$[^$]*\$)", value)
    for idx in range(0, len(parts), 2):
        prose = re.sub(r"(?<!\\)([%#&_])", r"\\\1", parts[idx])
        parts[idx] = re.sub(r'"([^"]*)"', r"``\1''", prose)
    return "".join(parts)


# Notes to the author, generated while triaging: they are not answers to a reviewer.
_PLAN_EXPERIMENT = "Verify experimental logs in .paper_materials/02_experimental_logs/ first."
_PLAN_EDIT = "Locate exact LaTeX span and apply hard-locked scoped edit."
_NO_RESPONSE = "[Response not written yet]"


class ReviewsManager:
    """Manages .paper_materials/reviews/ (Stanford / IEEE / Scopus reviews & matrices)."""

    def __init__(self, repo_path: Path) -> None:
        self.repo_path = repo_path.resolve()
        self.reviews_dir = self.repo_path / MATERIALS_DIR_NAME / REVIEWS_SUBDIR

    def _safe_review_path(self, review_file: str) -> Path:
        clean = review_file.strip()
        if (
            not clean
            or clean in {".", ".."}
            or "/" in clean
            or "\\" in clean
            or ".." in clean
            or "\x00" in clean
        ):
            raise ValueError(f"Unsafe review filename: {review_file}")
        target = self.reviews_dir / clean
        if not target.resolve().is_relative_to(self.reviews_dir.resolve()):
            raise ValueError(f"Unsafe review filename: {review_file}")
        return target

    def review_exists(self, review_file: str) -> bool:
        return self._safe_review_path(review_file).is_file()

    def _matrix_path(self, review_file: str) -> Path:
        p = self._safe_review_path(review_file)
        return self.reviews_dir / f"{p.stem}_matrix.json"

    def save_review(self, review_file: str, content: str) -> dict[str, Any]:
        """Store a reviewer feedback file (e.g. round_1_stanford.md, round_2_ieee_tgrs.md)."""
        clean = review_file.strip()
        if clean and not Path(clean).suffix:
            review_file = f"{clean}.md"  # without an extension it would never be listed
        target = self._safe_review_path(review_file)
        atomic_write_text(target, content)
        return {
            "name": target.name,
            "rel_path": target.relative_to(self.repo_path).as_posix(),
            "size": target.stat().st_size,
        }

    def list_reviews(self) -> list[dict[str, Any]]:
        """List all stored review rounds and whether each has a saved Revision Matrix."""
        if not self.reviews_dir.exists():
            return []
        items: list[dict[str, Any]] = []
        reviews_root = self.reviews_dir.resolve()
        for path in sorted(self.reviews_dir.iterdir()):
            # The CLI and the web upload accept plain text reviews as well as Markdown.
            if path.suffix.lower() not in {".md", ".txt"}:
                continue
            if path.name == GENERATED_REBUTTAL_MD or not path.resolve().is_relative_to(
                reviews_root
            ):
                continue
            mpath = self._matrix_path(path.name)
            items.append(
                {
                    "name": path.name,
                    "rel_path": path.relative_to(self.repo_path).as_posix(),
                    "size": path.stat().st_size,
                    "has_matrix": mpath.exists(),
                }
            )
        return items

    def get_matrix(self, review_file: str) -> list[dict[str, str]]:
        """Return saved Point-by-Point Revision Matrix rows for review_file."""
        mpath = self._matrix_path(review_file)
        if not mpath.exists():
            return []
        try:
            data = json.loads(mpath.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError, UnicodeDecodeError):
            return []
        if not isinstance(data, dict):
            return []
        rows = data.get("rows", [])
        if not isinstance(rows, list):
            return []
        found = [r for r in rows if isinstance(r, dict)]
        if self._refresh_experiments(found):
            data["rows"] = found
            data["markdown_table"] = self._format_markdown_table(found)
            atomic_write_text(mpath, json.dumps(data, indent=2))
        return found

    def _refresh_experiments(self, rows: list[dict[str, str]]) -> bool:
        """Move items out of Needs Exp once a new log arrives; True if any row changed."""
        changed = False
        for row in rows:
            if row.get("status") != "needs_experiment":
                continue
            if "experiment_baseline" not in row:  # A matrix saved before 1.29.
                row["experiment_baseline"] = "\n".join(log_signature(self.repo_path))
                changed = True
                continue
            arrived = new_logs(self.repo_path, row["experiment_baseline"])
            if arrived:
                row["status"] = "pending"
                row["experiment_evidence"] = f"New log(s): {', '.join(arrived)}"
                changed = True
        return changed

    def _format_markdown_table(self, rows: list[dict[str, str]]) -> str:
        lines = [
            "| Reviewer comment | Severity | File/line to change | Response |",
            "|---|---|---|---|",
        ]
        for r in rows:
            lines.append(
                f"| {_escape_md_cell(str(r.get('reviewer_comment', '')))} "
                f"| {_escape_md_cell(str(r.get('severity', '')))} "
                f"| `{_escape_md_cell(str(r.get('target_location', '')))}` "
                f"| {_escape_md_cell(str(r.get('response_plan', '')))} |"
            )
        return "\n".join(lines)

    def apply_revision(
        self,
        review_file: str,
        revision_matrix: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        """Enforce 4-column Point-by-Point Revision Matrix before editing .tex files."""
        target = self._safe_review_path(review_file)
        if not target.is_file():
            raise FileNotFoundError(f"Review file not found: {review_file}")
        review_content = target.read_text(encoding="utf-8", errors="replace")

        if not revision_matrix:
            return {
                "status": "matrix_required",
                "review_file": target.name,
                "review_content": review_content,
                "instruction": (
                    "MANDATORY: Before editing any .tex file, generate a 4-column "
                    "Point-by-Point Revision Matrix and call `apply_reviewer_revision` again "
                    "with `revision_matrix`: "
                    "[{'reviewer_comment': ..., 'severity': 'Major'|'Minor', "
                    "'target_location': 'file.tex:L10-L20', 'response_plan': ...}]."
                ),
            }

        validated: list[dict[str, str]] = []
        for idx, row in enumerate(revision_matrix, start=1):
            if not isinstance(row, dict):
                raise ValueError(f"Row {idx} must be a JSON object.")
            sev = str(row.get("severity", "")).strip()
            if sev not in VALID_SEVERITIES:
                raise ValueError(f"Row {idx} invalid severity '{sev}'. Must be 'Major' or 'Minor'.")
            validated.append(
                {
                    "reviewer_comment": str(row.get("reviewer_comment", "")).strip(),
                    "severity": sev,
                    "target_location": str(row.get("target_location", "")).strip(),
                    "response_plan": str(row.get("response_plan", "")).strip(),
                }
            )

        md_table = self._format_markdown_table(validated)
        payload = {
            "review_file": target.name,
            "updated_at": datetime.now(UTC).isoformat(),
            "rows": validated,
            "markdown_table": md_table,
        }
        atomic_write_text(self._matrix_path(target.name), json.dumps(payload, indent=2))
        return {
            "status": "matrix_saved",
            "review_file": target.name,
            "row_count": len(validated),
            "rows": validated,
            "markdown_table": md_table,
        }

    def _classify_comment(self, text: str) -> tuple[str, str]:
        """Heuristic triage into (severity, action_type) for reviewer comments."""
        low = text.lower()
        sev = "Major" if ("[major]" in low or "major" in low or "weakness" in low) else "Minor"
        exp_kw = (
            "ablation",
            "baseline",
            "experiment",
            "dataset",
            "benchmark",
            "runtime",
            "latency",
            "evaluate",
            "empirical",
            "thực nghiệm",
            "kết quả",
        )
        fig_kw = ("figure", "plot", "diagram", "tikz", "table", "chart", "hình", "bảng")
        if any(k in low for k in exp_kw):
            return ("Major", "experiment_needed")
        if any(k in low for k in fig_kw):
            return (sev, "figure_table")
        if low.endswith("?") or "clarify why" in low or "question" in low:
            return (sev, "rebuttal_only")
        return (sev, "text_edit")

    def parse_review_markdown(self, review_file: str) -> dict[str, Any]:
        """Parse a reviewer .md file into structured, triaged ReviewItems with item_ids."""
        target = self._safe_review_path(review_file)
        if not target.is_file():
            raise FileNotFoundError(f"Review file not found: {review_file}")
        raw = target.read_text(encoding="utf-8", errors="replace")
        reviewer_id = target.stem.upper()

        extracted: list[str] = []
        for line in raw.splitlines():
            m = _REVIEW_ITEM_RE.match(line)
            if m and len(m.group(1).strip()) >= 8:
                extracted.append(m.group(1).strip())
        if not extracted and raw.strip():
            extracted = [p.strip() for p in raw.split("\n\n") if len(p.strip()) >= 8]

        rows: list[dict[str, str]] = []
        for idx, comment in enumerate(extracted, start=1):
            sev, action_type = self._classify_comment(comment)
            status = "needs_experiment" if action_type == "experiment_needed" else "pending"
            rows.append(
                {
                    "item_id": f"{reviewer_id}-C{idx}",
                    "reviewer_id": reviewer_id,
                    "reviewer_comment": comment,
                    "severity": sev,
                    "action_type": action_type,
                    "target_location": "TBD",
                    "response_plan": (
                        _PLAN_EXPERIMENT if action_type == "experiment_needed" else _PLAN_EDIT
                    ),
                    "status": status,
                    "linked_edit_id": "",
                    "experiment_spec": (
                        f"Add experimental evidence addressing: {comment}"
                        if action_type == "experiment_needed"
                        else ""
                    ),
                    "experiment_evidence": "",
                    "rebuttal_response": "",
                }
            )

        baseline = "\n".join(log_signature(self.repo_path))
        for row in rows:
            if row["status"] == "needs_experiment":
                row["experiment_baseline"] = baseline

        md_table = self._format_markdown_table(rows)
        payload = {
            "review_file": target.name,
            "updated_at": datetime.now(UTC).isoformat(),
            "rows": rows,
            "markdown_table": md_table,
        }
        atomic_write_text(self._matrix_path(target.name), json.dumps(payload, indent=2))
        return {
            "review_file": target.name,
            "item_count": len(rows),
            "needs_experiment_count": sum(1 for r in rows if r["status"] == "needs_experiment"),
            "rows": rows,
        }

    def update_item(
        self,
        review_file: str,
        item_id: str,
        status: str | None = None,
        target_location: str | None = None,
        response_plan: str | None = None,
        linked_edit_id: str | None = None,
        experiment_spec: str | None = None,
        experiment_evidence: str | None = None,
        rebuttal_response: str | None = None,
    ) -> dict[str, str]:
        """Update status, scoped edit link, experiment evidence, or rebuttal for a review item."""
        mpath = self._matrix_path(review_file)
        if not mpath.is_file():
            raise FileNotFoundError(f"No parsed review matrix found for '{review_file}'.")
        try:
            payload = json.loads(mpath.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValueError(f"Corrupted review matrix for '{review_file}': {exc}") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("rows", []), list):
            raise ValueError(f"Corrupted review matrix for '{review_file}'.")
        rows: list[dict[str, str]] = [r for r in payload.get("rows", []) if isinstance(r, dict)]
        target_row = next((r for r in rows if r.get("item_id") == item_id), None)
        if target_row is None:
            raise KeyError(f"Review item '{item_id}' not found in '{review_file}'.")

        updates = {
            "status": status,
            "target_location": target_location,
            "response_plan": response_plan,
            "linked_edit_id": linked_edit_id,
            "experiment_spec": experiment_spec,
            "experiment_evidence": experiment_evidence,
            "rebuttal_response": rebuttal_response,
        }
        for key, val in updates.items():
            if val is not None:
                target_row[key] = val
        if status == "needs_experiment":
            target_row["experiment_baseline"] = "\n".join(log_signature(self.repo_path))

        payload["rows"] = rows
        payload["updated_at"] = datetime.now(UTC).isoformat()
        payload["markdown_table"] = self._format_markdown_table(rows)
        atomic_write_text(mpath, json.dumps(payload, indent=2))
        return target_row

    def auto_link_revise_diff(
        self,
        review_file: str,
        item_id: str,
        *,
        baseline_sha: str | None = None,
        file_path: str | None = None,
    ) -> dict[str, str]:
        """Optionally link a review item to the manuscript's Revise Mode diff excerpt."""
        import subprocess

        from leafgit import submissions

        mpath = self._matrix_path(review_file)
        if not mpath.is_file():
            raise FileNotFoundError(f"No parsed review matrix found for '{review_file}'.")
        payload = json.loads(mpath.read_text(encoding="utf-8"))
        rows: list[dict[str, str]] = [r for r in payload.get("rows", []) if isinstance(r, dict)]
        row = next((r for r in rows if r.get("item_id") == item_id), None)
        if row is None:
            raise KeyError(f"Review item '{item_id}' not found in '{review_file}'.")

        sha = baseline_sha
        if not sha:
            st = submissions.load_state(self.repo_path)
            active_id = st.revise.baseline_id or st.active_submission_id
            rec = next((r for r in st.history if r.id == active_id), None)
            if rec is not None:
                sha = rec.commit_sha

        diff_cmd = ["git", "--no-optional-locks", "-C", str(self.repo_path), "diff", "-U0"]
        if sha:
            diff_cmd.append(sha)
        if file_path:
            diff_cmd.extend(["--", file_path])
        proc = subprocess.run(
            diff_cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
        added_lines: list[str] = []
        changed_file = file_path or ""
        for line in proc.stdout.splitlines():
            if line.startswith("+++ b/") and not changed_file:
                changed_file = line[6:].strip()
            elif line.startswith("+") and not line.startswith("+++"):
                txt = line[1:].strip()
                if txt and not txt.startswith("%"):
                    added_lines.append(txt)
        excerpt = " ".join(added_lines)[:600]
        row["linked_file"] = changed_file or row.get("target_location", "")
        row["linked_diff_excerpt"] = excerpt
        row["linked_baseline_sha"] = (sha or "")[:12]
        if changed_file and row.get("target_location") in ("", "TBD"):
            row["target_location"] = changed_file
        payload["rows"] = rows
        payload["updated_at"] = datetime.now(UTC).isoformat()
        payload["markdown_table"] = self._format_markdown_table(rows)
        atomic_write_text(mpath, json.dumps(payload, indent=2))
        return row

    def rebuttal_pdf_path(self) -> Path:
        return self.reviews_dir / "build" / "Response_to_Reviewers.pdf"

    def export_rebuttal_letter(
        self,
        review_files: list[str] | None = None,
        *,
        compile_pdf: bool = False,
        revise_color_hex: str | None = None,
    ) -> dict[str, Any]:
        """Export Point-by-Point Rebuttal Letter in Markdown, LaTeX, and optional PDF."""
        from leafgit import submissions
        from leafgit.compiler import LatexCompiler

        for name in review_files or []:
            if not self.review_exists(name) and not self.get_matrix(name):
                raise FileNotFoundError(f"No such review: {name}")
        self.reviews_dir.mkdir(parents=True, exist_ok=True)
        files = review_files or [item["name"] for item in self.list_reviews() if item["has_matrix"]]

        sub_state = submissions.load_state(self.repo_path)
        raw_hex = (revise_color_hex or sub_state.revise.color_hex or "#1d4ed8").lstrip("#").upper()
        hex_code = raw_hex if re.fullmatch(r"[0-9A-F]{6}", raw_hex) else "1D4ED8"

        md_sections = ["# Point-by-Point Response to Reviewers\n"]
        tex_body = [
            "\\section*{Point-by-Point Response to Reviewers}\n"
            "We sincerely thank all reviewers for their constructive feedback.\n"
        ]
        for fname in files:
            rows = self.get_matrix(fname)
            if not rows:
                continue
            md_sections.append(f"## {fname}\n")
            tex_body.append(f"\\subsection*{{{_escape_latex_meta(fname.replace('_', ' '))}}}\n")
            for idx, r in enumerate(rows, start=1):
                cid = r.get("item_id") or f"C{idx}"
                comment = r.get("reviewer_comment", "")
                loc = r.get("target_location", "TBD")
                plan = r.get("response_plan", "")
                resp = r.get("rebuttal_response") or (
                    plan if plan not in ("", _PLAN_EXPERIMENT, _PLAN_EDIT) else _NO_RESPONSE
                )
                ev = r.get("experiment_evidence", "")
                sev = r.get("severity", "Minor")
                diff_ex = r.get("linked_diff_excerpt", "")
                md_sections.append(
                    f"### {cid} [{sev}]\n"
                    f"> **Reviewer:** {comment}\n\n"
                    f"**Response (`{loc}`):** {resp}\n"
                    + (f"\n*Revised excerpt:* `{diff_ex}`\n" if diff_ex else "")
                    + (f"\n*Experimental evidence:* `{ev}`\n" if ev else "")
                )
                excerpt_tex = (
                    f"\\\\\n\\textbf{{Revised Excerpt:}} "
                    f"{{\\color{{revisecolor}}{_text_to_latex(diff_ex)}}}\n"
                    if diff_ex
                    else "\n"
                )
                tex_body.append(
                    f"\\paragraph{{{_escape_latex_meta(cid)} ({_escape_latex_meta(sev)})}}\n"
                    f"\\textit{{Reviewer:}} {_text_to_latex(comment)}\\\\\n"
                    f"\\textbf{{Response ({_escape_latex_meta(loc)}):}} {_text_to_latex(resp)}"
                    f"{excerpt_tex}"
                )

        md_text = "\n".join(md_sections).strip() + "\n"
        tex_fragment = "\n".join(tex_body).strip() + "\n"
        standalone_tex = (
            "\\documentclass[11pt]{article}\n"
            "\\IfFileExists{t5enc.def}{\\usepackage[T5]{fontenc}}{}\n"
            "\\usepackage[utf8]{inputenc}\n"
            "\\usepackage[margin=2.2cm]{geometry}\n"
            "\\usepackage{xcolor}\n"
            f"\\definecolor{{revisecolor}}{{HTML}}{{{hex_code}}}\n"
            "\\begin{document}\n"
            f"{tex_fragment}"
            "\\end{document}\n"
        )
        md_path = self.reviews_dir / GENERATED_REBUTTAL_MD
        tex_path = self.reviews_dir / "rebuttal_response.tex"
        standalone_path = self.reviews_dir / "Response_to_Reviewers.tex"
        atomic_write_text(md_path, md_text)
        atomic_write_text(tex_path, tex_fragment)
        atomic_write_text(standalone_path, standalone_tex)

        pdf_rel = ""
        compile_ok = False
        compile_errors: list[str] = []
        if compile_pdf:
            res = LatexCompiler().compile(
                self.reviews_dir, "Response_to_Reviewers.tex", engine="pdflatex"
            )
            compile_ok = res.success
            compile_errors = [e.message for e in res.errors]
            if res.success and res.pdf_path:
                pdf_rel = Path(res.pdf_path).resolve().relative_to(self.repo_path).as_posix()

        return {
            "markdown_path": md_path.relative_to(self.repo_path).as_posix(),
            "latex_path": tex_path.relative_to(self.repo_path).as_posix(),
            "standalone_tex_path": standalone_path.relative_to(self.repo_path).as_posix(),
            "pdf_path": pdf_rel,
            "compile_success": compile_ok,
            "compile_errors": compile_errors,
            "markdown": md_text,
            "latex": tex_fragment,
        }
