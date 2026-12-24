# Minor errors

A minor error is one where the feature works but a detail is wrong:
- the wrong list shows;
- a late answer undoes a click;
- Git's raw "fatal:" reaches the author;
- a folder that disappeared gives a 500.

The other layers do not look for these:
- the matrix checks that every command, route and handler is *reached*;
- the audit checks layout and console errors.

This file says how LeafGit looks for minor errors. It is part of the release gate ([STANDARD.md](STANDARD.md) §2 and §3).

The rule: **a minor error found by hand becomes a row in the class it belongs to**, so the whole class is checked from then on, not just the one place.

## Classes and their oracles

| Class | What is checked | Oracle (what must hold) | Found it first |
|---|---|---|---|
| M1 chat box | Each trigger (`/`, `@`, `?`, `!`), in each place (start, after a space, inside a word, on a new line, caret in the middle), for each agent (claude, codex, agy, ollama), then Enter on the first item | `/` lists the agent's own skills (from its skill folders), everywhere. `/` lists the CLI's commands only at the very start, and Ollama has none but `/leafgit-ask`. `/` never lists LeafGit's skills: those are under `@`, everywhere. After a pick, `/name ` stands where the `/` was and the rest of the text stays. A bare `?` or `!` lists the items or says why there are none | MN01, MN14 |
| M2 late answers | Every panel, Settings section, modal and the compile menu is opened while every GET answers 800 ms late. Every visible control with an id is changed meanwhile | No control goes back to the old value once the answers land. It is differential: a control that also goes back with prompt answers (one change resetting another) is not blamed. The PDF page box shows the page in view, so it is checked while it is typed in instead. The same for an old copy: a place opened from a list is a line of the file as it is on disk (UI flow `reference_pdfs`) | NC06, NC07, MN11 |
| M3 raw text | The visible text of every panel and modal opened by M1 and M2, every toast, the output of every M4 command and the body of every M4 route | No traceback, `fatal:`, `[object Object]`, standalone `undefined`/`NaN`, raw `{"detail": …}` or escaped HTML (`&lt;`). The author's own text is not scanned: editor, terminal, inputs, rendered chat No word is lost either: a name, a title or LaTeX with `[brackets]` is printed whole by the commands in `NAMING` | NC09, MN09 (installed package only), MN10 |
| M4 degraded states | Read-only commands (`status`, `project list`, `info`, `skills list`, `bib list`, `materials list`, `issue list`, `worktrees`, `repo check`, `ref list`) and routes (`/api/projects`, `/api/git/status`, `/api/skills`, `/api/agent/skills`, `/api/files`, `/api/worktrees`, `/api/refs`), with the active project being: a missing folder, a folder that is no Git repository, a repository without commits, a detached HEAD, a broken `sync_state.json`; and with a broken `projects.yaml` | A sentence, exit 0 or 1, no 5xx, nothing from M3. A folder LeafGit refuses to register is refused in words | NC05, NC09 |
| M5a installed | M1 to M4 against the installed package | As above | |
| M5b author's machine | `tests/qa/minor_real.py`: a pinned list of read-only commands, and, with `--url`, GETs to a server that is already running, with the author's real configuration | As M3 and M4. It writes nothing; `tests/test_qa_minor_real.py` pins both lists | NC09 |

The patterns of M3 live in `tests/qa/raw_text.py`. Intended exceptions go in `RAW_EXPECTED` there, and controls that are meant to reset go in `LATE_EXPECTED` in `tests/qa/minor_cases.py`. Each exception needs a comment saying why.

## How to run it

```bash
# From source (part of the whole matrix; also alone):
python tests/qa/run_matrix.py --out D --only minor
python tests/qa/minor_cases.py D/minor.json --only M1          # one class

# M5a: the installed package, from the release's own tests
git archive v<ver> | tar -x -C /tmp/src && cd /tmp/src
LEAFGIT_LIB=/usr/lib/leafgit PYTHONPATH=/usr/lib/leafgit <venv>/bin/python \
    tests/qa/run_matrix.py --out /tmp/m --only minor

# M5b: the author's machine, read-only (add --url when `lgit up` runs)
python3 tests/qa/minor_real.py --lgit-bin /usr/bin/lgit --report-json /tmp/minor-real.json
```

## Adding a row

- **A new trigger or menu in the chat box:** add it to `TRIGGERS` and to `expect_menu()`.
- **A new agent:** add it to `PROVIDERS` and `AGENT_FOLDERS`, and give the sandbox a fake skill for it (`AGENT_SKILLS` in `tests/qa/sandbox.py`).
- **A new panel, Settings section, modal or menu:** M2 needs nothing for a panel or modal listed in `ui_audit.py`, or for a Settings section in `SETTINGS_SECTIONS`. Add any other opener to `late_answers()`.
- **A new read-only command or route:** add it to `READ_COMMANDS` and `DEGRADED_ROUTES`. Add it to M5b only if it never writes, and pin it in the test.
- **A new degraded state:** add it to `degraded_states()`.

A bug found by this surface goes in [BUGS.md](BUGS.md) with the prefix `MN`:
- severity C;
- severity B when a wrong action follows, as in NC07, where Remove took the wrong project.

Each run goes in [RUNS.md](RUNS.md).

## What it does not cover

- Wording and tone, beyond the raw-text patterns. Those are judged by reading the screens.
- Controls without an id, and controls that only appear after their answer, in M2.
- Menus opened by a click inside a panel, in M2. Only the openers listed above are covered.
- The real agents' behaviour after a pick, such as whether Claude uses a skill named mid-message. That is checked by hand on the installed package (see the release notes).
