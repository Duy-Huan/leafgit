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
| Web IDE E2E | `python tests/e2e_playwright.py --screenshots-dir <dir>` (needs `pdflatex`, `playwright install chromium`) | The main flows in a real browser | Every step PASS |
| Matrix | `python tests/qa/run_matrix.py --out matrix-report --doc qa/TEST_MATRIX.md` | Every `lgit` command, HTTP/WS route, MCP tool and page `on*` handler/listener is reached by at least one case (measured by running) | 0 failing cases, 0 missing items. A missing item fails the job |
| Installed Product + Frontend/UX QA (v1.20+) | `python qa/run_installed_qa.py --screenshots-dir <dir>` | Real `/usr/bin/lgit` binary (RPM), isolated `LEAFGIT_CONFIG_DIR`: functional logic, real PDF/thesis compile, 5-provider live scanner, PTY terminal + keyboard isolation, layout overflow (`1440×900` & `1280×800`), Dark/Light theme, UX ergonomics, 0 console/page/5xx errors | Every check PASS, 0 console/page/5xx errors |
| Remote Server Network QA (v1.20+) | `bash qa/podman_remote_qa.sh` | Real SSH + relay tunnel between two independent Podman containers (`leafgit-qa-host` & `leafgit-qa-client`) over an isolated Podman network (`leafgit-qa-net`), testing direct-host (`toolbox=""`) install, remote project listing, API proxy, and clean teardown | Every check PASS, containers & network cleaned up |
| Agent eval | `coder-eval plan tests/evals/tasks/*.yaml` (costs no tokens); `coder-eval run ...` needs a signed-in `claude` or `ANTHROPIC_API_KEY` / `CLAUDE_CODE_OAUTH_TOKEN` | A real agent uses `/ask`, the chat agent, MCP and skills within their limits | CI only runs `plan`. Running for real is a manual check on the installed package |
| Manual checks on the installed package | Follow [FLOWS.md](FLOWS.md), record in [RUNS.md](RUNS.md) | Real accounts, host Firefox, `sudo dnf`, laptop over SSH | Every case `PASS` on the same version |

CI (`.github/workflows/ci-cd.yml`) runs: lint + mypy, pytest, E2E, the matrix, the RPM build, install/run/remove of the RPM in `fedora-toolbox:45`, and the agent eval plan. The matrix and test jobs need `latexdiff` in CI.

### The matrix (`tests/qa/`)

- `sandbox.py`: isolated directory, fake accounts, no network; `git()` sets `GIT_*_NAME/EMAIL` itself.
- `cli_cases.py`, `api_cases.py`, `ui_cases.py` + `ui_flows.py` + `ui_kit.py`: CLI cases, HTTP/WS/MCP cases, Playwright cases. `qa_server.py` runs the test server.
- Coverage is measured by running: the `x-qa-route` header for routes, spies on the MCP tools, and a recorder of browser events checked against the `on*` handlers and listeners in `index.html`.
- Add a new command, route, MCP tool or handler and the matrix reports a missing case: add a case to the right file and run again.

## 3. Release gate

A release may be proposed only when all six items hold:

1. `ruff` and `mypy` clean; `pytest` at 100% of lines and branches.
2. Matrix: 0 failures, 0 missing; E2E PASS.
3. CI on `dev` green in every job (including installing the RPM in a toolbox).
4. The version matches in `pyproject.toml`, `leafgit/__init__.py` and `FastAPI(...)` in `leafgit/web/app.py`.
5. `qa/TEST_MATRIX.md` regenerated and committed; related documentation (`docs/`, `CLAUDE.md`) matches the change.
6. After the release: `lgit update`, then run the installed-product + Frontend/UX QA (`python qa/run_installed_qa.py`), the 2-container Podman Remote Server QA (`bash qa/podman_remote_qa.sh`), the "Installed" column ([FLOWS.md](FLOWS.md)), and the evals on the installed package (`LEAFGIT_LIB=/usr/lib/leafgit LEAFGIT_PYTHON=/usr/bin/python3 LEAFGIT_REPO=<repo>`), and record all results in [RUNS.md](RUNS.md).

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
- Code inside embedded strings (`remote_bridge.py`, `orca_pool.py`) cannot be imported; do not count it as module functions.
- A script that edits files with `assert` stops if `ruff format` has changed the string: read again before replacing.
- Running evals on the installed package may hit the 5-hour limit of the Pro plan: that is not a product bug; wait and run the rest again.
- Evals: the command is `coder-eval` (with a hyphen); it needs `TELEMETRY_ENABLED=false`; the directory option is `--run-dir`.

## 7. What to do when a bug is found

1. Record it in [BUGS.md](BUGS.md): the next Q code, the case (its code in FLOWS), the severity (A data loss or security hole, B broken feature, C confusing or display).
2. Fix it with a test that keeps it from coming back (keeping the 100% gate) and a matrix case if it is a new surface.
3. Push `dev`, wait for CI to be green, propose a release.
4. After `lgit update`, run that case again and the **whole** "Installed" column on the same version.
5. Done when every case is `PASS` on the same release and no bug remains open.
