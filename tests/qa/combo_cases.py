"""The combination surface of the matrix: spec criteria x every combination of their inputs.

    python tests/qa/combo_cases.py <out.json>

Runs the pytest combination matrices (each checks one criterion against an oracle written
from the spec, over the product of its inputs) and reports one result per case. A criterion
with no case that ran is a gap, the same as a route without a case.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]

# criterion -> (file, test function, substring the case id must hold or "")
CRITERIA: dict[str, list[tuple[str, str, str]]] = {
    "1.29 AC1 Auto-Fix: kind x status x logs x Target Span, page = route = MCP = spec": [
        ("tests/test_matrix_v129_autofix.py", "test_every_surface_agrees_with_the_spec", ""),
        (
            "tests/test_matrix_v129_autofix.py",
            "test_mcp_refuses_a_span_that_is_not_in_the_paper",
            "",
        ),
        (
            "tests/test_matrix_v129_autofix.py",
            "test_the_span_field_takes_only_spans_in_the_paper",
            "",
        ),
    ],
    "1.29 AC1 Auto-Fix: upload a log, set the span, it unlocks": [
        (
            "tests/test_matrix_v129_autofix.py",
            "test_a_needs_exp_item_unlocks_after_upload_and_span",
            "",
        ),
        (
            "tests/test_matrix_v129_autofix.py",
            "test_auto_fix_of_a_whole_review_sends_only_the_allowed_items",
            "",
        ),
    ],
    "1.29 AC2 `/leafgit-ask` and `/leafgit-fix` keep their routing with skills attached": [
        ("tests/test_matrix_v129_skills.py", "test_skills_reach_the_turn_as_instructions", "|ask|"),
        ("tests/test_matrix_v129_skills.py", "test_skills_reach_the_turn_as_instructions", "|fix|"),
    ],
    "1.29 AC3 `@skill`: provider x skill set x run/queue, in the instructions, event logged": [
        (
            "tests/test_matrix_v129_skills.py",
            "test_skills_reach_the_turn_as_instructions",
            "|plain|",
        ),
        (
            "tests/test_matrix_v129_skills.py",
            "test_a_pinned_skill_is_not_repeated_in_a_resumed_claude_chat",
            "",
        ),
    ],
    "1.29 AC3 stage and worktree suggestions can all be attached": [
        ("tests/test_matrix_v129_skills.py", "test_stage_and_worktree_suggestions", ""),
    ],
    "1.29 AC4 every zip skill indexed unchanged, listed alike by API and MCP, old names work": [
        (
            "tests/test_matrix_v129_skills.py",
            "test_every_file_of_the_zip_is_a_core_skill_with_its_text_unchanged",
            "",
        ),
        (
            "tests/test_matrix_v129_skills.py",
            "test_each_core_skill_is_listed_the_same_everywhere",
            "",
        ),
        ("tests/test_matrix_v129_skills.py", "test_old_names_still_open_the_new_skill", ""),
    ],
    "AI chat: CLI behaviour x provider x mode x permission x new/resumed ends cleanly": [
        (
            "tests/test_ai_session_matrix.py",
            "test_turn_ends_with_a_reply_or_one_clear_sentence",
            "",
        ),
    ],
    "AI chat: a turn too long for the command line says so (AI03, AI05)": [
        (
            "tests/test_ai_session_matrix.py",
            "test_a_prompt_too_long_for_the_command_line_says_so",
            "",
        ),
        ("tests/test_matrix_v129_skills.py", "test_instructions_and_message_must_fit_together", ""),
    ],
    "1.28 Ollama context length: value x model facts x RAM x VRAM": [
        ("tests/test_matrix_v128.py", "test_context_report_matrix", ""),
        ("tests/test_matrix_v128.py", "test_context_length_reaches_ollama", ""),
        ("tests/test_matrix_v128.py", "test_context_setting_is_clamped", ""),
    ],
    "Workflows: random walks of author actions keep files, PDF, worktrees and Git consistent": [
        ("tests/test_workflow_walk.py", "test_walk", ""),
    ],
    "Workflows: switching between a Git paper with a worktree, one without Git, one gone": [
        ("tests/test_workflow_projects.py", "test_every_route_answers_for_the_active_paper", ""),
    ],
    "1.30.0 a branch switch keeps the PDF; no PDF yet is quiet (PV01, PV02)": [
        ("tests/test_v1291_fixes.py", "test_clean_can_keep_what_the_preview_shows", ""),
        ("tests/test_v1291_fixes.py", "test_a_branch_switch_keeps_the_pdf_and_drops_stale_aux", ""),
        (
            "tests/test_v1291_fixes.py",
            "test_no_pdf_yet_is_204_for_the_preview_and_404_otherwise",
            "",
        ),
    ],
    "1.29.1 a PDF click lands on the clicked word, line and column: file x word x mode (PV03)": [
        ("tests/test_synctex_click.py", "test_real_compile_click_lands_on_the_word", ""),
        (
            "tests/test_synctex_click.py",
            "test_locate_word_prefers_exact_whole_word_nearest_the_anchor",
            "",
        ),
        ("tests/test_synctex_click.py", "test_inverse_paths", ""),
        (
            "tests/test_synctex_click.py",
            "test_inverse_revise_pdf_maps_back_to_the_author_source_with_a_column",
            "",
        ),
    ],
    "1.28 agy JSON envelope x mode": [
        ("tests/test_matrix_v128.py", "test_agy_envelope_matrix", ""),
    ],
    "Selective merge: every hunk subset x main untouched/elsewhere/same/conflicting": [
        ("tests/test_merge_selected.py", "test_every_hunk_subset_against_every_main_state", ""),
    ],
    "Selective merge: whole files, repeated partial merges, refusals, routes": [
        ("tests/test_merge_selected.py", "test_whole_file_kinds_and_file_level_selection", ""),
        ("tests/test_merge_selected.py", "test_whole_file_conflicts_with_main", ""),
        ("tests/test_merge_selected.py", "test_whole_text_file_merges_with_main_edits", ""),
        (
            "tests/test_merge_selected.py",
            "test_partial_merges_until_nothing_is_left_then_full_merge_is_clean",
            "",
        ),
        (
            "tests/test_merge_selected.py",
            "test_adjacent_hunk_merged_earlier_does_not_block_the_rest",
            "",
        ),
        ("tests/test_merge_selected.py", "test_refusals_leave_main_alone", ""),
        ("tests/test_merge_selected.py", "test_routes_preview_and_merge", ""),
        ("tests/test_merge_selected.py", "test_route_full_pick_records_a_real_merge", ""),
    ],
    "Conflicts settled per region: every pair of choices, hunks, whole files, Update from main": [
        ("tests/test_merge_selected.py", "test_resolve_segments_every_pair_of_choices", ""),
        ("tests/test_merge_selected.py", "test_merge_selected_settles_a_conflicting_hunk", ""),
        ("tests/test_merge_selected.py", "test_merge_selected_settles_whole_files", ""),
        (
            "tests/test_merge_selected.py",
            "test_update_from_main_conflicts_are_settled_region_by_region",
            "",
        ),
        ("tests/test_merge_selected.py", "test_update_from_main_works_without_a_git_identity", ""),
        ("tests/test_merge_selected.py", "test_conflict_routes", ""),
    ],
}


def _cases(path: Path) -> list[tuple[str, str, bool, str]]:
    """(file, test name with id, passed, detail) from a JUnit file."""
    found = []
    for case in ET.parse(path).getroot().iter("testcase"):
        module = case.get("classname", "").replace(".", "/") + ".py"
        bad = case.find("failure") if case.find("failure") is not None else case.find("error")
        if case.find("skipped") is not None:
            continue
        detail = "" if bad is None else (bad.get("message") or bad.text or "failed")[:2000]
        found.append((module, case.get("name", ""), bad is None, detail))
    return found


def main(out: Path) -> int:
    files = sorted({f for rows in CRITERIA.values() for f, _fn, _sub in rows})
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "combo.xml"
        run = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                *files,
                "--no-cov",
                "-q",
                "-p",
                "no:cacheprovider",
                f"--junitxml={report}",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        print(run.stdout[-3000:], run.stderr[-2000:])
        cases = _cases(report) if report.is_file() else []
    results = []
    if not cases:
        # pytest did not run (not installed, import error): say why instead of 0 cases.
        why = (run.stderr or run.stdout).strip()[-2000:] or f"exit {run.returncode}"
        results.append(
            {"item": "pytest", "case": "run", "path": "combo", "passed": False, "detail": why}
        )
    missing = []
    for criterion, rows in CRITERIA.items():
        mine = [
            c
            for c in cases
            for f, fn, sub in rows
            if c[0] == f and c[1].split("[")[0] == fn and sub in c[1]
        ]
        if not mine:
            missing.append(criterion)
        for module, name, passed, detail in mine:
            results.append(
                {
                    "item": criterion,
                    "case": f"{Path(module).stem}::{name}",
                    "path": "combo",
                    "passed": passed,
                    "detail": detail,
                }
            )
    out.write_text(
        json.dumps({"results": results, "inventory": list(CRITERIA), "missing": missing}),
        encoding="utf-8",
    )
    return 0 if run.returncode == 0 and not missing else 1


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1])))
