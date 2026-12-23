# LeafGit QA / QC

This folder is the single source for how LeafGit is tested. A new agent (cleared session, new machine) only needs to read this folder and `CLAUDE.md` to know what to run, where to run it, and what counts as passing.

## Read in this order

| File | Content | When to read |
|---|---|---|
| [STANDARD.md](STANDARD.md) | The standard: test layers, the command for each layer, the release gate, safety rules, pitfalls met | Always read first |
| [FLOWS.md](FLOWS.md) | The list of user flows (F01…) and branch groups (I02…X01) to check, including error paths | When planning manual checks or adding cases |
| [MINOR.md](MINOR.md) | Minor errors (the feature works, a detail is wrong): the classes M1-M5, their oracles, how to run them on the installed package and read-only on the author's machine, how to add a row | Before a release, and whenever a small bug is found by hand: it becomes a row in its class |
| [TEST_MATRIX.md](TEST_MATRIX.md) | Every CLI, HTTP/MCP and Playwright case. **Generated**, never edit by hand | When you need to know which cases exist |
| [RUNS.md](RUNS.md) | History of the runs by date and release, including results on the installed package | When you need to know what was checked last time and what is missing |
| [BUGS.md](BUGS.md) | Bugs found (Q01…), severity, status, open bugs | When you hit a bug: check whether it is known; when recording a new one |

Test suite source: `tests/` (pytest), `tests/qa/` (CLI + API/MCP + Playwright matrix), `tests/evals/` (agent evals), `tests/e2e_playwright.py` (E2E).

## The quickest way to start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,e2e]" && playwright install chromium
ruff check . && ruff format --check . && mypy leafgit
pytest                                              # must reach 100% of lines and branches
python tests/qa/run_matrix.py --out matrix-report --doc qa/TEST_MATRIX.md   # includes the `minor` surface
# Minor errors, read-only on the author's machine with the installed package (qa/MINOR.md, M5b):
python3 tests/qa/minor_real.py --lgit-bin /usr/bin/lgit
# Real-product 7-Pillar UX Certification QA (100% PASS gate, runs against installed /usr/bin/lgit):
python qa/run_installed_qa.py --expected-version <ver> --screenshots-dir /tmp/qa-shots --report-html /tmp/qa-shots/report.html
# Real-network Remote Server QA (v1.20+, 2 isolated Podman containers):
bash qa/podman_remote_qa.sh
# Cross-distro Ubuntu .deb & Fedora RPM clean uninstall/reinstall QA (v1.24+):
bash qa/podman_deb_qa.sh
bash qa/podman_lifecycle_qa.sh
```

Running the matrix changes `qa/TEST_MATRIX.md`: commit it together with the code change.

## Record-keeping conventions

- Every meaningful run (before a release, a release, an installed package) adds an entry at the end of [RUNS.md](RUNS.md): date, version, where it ran, numbers, bugs found.
- Every bug adds a row to [BUGS.md](BUGS.md) with the next `Q` code, plus a test that keeps it from coming back.
- Never write a token, cookie or password into any file here.
