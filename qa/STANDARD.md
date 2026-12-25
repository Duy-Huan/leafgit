# LeafGit QA standard

## 1. Two levels of testing, recorded separately

| Level | What it is | Counts as passing? |
|---|---|---|
| Before release | Automated tests and trial runs from source (venv, isolated sandbox, CI). No real accounts | No. Only there to catch bugs early |
| Installed package | The RPM downloaded from GitHub Releases, installed in the `ai-agents` toolbox, `lgit update` on the author's machine | Yes. Only this level counts |

Statuses used in the tables: `PASS`, `FAIL` (with the Q code), `WAIT` (needs the user), `-` not run.

## 2. Test layers and how to run them

| Layer | Command | What it measures | Gate |
|---|---|---|---|
| Lint, types | `ruff check .`, `ruff format --check .`, `mypy leafgit` | Style, types | Clean |
| Unit and integration tests | `pytest` (use `--no-cov` when running only a part) | Lines and branches of `leafgit/` (`branch = true`) | 100% of lines and 100% of branches |
| Random input (from 1.38.0; part of `pytest`) | `pytest tests/test_random_skills.py tests/test_random_merges.py tests/test_random_parsers.py tests/test_fuzz_api.py --no-cov` (under a minute). Longer: `FUZZ_ROUNDS=20` for the last one, more seeds in the others | Fixed seeds. Any order of changes to skills, and of edits, updates and merges of a worktree, loses nothing; random `.bib`, LaTeX and review text, odd names, bytes and line ends survive reading and writing; no HTTP route answers 500 to odd input | Every seed passes. A failing seed is a bug: fix it and keep the seed |
| Stress (from 1.38.0; part of `pytest`) | `pytest tests/test_many_writers.py tests/test_random_sync.py tests/test_random_chat.py tests/test_broken_state.py tests/test_same_answer.py --no-cov` (about a minute). Longer: `STRESS_ROUNDS=100` for the first three, `FUZZ_ROUNDS=20` for `test_fuzz_api.py` | Four processes writing the same files lose nothing; random syncs with failures and kills lose no text of either side; queued messages survive Stop, Steer and a killed server; broken state, no Git, a read-only folder or a full disk give a reason and keep the files; terminal, MCP and page give the same answer | Every seed passes. A failing seed is a bug: fix it and keep the seed |
| Web IDE E2E | `python tests/e2e_playwright.py --screenshots-dir <dir>` (needs `pdflatex`, `playwright install chromium`) | The main flows in a real browser | Every step PASS |
| Matrix | `python tests/qa/run_matrix.py --out matrix-report --doc qa/TEST_MATRIX.md` | Every `lgit` command, HTTP/WS route, MCP tool and page `on*` handler/listener is reached by at least one case (measured by running), and every spec criterion of the `combo` surface by its combination matrix | 0 failing cases, 0 missing items. A missing item fails the job |
| Minor errors (`minor` surface, from 1.32.0; [MINOR.md](MINOR.md)) | `python tests/qa/run_matrix.py --out D --only minor` (part of the whole matrix); on the author's machine `python3 tests/qa/minor_real.py --lgit-bin /usr/bin/lgit` | Details a reached handler can still get wrong: the right menu for each trigger, place and agent (M1), late answers never undoing a change (M2), no raw error text (M3), read-only commands and routes on degraded states (M4); the same on the installed package (M5a) and read-only with the author's real configuration (M5b) | 0 failing cases, 0 classes without a case; M5b no finding |
| Installed Product + 7-Pillar UX Certification (v1.24+) | `python qa/run_installed_qa.py --expected-version <ver> --screenshots-dir <dir> --report-html <dir>/report.html` | Real `/usr/bin/lgit` binary (RPM), isolated `LEAFGIT_CONFIG_DIR`: Performance SLAs (`P01`–`P04`), 4-Viewport Visual & WCAG Contrast (`V01`–`V05`), Academic Authoring/Templates/Dual-PDF (`E01`–`E05`), Keyboard & a11y (`A01`–`A04`), Resilience/Data Safety/Security (`D01`–`D05`), Zero console/page/5xx errors, plus UX Scorecard & HTML report | **100% PASS** (`CERTIFIED`, UX Score = 100/100, 0 failed) |
| Remote Server Network QA (v1.20+) | `bash qa/podman_remote_qa.sh` | Real SSH + relay tunnel between two independent Podman containers (`leafgit-qa-host` & `leafgit-qa-client`) over an isolated Podman network (`leafgit-qa-net`), testing direct-host (`toolbox=""`) install, remote project listing, API proxy, and clean teardown | Every check PASS, containers & network cleaned up |
| Cross-Distro `.deb` & RPM Lifecycle QA (v1.24+) | `bash qa/podman_deb_qa.sh` & `bash qa/podman_lifecycle_qa.sh` | Real Ubuntu 24.04 `.deb` install/run/uninstall (`apt-get`) and Fedora 45 RPM install → use → clean `dnf remove` (0 leftover bytecode, user papers intact) → reinstall (`F13`/`X01`) | Every check PASS, containers cleaned up |
| Agent eval | `coder-eval plan tests/evals/tasks/*.yaml` (costs no tokens); `coder-eval run ...` needs a signed-in `claude` or `ANTHROPIC_API_KEY` / `CLAUDE_CODE_OAUTH_TOKEN` | A real agent uses `/ask`, the chat agent, MCP and skills within their limits | CI only runs `plan`. Running for real is a manual check on the installed package |
| Citation check | `python tests/qa/claims/measure.py <scratch paper>` | How many of 62 wrong sentences `ref_check` finds, and how many of 86 right ones it questions, with the real NotebookLM. At least 95% found and at most 10% questioned | Never: it needs a signed-in account and a test notebook. Run it after a change to `claim_check.py`, `claims.py` or their question |
| Manual checks on the installed package | Follow [FLOWS.md](FLOWS.md), record in [RUNS.md](RUNS.md) | Real accounts, host Firefox, `sudo dnf`, laptop over SSH | Every case `PASS` on the same version |

