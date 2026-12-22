# Request audit: everything the author asked for on the AI side

What the author asked for in the specs they wrote and in chat, one row per requirement, with where it is
proved. Written on the branch `Duy-Huan/regress-ai` (base: 1.30.1 work in progress, `357831e`).
Bug ids of this audit start with `RA` (see [BUGS.md](BUGS.md)).

Status: **DONE** (code and a test, matrix case or browser check named in the row), **PARTIAL** (works, but
something the request says is not there), **MISSING**. A row marked "fixed here" was PARTIAL or MISSING when
the audit began and is DONE on this branch. "Not mine" rows belong to another worker's area: they are listed,
not changed.

Evidence key: `T:` pytest file, `M-api` / `M-ui` a case of `tests/qa/api_cases.py` / `ui_flows.py`, `B:` looked at
in a browser (Playwright against the sandbox server, 1366 px and 390 px wide, no console errors).

## 1. Chat requests

| # | Request | Status | Evidence |
|---|---|---|---|
| C1 | Chat sessions must not fail or return empty replies | DONE | `T: test_ai_session_matrix.py` (25 CLI behaviours x 4 CLIs x ask/agent: a turn ends with a reply or one clear sentence; a blank reply is never stored; a cut-off JSON line is never the reply), `T: test_ollama.py` (empty answer: retry with `think:false`, then the reasoning text, else one sentence), bugs AI01-AI06. `B:` a chat turn through the fake Claude answers |
| C2 | The Edit with AI model list is the full list and syncs in real time | **fixed here** (RA01, RA11) | Two defects. (1) Right after the page loaded the list was only `claude\|`, `agy\|`, `codex\|` for 8-15 s (the fallback used while the scanner had not answered; Gemini and Ollama missing), because the first scan after the server starts takes that long and the page waited for it. Now the server starts that scan at start-up, `/api/agent/scanner?wait=false` never blocks (last answer, `stale`, or `loading`), the page asks in the background right after it loads and again while loading, and **every** model dropdown (Edit with AI, chat picker, popup chat, terminal pre-launch, AI-suggest bar, Ollama context) shows a disabled "Loading models…" entry and keeps the current choice until the answer is there; all of them list the same providers (not Missing CLI) and models. (2) The answer came from a 5-minute cache, so `ollama pull` showed up minutes later: Ollama is now looked at again every 10 s (30 s while its daemon is off) and an open list asks again every 12 s. `T: test_ra_model_list.py` (first scan, stale, single scan for several callers, route, warm-up, Ollama TTL), `M-ui` "right after the page loads the list says it is loading, never a short one" and "it lists the same providers and models as the chat and popup pickers" (`ui_flows.py`, flow `ai_popup`), `B:` popup at 1366/390 |
| C3 | Ollama context length setting with a VRAM/RAM warning | DONE | Settings > Agents: `ollama_num_ctx` sent as `options.num_ctx`; `/api/agent/ollama/context` reads RAM, NVIDIA/AMD VRAM, the model's trained maximum and its KV-cache size and warns (not enough VRAM, more than RAM, above the trained maximum, other machine, unknown). `T: test_ollama.py`, `M-api` `/api/agent/ollama/context`, `M-ui` Ollama context, `B:` Settings > Agents at 1366/390. Not verifiable here: reading VRAM of a real NVIDIA/AMD card (no GPU on this machine) |
| C4 | `@skill` works with Ollama | DONE | The skill block goes into the system message of the Ollama request. `T: test_matrix_v129_skills.py` (6 providers x skill sets x commands; now also every Core skill on its own with Claude and Ollama), `T: test_core_skills.py` |
| C5 | Core skills of 1.29: list them, each loads and is injected | DONE | The zip has 27 files = 26 skills (two files are byte-identical: `ieee-data-visual-encoding` is an alias of `ieee-scientific-data-representation`) + the 5 older ones = **31** (below). All 31 load with frontmatter and category; each is injected whole into a Claude turn and an Ollama turn: `T: test_matrix_v129_skills.py::test_every_core_skill_reaches_the_turn_with_its_whole_text` (62 cases, new), `test_every_file_of_the_zip_is_a_core_skill_with_its_text_unchanged` |
| C6 | The matrix merged into CI | DONE | `.github/workflows/ci-cd.yml` job `test-matrix` runs `run_matrix.py` (CLI, API/MCP, UI, combo) and the release job `needs` it and checks `result == 'success'`. Note: it writes the report to `matrix-report/`, nothing compares it to the committed `qa/TEST_MATRIX.md` |
| C7 | Earlier small UI complaints given to agy | DONE (one came back, fixed here) | See section 5 |
| C8 | `@` and `/` skill menu after typed text (1.30.1) | DONE | `M-ui` "@ and / after typed text list skills anywhere in the message" (7 spellings incl. `xin chào/`, `line one\n/ieee-acad`, caret in the middle), "an @ that matches no skill opens nothing", "a / in a path, and/or or an e-mail address opens nothing". The `?` and `!` menus of the chat-refs worker are separate (the skill triggers are only `@` and `/`) |

