# HANDOFF: continue LeafGit on another machine

Where the work stands, and what the repository does not tell by itself. It is updated with every release and whenever work stops halfway, so that a person or an agent on another computer can go on from a fresh clone. This repository is public: no names of private projects, paths, account IDs or keys belong here.

**Version in this tree:** 1.38.2
**Updated:** 2026-12-26

## Where things stand

- **1.38.0** gives Skills and Reviews their own tabs and makes a paper's `skills/` a live tree that follows the chat's worktree (`docs/releases/v1.38.0.md`). It also adds the thesis skills (`10-leafgit-thesis`), Skill auto, QR links and a LAN that is closed until shared, and fixes the 233 bugs of the bug hunt (BH series in `qa/BUGS.md`). It is released (GitHub and npm), and its installed package was checked: the last entry of `qa/RUNS.md`.
- **1.38.1** fixes four things the CI runs of 1.38.0 found: BH274 (a stale branch name), BH275 (`database is locked` on the first start), BH280 (a closed Edit with AI opening again) and BH281 (a model picked while a chat loads). It is released.
- **1.38.2** makes the chat's permission levels keep their limits (BH276, BH277: the author chose to limit agy too), shares pinned skills between tabs (BH278) darkens three faint texts (BH279) and keeps a file opened during a reload (BH282). It covers the four chat flows that the hunt of 1.38.0 had only in part. It is released (GitHub and npm), and its installed package was checked: the last entry of `qa/RUNS.md`.
- **1.37.0** closes review comments (author's buttons, and `resolve_review_item` for agents), runs `/compact` in the chat, shows the real context and hides the merge buttons once main holds a worktree's changes (`docs/releases/v1.37.0.md`). It is released (GitHub and npm), and its installed package was checked: the last entry of `qa/RUNS.md`.
- No feature is half done. No branch other than `dev` and `main` holds work that is needed.

## Next

1. Nothing is agreed for the next version. The author sees LeafGit as feature complete after 1.38.0: from now on fix what is big (lost work, security, a flow that cannot be finished).
2. Open points, none of them blocks a release:
   - The context of Codex and agy chats was read from recorded formats; try it once with a signed-in Codex, together with the permission levels of the chat.
   - Gemini's **Approve for me** maps to `yolo` (no limit). It was not installed here, so it was left as it is.
   - The revision skills were tried on one scratch paper of two pages. A real paper with real reviews has not been tried; a review with private parts removed would help.
   - `ref_check` finds about two thirds of the copied sentences in which every third word was changed, and none with every second.
   - A PDF downloaded from IEEE Xplore with a paid account, dropped into References, has never been tried. Only the author can do that.
   - Do exported experiment results of a paper belong in `materials/` (which `lgit repo check` calls a loose folder) or in `others/`? The author has not decided.
   - `ref_check` does not judge the truth of a sentence with neither a citation nor a number (it only compares the wording), although it may speak about the paper before it ("Its authors ignore the cost"). A review by an agent finds such sentences; should the check do so too?
   - Agents open with a question about the ideas now, but in our runs they never went on from an answer with `after`. Watch whether they need it.
   - Not tried by hand: the VS Code extension in a desktop VS Code; Sessions, Orchestra, Skills, Reviews and Issues in Firefox, Safari and on a phone.
3. The matrix failed often on CI while 1.38.1 was published. Real bugs behind it were fixed (BH280, BH281); the rest were cases that acted before the page was ready. To find such cases here, run the UI part on two cores: `taskset -c 0,1 python tests/qa/ui_cases.py <out.json>`. A case that fails on CI is read in its log before the job runs again.
4. Found by the bug hunt and left open, all minor:
   - A folder that became a file leaves an empty folder on Overleaf; an ignored PDF changed there is not reported.
   - `write_latex_file` may write `.agents/submissions.yaml`, `.mcp.json` and `.vscode/settings.json`.
   - A killed Git may leave `.git/index.lock`.
   - A second tab keeps an old lock badge, PDF preview or review state until it is reopened; an entry written straight into the `.bib` shows after a reload.
   - In the chat: a message about undo stays after its worktree is deleted, a rename does not show in other tabs, the turn timer restarts after a reload, a failed popup turn stays, and Escape outside the box does not stop a turn.
   - Slides and the export ZIP always use main, also with a worktree open.

## Set up a new machine

LeafGit is developed and used inside a Fedora Toolbx. Python 3.12 is what CI uses (3.11 at least).

```bash
gh auth login && gh repo clone Duy-Huan/leafgit && cd leafgit && git switch dev
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,e2e]" && playwright install chromium
sudo dnf install poppler-utils tmux latexmk texlive-scheme-medium texlive-latexdiff texlive-chktex
ruff check . && ruff format --check . && mypy leafgit && pytest
```

- Publishing needs nothing on this machine: the npm token is a secret of the GitHub repository.
- Packages are built by CI. To build one here: Node 22, `nfpm` (the pinned version is in `.github/workflows/ci-cd.yml`), then `packaging/build_rpm.sh`.
- The installed product: take the RPM of the latest release, `sudo dnf install ./leafgit-<version>-1.noarch.rpm`, later `lgit update`.
- Sign in again on the new machine, in LeafGit's Settings > Accounts: GitHub, Overleaf, NotebookLM. Sign-ins, `~/.config/leafgit` and the PDFs in `.ref/` stay on the old computer on purpose. `lgit ref pull` fetches the open PDFs of a paper again.
- Papers are repositories of their own: clone them and `lgit register <folder>`, or use the account sync of the paper list.

Then read, in this order: `CLAUDE.md` (rules and architecture), `qa/README.md` and `qa/STANDARD.md` (how it is tested), `docs/ARCHITECTURE.md`.

## How work goes out

```
worktree branch (local) --merge--> dev (pushed, CI) --pull request--> main (CI) --> tag, GitHub Release, npm
```

**1. Develop in a worktree.** Its branch is never pushed.

```bash
git fetch origin && git worktree add -b <name> ../<name> origin/dev && cd ../<name>
python3 -m venv .venv && source .venv/bin/activate && pip install -e ".[dev,e2e]"
```

Every bug fixed gets a test and a row in `qa/BUGS.md`. A new command, route, page handler or MCP tool also needs a case in `tests/qa/`.

**2. Make it a version.** The number stands in `pyproject.toml`, `leafgit/__init__.py`, `packaging/npm/package.json` and `FastAPI(version=...)` in `leafgit/web/app.py`. Write `docs/releases/v<version>.md` (it becomes the text of the GitHub release) and bring this file up to date. Tests fail without either.

**3. Check it from source** (`qa/STANDARD.md`, section 3), then note the numbers in `qa/RUNS.md`:

```bash
ruff check . && ruff format --check . && mypy leafgit && pytest       # 100% of lines and branches
python tests/qa/run_matrix.py --out matrix-report --doc qa/TEST_MATRIX.md
python tests/e2e_playwright.py --screenshots-dir /tmp/shots
python qa/run_stress_qa.py
```

**4. Merge into `dev` and push.** The branch must contain the newest `dev`, so that this is a fast-forward. No force push, and no push while a pull request `dev` -> `main` is open.

```bash
git fetch origin && git rebase origin/dev        # in the worktree, before the checks if dev has moved
git push origin HEAD:dev && gh run watch         # CI: about 15 minutes, every job must be green
```

A job that fails once for no visible reason may run again (`gh run rerun <id> --failed`). If it fails twice, or shows a race, it is a bug.

**5. Merge `dev` into `main`.** Only through a pull request, only from `dev` (a CI job refuses other branches), only when its checks are green, with a merge commit. With several agents at work, the one in the main checkout does this.

```bash
gh pr create --base main --head dev --title "Release <version>" --body-file docs/releases/v<version>.md
gh pr checks --watch && gh pr merge --merge
```

**6. The release makes itself.** The push to `main` runs CI again, and its last job, "Auto Tag & GitHub Release", does the following. Nothing of it is done by hand.
   - It makes the tag `v<version>`, unless that tag exists. So a merge without a new version publishes nothing.
   - It makes the GitHub release with the RPM, two `.deb` (amd64, arm64), the Windows installer and `SHA256SUMS`, five files in all.
   - It publishes `@winxkin/leafgit` to npm with the repository secret `NPM_TOKEN`. Without the secret it skips this and says so in its log. By hand, signed in to npm: `gh run download <id> -n leafgit-package-npm && npm publish winxkin-leafgit-<version>.tgz --access public`.

```bash
gh release view v<version> --json tagName,assets -q '.tagName, .assets[].name'
npm view @winxkin/leafgit version                # the registry may need a few minutes
```

**7. Update the installed product and check it.**

```bash
lgit update                                      # an agent without a terminal: python3 qa/update_installed.py
bash qa/run_installed_all.sh <version>
```

Add the results to `qa/RUNS.md`, bring this file up to date, and push both to `dev`. They reach `main` with the next version.

**8. Clean up.** `git worktree remove ../<name> && git branch -d <name>`, and remove the images that the podman test leaves (`podman images | grep leafgit-qa`).

The author has allowed releases without asking again once every check is green.

## What the author decided

The reasons are in `CLAUDE.md`; these are the ones that are easy to break by accident.

- **NotebookLM is the agent's tool.** Guidance shows how one can think with it and prescribes no steps, no number of questions and no plan for the text. A plan with a fixed pipeline was turned down. LeafGit checks the result instead, and only the author accepts a sentence that a paper does not support.
- **Only papers in `refs.bib`** are used for a literature review. No search for new ones.
- **`.ref/` stays on the computer**: never on GitHub, never on Overleaf.
- **The skills from the author's own collection keep their text.** A test names the six that the author had rewritten in 1.35, and the one that was merged into `09-revision` in 1.36. LeafGit's additions go into a `LEAFGIT.md` beside the skill. The group `10-leafgit-thesis` (1.38) was rewritten at the author's request from their draft: it guides thinking, sets no page counts or quotas, and builds on the other groups.
- **Nothing is created, linked, unlocked or deleted for the author by an agent**: GitHub repositories, Overleaf projects, notebooks.
- **Tests with real accounts** use only the test resources (the Overleaf project `test`, the notebook `leafgit-test`, repositories `leafgit-test*`), and invented IDs where a refusal is expected. No containers are left behind.
- Reports to the author are short and in Vietnamese; the repository is in English.

## Traps

- In `leafgit-test` the sources `[citekey] …` belong to the tests of `ref_check` (`tests/qa/claims/`); other sources there do not.
- NotebookLM refuses a question of more than about 5,300 bytes, or 4,300 in Vietnamese (`ASK_BYTES`). `notebooklm ask --new` deletes the author's conversation: never use it.
- The matrix on the installed package runs with a copy of its library without the bundled tools, so that the fakes are used. `qa/run_installed_qa.py` covers those tools.
- Do not edit the tree while the tests or the matrix run on it. Copy it first.
- `/tmp` is empty after a restart. Anything worth keeping goes into the repository.