CI (`.github/workflows/ci-cd.yml`) runs: lint + mypy, pytest, E2E, the matrix, the RPM build, install/run/remove of the RPM in `fedora-toolbox:45`, and the agent eval plan. The matrix and test jobs need `latexdiff` in CI.

### The matrix (`tests/qa/`)

- `sandbox.py`: isolated directory, fake accounts, no network; `git()` sets `GIT_*_NAME/EMAIL` itself.
- `cli_cases.py`, `api_cases.py`, `ui_cases.py` + `ui_flows.py` + `ui_kit.py`: CLI cases, HTTP/WS/MCP cases, Playwright cases. `qa_server.py` runs the test server.
- `combo_cases.py` (the `combo` surface, from 1.30.0): spec criteria x every combination of their inputs. It runs the pytest combination matrices (`tests/test_matrix_*.py`, `tests/test_ai_session_matrix.py`), each checking one criterion against an oracle written from the spec, and maps every case to a criterion in `CRITERIA`. A criterion no case ran is a gap. A new spec gets its criteria added there and a `tests/test_matrix_v<ver>_*.py` file.
- `ui_audit.py` (the `audit` surface): clicks every visible control of every panel at 1920x1080, 1366x768, 1024x768 and 390x844 and fails on console errors, page errors, unexpected HTTP 4xx/5xx, overlapping or covered controls, text that spills out of its button, sideways page scroll and buttons that change nothing. Intended answers (no PDF yet, services the sandbox cannot reach) are listed in `EXPECTED` there. `python tests/qa/ui_audit.py out.json --viewport 390x844 [--no-click]` runs part of it.
- `minor_cases.py` (the `minor` surface): the classes of [MINOR.md](MINOR.md), each with an oracle written from the expected behaviour. `raw_text.py` holds the raw-text patterns, shared with `minor_real.py` (the read-only pass on the author's machine, whose command and route lists `tests/test_qa_minor_real.py` pins).
- Coverage is measured by running: the `x-qa-route` header for routes, spies on the MCP tools, and a recorder of browser events checked against the `on*` handlers and listeners in `index.html`.
- Add a new command, route, MCP tool or handler and the matrix reports a missing case: add a case to the right file and run again.

### 7-Pillar Real-Product UX Certification Standard (mandatory from v1.24+)

Every release is certified against the **installed** `/usr/bin/lgit` RPM across 7 pillars. **The certification gate is strictly 100% PASS (0 failed checks, UX Score = 100/100)**:

1. **Performance & Latency SLAs (`P01`–`P04`)**: CLI cold start `< 2,000ms`, Web IDE initial load `< 2,500ms`, average tab switch `< 200ms`, file read/save & cached scanner API `< 250ms`.
2. **Visual Polish, WCAG Contrast & 4-Viewport Layout (`V01`–`V05`)**: Zero horizontal overflow and zero header overlap across Desktop (`1440×900`), Laptop (`1280×800`), Tablet (`768×1024`), and iPhone (`393×852`); WCAG AA contrast (`>= 4.5:1` body text, `>= 3.0:1` controls) in Dark & Light modes; zero broken images/SVGs; semantic toast colors (success emerald, error red); single-line status badges (`height <= 36px`).
3. **Academic Authoring, All Templates & Dual-PDF Fidelity (`E01`–`E05`)**: Active CodeMirror syntax highlighting + `Ctrl+S` reload persistence; all 3 shipped templates (`article`, `ieee`, `thesis` VI with Vietnamese Unicode verified via `pdftotext`); actionable LaTeX diagnostics (exact file + line); Submission Lock (`submit-*`) + Revise Mode Dual-PDF (`show_deletions=True` & Clean PDF with distinct bytes and download filenames).
4. **Keyboard-First & Accessibility (`A01`–`A04`)**: Terminal keyboard isolation (`Ctrl+K`/`Ctrl+S`/`Esc`/typing go 100% to PTY); `Esc` dismisses every modal/popover; 100% of visible icon-only buttons expose `title` or `aria-label`; header popover mutual exclusion & click-outside dismiss.
5. **Resilience, Data Safety & Security (`D01`–`D05`)**: Dirty branch guard + 1-click Stash & Switch with zero data loss; full server restart persistence (project, `.agents/submissions.yaml`, revise settings); deleted local folder detection (`here: false, missing_local: true`); graceful offline/unauth states with zero `console.error`, zero `pageerror`, zero HTTP `5xx`; `127.0.0.1`-only bind and rejection of `../` path traversal & `.git/` writes.
6. **Cross-Package & Remote Network Parity (`K01`–`K03`)**: Clean RPM `lgit update`, fresh npm `@winxkin/leafgit` install parity, and 2-container Podman Remote Server QA (`qa/podman_remote_qa.sh`).
7. **Automated UX Scorecard & Visual HTML Report (`S01`)**: `qa/run_installed_qa.py --report-html <path>` outputs a self-contained HTML certification report with per-pillar scores, latency metrics, screenshot gallery, and `CERTIFIED` (100% PASS) or `BLOCKED` verdict.

## 3. Release gate

A release may be proposed only when all six items hold:

1. `ruff` and `mypy` clean; `pytest` at 100% of lines and branches.
2. Matrix: 0 failures, 0 missing, the `minor` surface included; E2E PASS; Stress & Soak QA (`python qa/run_stress_qa.py`, `S01`–`S07`) 7/7 PASS (also enforced in CI job `stress-qa`).
3. CI on `dev` green in every job (including installing the RPM in a toolbox).
4. The version matches in `pyproject.toml`, `leafgit/__init__.py` and `FastAPI(...)` in `leafgit/web/app.py`.
5. `qa/TEST_MATRIX.md` regenerated and committed; related documentation (`docs/`, `CLAUDE.md`) matches the change.
6. After the release: `lgit update` (from an agent without a terminal: `python3 qa/update_installed.py`), then `bash qa/run_installed_all.sh <version>`, which runs the installed-product + Frontend/UX QA (`python qa/run_installed_qa.py`), the 2-container Podman Remote Server QA (`bash qa/podman_remote_qa.sh`), the minor errors on the installed package (M5a: the matrix with `--only minor` from `git archive v<ver>` and `LEAFGIT_LIB=/usr/lib/leafgit`) and read-only on the author's machine (M5b: `tests/qa/minor_real.py`, see [MINOR.md](MINOR.md)), the "Installed" column ([FLOWS.md](FLOWS.md)), and the evals on the installed package (`LEAFGIT_LIB=/usr/lib/leafgit LEAFGIT_PYTHON=/usr/bin/python3 LEAFGIT_REPO=<repo>`), and record all results in [RUNS.md](RUNS.md).

Branch process: worktrees are never pushed to GitHub; merge into `dev`, then push `dev`; `main` only takes a `dev` → `main` PR when CI is green and the user asks for a release. The agent on the `main` branch reviews and releases; do not merge into `main` yourself.

## 4. What "100%" means (and does not mean)

| Layer | Measured by | Meaning |
|---|---|---|
| Lines and branches of `leafgit/` | `pytest` (100% gate) | Every line and every branch runs at least once |
| Commands, routes, MCP tools, page handlers | `run_matrix.py` | Every item has at least one case, including a success case and a refused case |
| External services (host Firefox, `zenity`, `sudo dnf`, `ssh`, `gh`, `overleaf`, `notebooklm`) | Fakes in the tests and sandbox | Runs against the fakes, not for real |
| Real accounts | Manual checks on request (see RUNS.md) | Only on test projects/notebooks |
| Connecting two machines over SSH | `bash qa/podman_remote_qa.sh` (v1.20+) | Real SSH + relay tunnel between `leafgit-qa-host` and `leafgit-qa-client` Podman containers on an isolated bridge network |
| Frontend visual & UX ergonomics | `python qa/run_installed_qa.py` (v1.20+) | Viewport overflow (`1440×900`, `1280×800`), Dark/Light theme switching, popover/modal behavior, terminal keyboard isolation, screenshots for visual audit |
| Stress, concurrency, chaos & resource soak | `python qa/run_stress_qa.py` (v1.27.2+, CI `stress-qa`) | `S01` 32-thread 500-req HTTP/SQLite storm, `S02` 20-client WebSocket fan-out, `S03` 10× rapid AI Stop with 0 zombie grandchildren, `S04` 10× PTY churn + `LEAFGIT_WORKTREE_ID` check, `S05` 200-file LaTeX + Revise Dual-PDF + Advisor ZIP, `S06` project lifecycle & vanished-dir recovery, `S07` RSS & FD soak gate |

No measurement proves that "no combination of actions was missed" or that "no bug remains". A report must say clearly what was checked, which bugs were found and what was not checked; do not promise "100% bug-free".

## 5. Safety rules when testing on real accounts

- Write only to the Overleaf project `test`, a test notebook the user picked, and `leafgit-test*` repos. The accounts hold real work right next to them.
- A "must be refused" case uses a made-up ID and must come after a precondition that has been verified. A refusal case that is not refused does the real thing (a test paper was once linked to a real project by mistake; it was undone in time).
- Check the installed package on the real one in the `ai-agents` toolbox. Temporary Podman containers are allowed **only** for the isolated 2-container Remote Server network QA (`qa/podman_remote_qa.sh`), which must clean up its containers and network on exit. Clean up after any local build.
- Never write a token, cookie or password into a log or document.
- No force push (`--force`), and never delete or overwrite something you have not looked at.

## 6. Pitfalls met while writing and running tests

- The toast recorder drops consecutive duplicate toasts: each case starts with a `''` marker, and `home()` resets `toast_mark=0`.
- xterm loads late: wait for `window.XtermTerminal`. The drawer is already open. The chat timeline redraws on polling: insert the element and click it in the same `evaluate`.
- A synchronous Playwright route handler must be a real function or a `lambda`.
- Background jobs (open project) race: use `_settled(api)`, then expect 202 and then the error.
- `index.lock` is held right after a status refresh: `git --no-optional-locks` in `run_raw`.
- CI has no git identity: the sandbox sets the environment variables; CI needs `latexdiff`.
- A branch that depends on the machine (e.g. whether `agy` is installed) punches a hole in coverage on CI: test it with a prepared test that does not depend on the environment.
- Code inside embedded strings (`remote_bridge.py`) cannot be imported; do not count it as module functions.
- A script that edits files with `assert` stops if `ruff format` has changed the string: read again before replacing.
- Running evals on the installed package may hit the 5-hour limit of the Pro plan: that is not a product bug; wait and run the rest again.
- Evals: the command is `coder-eval` (with a hyphen); it needs `TELEMETRY_ENABLED=false`; the directory option is `--run-dir`.

## 7. What to do when a bug is found

1. Record it in [BUGS.md](BUGS.md): the next Q code, the case (its code in FLOWS), the severity (A data loss or security hole, B broken feature, C confusing or display).
2. Fix it with a test that keeps it from coming back (keeping the 100% gate) and a matrix case if it is a new surface. A minor error (the feature works, a detail is wrong) also becomes a row in its class of [MINOR.md](MINOR.md), so the whole class is checked from then on.
3. Push `dev`, wait for CI to be green, propose a release.
4. After `lgit update`, run that case again and the **whole** "Installed" column on the same version.
5. Done when every case is `PASS` on the same release and no bug remains open.

## 8. Hunting bugs before a release (from 1.38.0)

Tests say that what somebody thought of still works. A hunt looks for the rest, one method per round; it ends after two rounds in a row, with different methods, that find no level A or B bug.

| Method | Finds |
|---|---|
| One area per worker, reading the code and reproducing each suspicion | wrong assumptions inside one module |
| Two writers at once, kill at any moment, full disk, broken state files | lost updates, half-written files |
| The same request through page, MCP and terminal, in main and in a worktree | front ends that disagree |
| Random sequences of actions with a model of what must hold | orders nobody thought of |
| **The last release's tests, unchanged, on the new code** (unit, CLI, API, browser) | fixes that changed a stable feature |
| **State made by the last release, read by both versions**, every GET answer compared | upgrades that lose or change data |

Rules: no fix without a reproduced failure; old tests stay as they are, and one that has to change is explained in the commit; each fix is read by somebody else before it is merged; workers own separate files.