## 2. Spec 1.17.0 (Orca-free native architecture, unified chat bar)

| # | Requirement | Status | Evidence |
|---|---|---|---|
| S17.1 | No Orca left (`orca_pool`, sidecar, MCP `orca_*`) | DONE (docs fixed here) | No `orca` in `leafgit/` but a comment in `agent_stream.py`. `docs/ARCHITECTURE.md` still listed the removed `orca_*` MCP tools and `orca_pool.py`: removed (RA07) |
| S17.2 | Native worktrees (`add/list/remove/prune`, `.leafgit/worktrees`, registry), `.leafgit` in `info/exclude`, code-server excludes, `git clean -x` blocked, own `build/` | DONE | `T: test_worktree_native.py`, `test_branches_a/b/c.py`, `vscode_server.py`; not mine |
| S17.3 | Single active worktree, session tied to worktree, no delete while a run is active, delete takes branch + sessions | DONE | `T: test_worktree_native.py`, `test_agent_sessions.py`; not mine |
| S17.4 | `main` read-only for worktree agents (`ref="main"`), Update from `main` with AI 3-way conflicts, Merge Center, Pre-Merge Validation | DONE | `T: test_worktree_merge.py`, `test_merge_selected.py` (1.30.0: files, hunks, regions); not mine |
| S17.5 | Model & Agent Picker: 2 columns, providers claude/codex/agy/gemini, search, Refresh, effort slider | DONE | `M-ui` "2-col Model Picker, search, refresh, effort"; `B:` picker at 1366/390 (at 390 the picker and the usage popover ran off the right edge: RA10, fixed). Ollama is a fifth provider (added later) |
| S17.6 | `ModelScanner`: binary, login/config, 429 cooldown -> Available / Not logged in / Missing CLI / Rate-limited; cached; Refresh forces a scan | DONE (the words were only a tooltip; fixed here, RA08) | `T: test_v17_phase2.py::test_model_scanner_*`. The picker showed a coloured dot only; each provider now says it in words (also in the Edit with AI list). `M-ui` "the picker names Not logged in, Missing CLI and Rate-limited" (new) |
| S17.7 | Effort mapped to each CLI's flag | DONE | `T: test_agent_runner.py` (`--effort`, `model_reasoning_effort`; not sent when an `agy` model id already encodes it, 1.27.1) |
| S17.8 | Usage ring: context % from the CLI's stream, hover shows Used/Max and a Compact button, quota colour | **fixed here** (RA09) | The ring was only filled when the popover was opened, kept the previous chat's value after switching chats, never changed colour, and had no Compact button (only the command palette). Now it refreshes on opening a chat, after each turn (the chat is reloaded) and on a model change; amber from 75%, red from 90% or when the model's quota is used up, popover lists Used/Max, the quota state and a **Compact context** button. Unknown stays "—", never 0%. `M-ui` "the ring shows the context, turns amber and compacts on request" (new), `B:` at 1366/390 |
| S17.9 | Handoff 0-token: `transcript.jsonl` per worktree, `pending_handoff`, `<session_handoff>` with recent turns + `git status/diff`, no LLM summary call | DONE | `T: test_v17_phase2.py`, `test_ollama.py`. The manual Handoff button was removed on purpose in 1.27.3 (the handoff is automatic when the model changes); `M-ui` asserts there is none |
| S17.10 | Same provider is not a hand-off | **fixed here** (RA02) | Antigravity is stored as `agy` or `antigravity`; a chat answered under one name and then the other showed "antigravity -> agy · handoff" and sent a handoff block. `last_assistant_model` and the timeline now treat them as one. `T: test_ra_model_list.py::test_antigravity_spelled_two_ways...` |
| S17.11 | 4 permission levels + `protect_main_branch` (backend rule `allow_write`), Direct Mode badge, Auto-Checkpoint, Undo Run, never auto-push | DONE | `T: test_v17_phase2.py`, `test_agent_context.py`; `M-ui` "protect_main_branch toggle, Direct Mode badge and Undo Run" |
| S17.12 | Worktree Switcher in the chat footer, `+ New Worktree`, Merge Center, workspace pinning | DONE | `M-ui` worktree cases, `T: test_branches_*.py`, `test_ai_session_matrix.py` (run pinned to its worktree) |
| S17.13 | Popup Chat: shared worktree and runtime, own `popup_transcript.jsonl`, file/selection context, write queue, unsaved buffer (`isDirty`) not overwritten | DONE | `T: test_v17_phase4.py`; `M-ui` popup chat; the live check in a desktop VS Code was never made (v1.17.0 notes) |

## 3. Spec 1.27.0 (project lifecycle): not my area, evidence only

| # | Requirement | Status | Evidence |
|---|---|---|---|
| S27.1 | Import modal with Local Folder and GitHub tabs, `bootstrap_project` shared | DONE | `T: test_project_lifecycle.py`, `M-api` `/api/fs/browse`, `/api/projects/import/*`, `/api/github/repos`; `M-ui` import modal |
| S27.2 | The 3 folder states, re-attach, refuse `/`, `$HOME`, install dir, worktree dirs, duplicates; `.leafgit/` in `info/exclude`, never `.gitignore` | DONE | `T: test_project_lifecycle.py` |
| S27.3 | Clone async with progress, Cancel and failure delete the half clone, PAT only through `GIT_ASKPASS` | DONE | `T: test_project_lifecycle.py` (`import_progress` events) |
| S27.4 | Remove (keeps files) vs Delete (name typed, `delete-check` blocks on a running agent, dirty/unpushed warning, trash 7 days or permanent) | DONE | `T: test_project_lifecycle.py` (`TRASH_DAYS = 7`, `purge_trash`), `M-api` `delete-check`, `DELETE ?mode=`; `M-ui` Danger Zone |

## 4. Spec 1.29 (guardrails, `@skill`, core skills, tree)

| # | Requirement | Status | Evidence |
|---|---|---|---|
| S29.1 | `Auto-Fix` disabled as `Awaiting Logs` for `Needs Exp`, and for `Target Span` empty/null/TBD, with the two tooltips; unlocks when a log is uploaded | DONE | `T: test_revision_guard.py`, `test_matrix_v129_autofix.py`; `M-ui` Revision Workbench |
| S29.2 | The same checks in the backend and MCP (structured refusal) | DONE | `T: test_matrix_v129_autofix.py` (API and MCP) |
| S29.3 | `@` anywhere in the box: Core + Repo skills, badges `CORE`/`REPO`, fuzzy search by name/category/description, arrows/Enter/Esc; `/` untouched | DONE | `M-ui` chat cases listed in C8 |
| S29.4 | Chips above the box, `Once` default, `Pin` toggle kept per chat/worktree, several per turn | DONE | `M-ui` "a chip can be pinned and removed", `T: test_matrix_v129_skills.py` (pinned wins over once) |
| S29.5 | Stage / worktree suggestions (1-2 pills, none when a chip is active), mapping 0 Materials ... 5 AgentReview | **fixed here** (RA05) | The mapping and the pills were right, but the pipeline could never be in the stages **Outline** and **Writing**: nothing set them (the stepper never lit "1. Outline Agent" or "4. Writing Agent", and `orchestra_outline_graph` / `orchestra_section_dispatch` were only suggested by a worktree name). Asking for a stage's prompt now starts that stage (forward only; `save_outline`, `register_figure` no longer move a later stage back). `T: test_ra_orchestra.py`, `M-ui` "the stage suggests skills" |
| S29.6 | Injection into the turn's instruction block for Claude, Codex, Antigravity, Ollama (and Gemini); cached for Core | DONE | `T: test_matrix_v129_skills.py`, bugs AI05/AI06 |
| S29.7 | More than 2 skills on a local model: non-blocking warning in the composer | DONE | `M-ui` "more than two skills on a local model warn without blocking" |
| S29.8 | `skill_injected` event (`skills`, `modes`, `estimated_tokens`) in the Execution Stream | DONE | `T: test_core_skills.py`, `test_matrix_v129_skills.py`; `M-ui` Execution Stream |
| S29.9 | The zip extracted, hierarchy kept, recursive loader with frontmatter + category, legacy flat ids still resolve, API shape `id/name/description/scope/locked/category/path` | DONE | `T: test_core_skills.py`, `test_matrix_v129_skills.py` (aliases `ieee_conference`, `notebooklm_research`, `tikz_diagram`; each skill identical in API, MCP and CLI). Deviation, documented in the 1.29.0 notes: the venue skills are in `06-venues-and-templates` and the system tools in `07-system-tools` because the zip's own folders go up to `05-qa-and-review` |
| S29.10 | Tree + reader/editor panel: filter, collapsible folders with counts, auto-open of the stage folder, LOCKED/EDITABLE, Copy/Insert `@skill`, `+ Add Repo Skill`, badge `N core · M repo` | DONE | `M-ui` skill tree cases, `B:` panel at 1366/390 ("31 core · 0 repo") |

The 31 Core skills, by folder (all load; counts match the zip): `00-grounding` (4): notebooklm-claim-verifier,
notebooklm-corpus-registry, notebooklm-grounded-synthesis, notebooklm-query-protocol. `01-orchestration` (6):
leafgit-paper-workflow, orchestra_material_gate, orchestra_outline_graph, orchestra_plot_lit_sync,
orchestra_review_rollback, orchestra_section_dispatch. `02-drafting` (6): ieee-abstract-craft,
ieee-academic-style, ieee-experiment-analysis, ieee-literature-synthesis, ieee-math-notation,
ieee-tables-figures-craft. `03-visuals-tikz` (4): ieee-pgfplots-scientific-charts,
ieee-tikz-architecture-layout, ieee-tikz-design-system, ieee-tikz-visual-qa. `04-table-figures` (2):
ieee-scientific-data-representation, ieee-table-architecture. `05-qa-and-review` (4): ieee-bibtex-hygiene,
ieee-latex-typesetting-qa, ieee-rebuttal-revision, ieee-reviewer-audit. `06-venues-and-templates` (2):
acm_sigconf, thesis_monograph. `07-system-tools` (3): leafgit_remote, leafgit_revise, scoped_inline_edit.

## 5. Screenshots and earlier small complaints

The 13 PNGs under `agent-session-attachments/`, in order of date.

| Shot | What it shows | Status | Note |
|---|---|---|---|
| 12-09 17:27 | Editor: long lines run off the pane, `AI Edit Selection`, `Compile failed` | Not mine | Editor wrap / clean build: IDE audit worker (backlog "IDE wrap/clean") |
| 12-09 17:28 | Editor in a narrow pane (line numbers, arrows) | Not mine | IDE audit worker |
| 12-10 x4 | Thesis covers: Vietnamese cover page, ornate frame, a printed red cover, EN/VI cover renders | DONE | 1.20.0 "Master's Thesis Template" (EN and VI, A4 `book`, frame). Not re-rendered in this audit (templates are not my area) |
| 12-14 11:15 | Model picker: `agy` list "Antigravity Pro/Flash/Agent", Ollama dot grey | DONE | Picker now shows the live model lists and says why a provider is off (RA08) |
| 12-14 11:18 | Chat terminal at the "Do you trust this folder?" prompt | DONE | `chat_terminal.py` knows this prompt (`Quick safety check`, `trust this folder`) so nothing is typed into it; `T: test_chat_terminal.py` |
| 12-14 13:58 | A thesis built with only the plain `test thesis` page | DONE | superseded by the 1.20.0 thesis template |
| 12-21 09:48 | `agy` 429 `RESOURCE_EXHAUSTED` shown twice, and "agy -> agy · handoff" | DONE | The 429 text is one clean sentence (1.27.1); the false handoff is RA02 |
| 12-21 09:54 | Narrow sidebar: provider chips, "New Mapped Session" | DONE | The provider bar was removed in 1.27.3; `B:` 390 px shows none |
| 12-21 09:56 | Usage limits: Claude unknown, Codex unknown, Antigravity per-model windows | DONE | By design: an agent that reports nothing is "unknown", never 0% (`agent_usage.py`); Claude fills in after its first turn in LeafGit |
| 12-21 14:57 | `agy` empty reply: "denied tool permission (Edit) in headless mode", thinking shown | DONE | 1.27.5 (headless tool permission, 1-click Full Access retry) and 1.28.0 (no empty reply) |

`qa/BUGS.md` complaints (all marked Fixed there): UX01 toast colours, UX02 GitHub badge wrapped, UX03 Esc closes Settings,
UX04 real diff popup, UX05 toast over a button, UX06/PV02 404 in the console, PV01 PDF kept on branch switch, PV03
click on the clicked word, WM01-WM04 Merge Center. Checked again here at 1366 and 390 px: UX03 holds. **UX02 had
come back at 390 px (RA06)**: the page script replaced the badge's class on every status refresh and dropped
`whitespace-nowrap`, so "Connected (user)" wrapped again. Fixed and covered by `M-ui` "the account badges stay on one line".

## 6. Other specs in the folder

| File | Status | Note |
|---|---|---|
| `gemini-code-1796790320802.md` (DLNet v2.0) and `gemini-code-1796792517427.md` (dlbench v1.0) | Not LeafGit requirements | Specs of two other tools (their own RPMs, `dlnet`/`dlbench` CLIs). Their only contact with LeafGit is the export target: `dlnet export-paper` writes `<paper>/materials/*.md` and `<paper>/others/raw_outputs/`. LeafGit has `others/` and `.paper_materials/`; **`materials/` at the top is reported by `lgit repo check` as a loose folder ("move it into others/")**. Whoever builds the exporters should write into `.paper_materials/` or `others/`, or LeafGit's layout rule should name `materials/`: left as a decision for the author |

## 7. Things found outside my area (not changed)

- `tests/qa/ui_flows.py`: 4 handlers of the 1.30.1 Bib paste dialog have no matrix case (`closeBibPaste()` x2, `bibPasteFromClipboard()`, `openBibPaste(selectedBibEntry, true)`): the `ui` surface reports "0 failed, 4 gaps" before and after this branch (IDE audit / References).
- `ruff format --check .` fails on `tests/test_agent_stream.py:216` of the base commit (live-steps worker's file).
- `qa/STANDARD.md` section 6 still mentions `orca_pool.py` in a pitfall (docs only).
- The unsaved-buffer and live VS Code checks of spec 1.17 section 2.5 were never run on a desktop VS Code.
