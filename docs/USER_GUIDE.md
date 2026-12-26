# LeafGit User Guide

LeafGit (`lgit`, also installed as `leafgit`) is a tool for writing LaTeX papers and theses on your own computer, with a Web IDE, a command line and tools for AI agents. This guide is for a new user. Daily use needs only the **Quick start** section; the rest is reference.

## Overview

**The problem.** Writing a paper often means choosing between two things. Overleaf is easy to share with co-authors, but your data, scripts, review comments and AI agents live elsewhere, and the free plan has no Git sync. A local repository gives you Git, your own TeX Live and your own tools, but then your co-authors' Overleaf copy drifts away from yours.

**What LeafGit does.** Each paper is an ordinary Git repository on your machine. LeafGit keeps it in step with GitHub and with an existing Overleaf project (free plan), compiles it with your TeX Live, and lets AI agents (Claude Code, Antigravity `agy`, Codex) work on it with rules about what they may do. Data, notes and agent files stay in the repository and never go to Overleaf.

**Who it is for.** Students, researchers and authors who write in LaTeX on Linux (Fedora in a Toolbx, Debian or Ubuntu), macOS or Windows (through WSL2), want to keep working with co-authors on Overleaf, and want Git history and AI help.

**What it is not.** LeafGit creates nothing on GitHub, Overleaf or NotebookLM unless you ask for it (a tick in the Web IDE, a confirmation in a terminal), and never deletes anything there. It uses unofficial tools to reach Overleaf and NotebookLM; when those break, writing, compiling and Git keep working. A Toolbx is not a sandbox: LeafGit, its web terminal and the agents have the rights of your user.

## Install

Every GitHub release has one package for each system. Take yours:

| System | File |
|---|---|
| Fedora (in a Toolbx) | `leafgit-<version>-1.noarch.rpm` |
| Debian 12 or newer, Ubuntu 24.04 or newer, and their derivatives | `leafgit_<version>_amd64.deb` or `_arm64.deb` |
| macOS | `leafgit-<version>-macos-arm64.pkg` (Apple silicon) or `-x86_64.pkg` (Intel) |
| Windows 10 or 11, through WSL2 | `leafgit-<version>-windows-setup.exe` |

`SHA256SUMS` on the release lists the checksum of each. None of the files is signed: signing needs paid accounts.

### npm (Linux and macOS)

Needs Node.js 18+ and Python 3.11+ on `PATH`. On first run, `lgit` sets up its own Python virtual environment in `~/.local/share/leafgit/npm-venv/`:

```bash
npm install -g @winxkin/leafgit
lgit up
```

### Debian and Ubuntu

```bash
sudo apt update
sudo apt install ./leafgit_*_amd64.deb
lgit up
```

apt installs TeX Live and the other programs; LeafGit's Python libraries come inside the package. The folder window needs `zenity` and the browser sign-ins need Firefox (on Ubuntu the snap Firefox may refuse LeafGit's profile folder; a Firefox from Mozilla's own apt repository works).

### macOS

One line, which downloads the newest installer, checks its sha256 and asks for your password:

```bash
curl -fsSL https://github.com/Duy-Huan/leafgit/releases/latest/download/install-macos.sh | bash
```

Or download the `.pkg` and open it. macOS blocks an unsigned installer the first time: open **System Settings → Privacy & Security** and press **Open Anyway** next to its name, then open it again.

LeafGit brings its own Python. The rest comes from Homebrew and MacTeX:

```bash
brew install node git git-lfs gh ripgrep tmux poppler
brew install --cask mactex-no-gui      # TeX Live; for BasicTeX also: sudo tlmgr install latexmk
```

Sign-ins use Firefox from the Applications folder. The VS Code tab is not available on macOS yet.

### Windows (WSL2)

There is no native Windows version: LeafGit runs inside WSL2 and you use it from Windows.

1. If WSL is not set up, open PowerShell as administrator, run `wsl --install` and restart.
2. Run `leafgit-<version>-windows-setup.exe`. SmartScreen warns about an unsigned program: press **More info**, then **Run anyway**.
3. The setup uses your Ubuntu 24.04+ or Debian 12+ distribution, or installs Ubuntu 24.04 (type your new user name and password, then `exit`), and installs the `.deb` in it.
4. Open a new terminal: `lgit up`, then browse to <http://127.0.0.1:8765> in Windows.

The `lgit` command in Windows runs inside WSL, in the folder you are in. Keep papers inside WSL (for example `~/papers`): Git and TeX are much slower on `C:`. Sign-ins use the Windows Firefox. WSL may stop an idle distribution; if the page stops answering, run `lgit up` again and keep a WSL window open.

### Fedora

LeafGit is an RPM installed **inside a Fedora Toolbx**, next to your agent CLIs. Nothing is installed on the host.

Download `leafgit-<version>-1.noarch.rpm` from the project's GitHub Releases, then:

```bash
toolbox enter ai-agents                   # your toolbox, for example the one with claude and agy
sudo dnf install ./leafgit-*.noarch.rpm
lgit up                                   # Web UI: http://127.0.0.1:8765
```

- `lgit up [--port N]` starts the server in the background, on `127.0.0.1` only. `lgit down` stops it (after a running sync), `lgit logs [-f]` shows its log.
- It does not start by itself after a reboot: run `lgit up` again.
- `lgit info` (also **Settings → Info**) shows the versions of LeafGit, TeX Live, plugins, tools and agents.
- `dnf` pulls in what LeafGit needs, including TeX Live. The toolbox sees `/home`, `/mnt` and `/run/media` as the host does.

## Sign in

Open the Web UI, press **⚙** (Settings), then **Accounts**, and use **Sign in with Firefox** for each service you need. All of them are optional.

| Service | Command | How |
|---|---|---|
| GitHub | `lgit auth github` | `gh auth login` with a device code; LeafGit uses your own `gh` and Git settings. `--logout` signs out of both |
| Overleaf | `lgit auth overleaf` | The host's Firefox with a profile of LeafGit's own. You can instead pass `--cookie` with your `overleaf_session2` cookie |
| NotebookLM | `lgit auth notebooklm` | The same Firefox profile |

`lgit auth status` shows what is signed in, with secrets masked. Sessions are stored outside your papers.

### Your papers on every computer

Your GitHub sign-in can also be your LeafGit account. `lgit account setup` (or **Set up** under Settings > Accounts) uses a private repository `<you>/leafgit-config`, creating it after you confirm; a repository that is not private is refused. `lgit account sync` (**Sync account**) then shares the list of your papers (name and GitHub repository) and your own templates. It never holds a cookie, token or path.

On a new computer, sign in to GitHub, set up and sync: LeafGit lists the papers that are not there yet, and you add each one with `lgit new <name> --github <owner>/<repository>` or New Project. A sync removes nothing on either side, and a template that differs between two computers stays as it is on each. `lgit account off` stops using the account on this computer.

## Quick start

Once per machine: **Install**, `lgit up`, **Sign in**.

Once per paper, with a new paper:

```bash
lgit new my-paper --template article --parent ~/papers
lgit link overleaf -p my-paper      # optional: pick an existing project, locks it
```

or with a paper you already have:

```bash
cd ~/papers/my-paper
lgit register --name my-paper
lgit repo init                      # adds only what is missing
lgit link overleaf -p my-paper
```

Daily:

```bash
lgit ps                             # which papers exist and which changed
lgit sync -p my-paper               # before writing
#   write in the Web UI, in your editor, or with an agent
lgit compile -p my-paper
lgit sync -p my-paper               # after writing
```

When you give work to an agent, name the project (`-p my-paper`) and ask it to read `AGENT.md`.

## Web interface

Open `http://127.0.0.1:8765` while the server runs (`lgit ui` runs it in the foreground instead).

- **Left bar:** **IDE**, **Git & Sync**, **VS Code**, **Research** (References, NotebookLM) and **Agents** (Sessions, Orchestra, Skills, Reviews, Issues, Memory, MCP tools). `Ctrl+\` or the ☰ button hides it.
- **Header:** the project name (switch paper or server), **+ New Project**, **▶ Compile**, **⇄ Sync**, **⚙** Settings. **Accounts**, **?** Help, the command palette (`Ctrl+K`) and the theme switch are there too, behind **⋯** when the window is narrow.
- **IDE:** file tree (**Files** or `Ctrl+B`), editor, PDF. The **LaTeX | Both | PDF** buttons choose what is shown. Widths and modes are remembered by the browser.
- **Upload:** the Upload button, or drag files and whole folders from your computer onto the tree or onto one of its folders (the target is outlined). A folder keeps its structure. A name that already exists is replaced only after you confirm. On a public repository an uploaded file becomes public at the next push.
- **Help** (the **?** button) has two tabs. **Commands & skills** lists every chat command and skill, with what it does and when to use it, including the paper's own skills (also `lgit help [name]`). **User guide** is this guide, with a table of contents and a search box (also `lgit guide`, then `lgit guide <section>`, for example `lgit guide sync`).

## Projects

A project is a Git repository registered with LeafGit.

### Create a paper

Use **+ New Project** in the header, or:

```bash
lgit new NAME [--template article|ieee|thesis | --from-zip FILE | --from-overleaf ID]
              [--parent FOLDER] [--language en|vi] [--no-memory] [--save-template NAME]
```

- Give exactly one source. Without one, `lgit new` lists the templates.
- **Templates:** `article`, `ieee` (conference), `thesis`, and the LeafGit templates (tag `leafgit-templates`): `leafgit-ieee-conf-50-50` (IEEE Signal Processing Society conference, two columns, with review modes), `leafgit-ieee-journal-50-50` (journal, two columns), `leafgit-ieee-journal-100` (journal, one column), `leafgit-thesis` (doctoral dissertation with a framed cover; `main.tex` inputs `frontmatter/cover` and `frontmatter/titlepage`: comment one out to print a single cover) and `leafgit-conference-beamer-slide` (Beamer slides). Where a school logo belongs there is an empty box and a comment saying how to put yours. The built-in ones come in English and Vietnamese, following the chosen language. Your own, in `~/.config/leafgit/templates/<name>/`, hide a built-in one of the same name; `@TITLE@` in a `.tex` file becomes the paper's title. The `ieee` template has its bibliography commented out until you cite something.
- **Template ZIP** (for example Overleaf's "Download source"): at most 100 MB, 300 MB unpacked and 2000 entries, with a `.tex` file at the top that has `\documentclass`. Unsafe paths and links are refused. Dot files, `__MACOSX`, `latexmkrc`, `AGENT.md`, `AGENTS.md`, `CLAUDE.md`, `GEMINI.md` and `skills/` folders are left out and listed. **Keep it as my template** (`--save-template`) saves it for later.
- **From Overleaf:** copies a project that is already in your account. It does not link it; afterwards run `lgit link overleaf ID -p NAME`.
- The first commit is on `main` and you work on `dev`. With agent memory (the default) the paper also gets `AGENTS.md` and `.agents/`.
- Papers go to `~/leafgit/<name>` unless you choose another folder (**Browse…**, or `--parent`).
- **Where** chooses this computer or a connected server, and **Browse…** picks the folder. Every path field in the interface has a Browse button.

### GitHub, Overleaf and NotebookLM for a new paper

**+ New Project** and `lgit new` ask about each service on its own: none, create one, or use one you have. Any combination works, with a template or a ZIP. A service you are not signed in to is switched off, and says why.

```bash
lgit new                                  # guided: asks everything
lgit new my-paper -t article --github create --overleaf create
lgit new my-paper --overleaf PROJECT_ID --github owner/name --notebooklm create
lgit remotes -p my-paper                  # what happened, and who can read the repository
lgit remotes -p my-paper --retry          # run what did not finish
```

- Each service is synced the first time and then locked. Without a template or ZIP, the paper starts from the files of the repository or Overleaf project you picked.
- Content that differs is never overwritten: it goes to **Resolve conflicts** (or `lgit resolve`), then retry the step. An Overleaf project that LeafGit has just created takes your paper.
- A failed step keeps what was already made and can be retried alone.
- **A new GitHub repository is public by default.** Anyone can read all of it, including unpublished text, `.paper_materials` and `others/`, and a double-blind venue may treat that as revealing the authors. Choose private (`--private`) or, for an organization's repository, internal (`--visibility internal`). An existing repository keeps its visibility.
- The **Git & Sync** page shows who can read the repository, as GitHub says now. **Make private…** (or `lgit remotes visibility private`) turns a public one private; forks, clones and cached copies made while it was public are not removed. LeafGit never makes a repository public that way.

### Open a paper you have

```bash
lgit register [PATH] [--name NAME] [--overleaf-id ID]
lgit bootstrap <git_url> [--dir PATH] [--name NAME] [--overleaf-id ID]   # clone, then register
```

In the Web UI: **Settings → Projects → Open Project…** (a folder dialog), or type an absolute path with **Browse…** and **Add Project**. Names may use letters, digits, `.`, `_` and `-`. `lgit unregister` (or `lgit project remove NAME`) forgets a project and deletes no files.

### Writing language

A paper is written in English (`en`) or Vietnamese (`vi`). Choose it when you create the paper, in **Settings → Project settings**, or with `lgit language [en|vi] -p NAME`. **Project settings** works on any of your projects: pick it at the top of the tab. Agents that write into the paper are told to use that language; it does not change the language they answer you in.

Vietnamese needs LaTeX packages: **Add Vietnamese LaTeX packages to the main file**, or `lgit language vi --add-packages`. If the file already loads `babel` or `polyglossia`, LeafGit tells you to add `vietnamese` there yourself.

### Link Overleaf and NotebookLM

You pick a project and a notebook that already exist; LeafGit locks the choice.

| Command | What it does |
|---|---|
| `lgit overleaf list` / `lgit nlm list` | List your Overleaf projects / notebooks and which paper uses each |
| `lgit link overleaf [ID] -p NAME` | Pick from the list (or give the ID), link and lock |
| `lgit link notebooklm [ID] -p NAME` | The same for a notebook |
| `lgit unlock overleaf` / `lgit unlock notebooklm` | Unlock (you retype the paper name) to choose another |

In the Web UI: **Settings → Project settings**, then **Link & lock**.

- `link` and `unlock` need a real terminal, so an agent's shell cannot run them. The lock guards against mistakes; it is not access control.
- The Overleaf link is stored on each machine, the notebook link in the paper (so it follows Git).
- Switching to another Overleaf project drops the sync history: the first sync reports conflicts where the two differ.

### Paper layout

```text
my-paper/
├── main.tex              # preamble and \input of the parts
├── sections/             # a thesis uses frontmatter/ and chapters/
├── images/               # every figure
├── refs.bib
├── build/                # compile output, ignored by Git
├── others/               # data, scripts, notes: GitHub only
├── .ref/                 # PDFs of the references: this computer only
├── .paper_materials/     # materials and reviews for agents: GitHub only
├── skills/               # writing rules for agents: GitHub only
└── AGENT.md              # agent instructions: GitHub only
```

`lgit repo init [--type paper|thesis]` adds what is missing and never moves or overwrites. `lgit repo check [--all] [--strict]` reports secrets, broken references, files too large for Overleaf (2 MB) or GitHub, and misplaced files; it exits with 1 on errors. `lgit repo init-lfs` sets up Git LFS for large data files. The full specification is `docs/PROJECT_LAYOUT.md` in the LeafGit source repository.

### Templates

`lgit template list` and **Settings > Templates** show the built-in templates and yours. Add your own from a ZIP file (`lgit template add NAME --from-zip file.zip`) or from an Overleaf project (`--from-overleaf ID`); remove one with `lgit template remove NAME`. Your templates are used by New Project and travel with your LeafGit account.

For the **Overleaf Gallery**: **Browse Overleaf Gallery** opens it in a new tab; press **Open as Template** there, and Overleaf makes a project in your account. Back in LeafGit press **Refresh my projects** (the new one is marked), then **Save as my template** or **Create a paper from this project**. LeafGit only reads that project and never deletes it.

## Writing

Edit `.tex` and `.bib` files in the IDE. `Ctrl+S` saves and compiles. Opening another file, or switching paper, worktree or branch, saves what you typed first; closing the browser tab with unsaved text asks you. When the file also changed on disk (an agent, Git or another editor), LeafGit asks before it writes over it.

### Completion

Completion works in `.tex`, `.sty` and `.cls` files, as in Overleaf:

- Type `\` for commands, including those your paper defines; `\begin{` adds the matching `\end`.
- Choose with `Tab` or `Enter`; `Tab` and `Shift-Tab` move between the fields of an inserted snippet. `Tab` otherwise indents.
- `\ref{`, `\cite{`, file and image paths and package names are completed from your project. `Ctrl+Space` opens the list again.

The editor and its completion are bundled with LeafGit, so they work without a network.

### AI suggest

**👻 AI suggest** (on the small bar above the editor) is off by default. When on, grey text appears after you stop typing: `Tab` accepts, `Esc` dismisses. The text near the cursor is sent to the model you choose (Claude Haiku unless you change it), with the paper's writing language. The agent CLI runs without tools or in a read-only sandbox, from an empty folder. Requests are rate limited.

### Live problems

The **Problems** panel marks mistakes in the text you are typing, before you save or compile: unbalanced braces, environments and `$`, unknown `\ref` and `\cite` keys, and `chktex` warnings. Many carry a **Fix** button; **✨ AI** proposes a change to those lines, which you read and approve. The panel also lists errors and warnings of the last compile, with file and line. From a terminal: `lgit latex lint [FILE]` (without compiling) and `lgit latex problems` (last compile).

### Other editor tools

- **☰ Outline:** sections, figures, tables and labels of the saved files; click to jump.
- **⇄ PDF** (`Ctrl+Alt+J`) shows the cursor's line in the PDF; double-click the PDF to jump back to the source.
- **Words: N**, also `lgit latex wordcount`.
- **🔍 Find / Grep** (`Ctrl+F`): find, search the project, replace.
- **📐 TikZ:** edits a `tikzpicture`, `tikzcd` or pgfplots block with a live preview; **Insert into document** or replace the old block.
- **± Live Diff:** changes since the last commit, with revert per hunk.

### AI edit of a selection

Select lines of LaTeX (or text on the PDF), press **✨ AI Edit Selection** (`Ctrl+I`), and say what you want. You get a word-by-word diff: **Approve** writes it and recompiles, **Reject** leaves the file. Only the selected lines can change.

**Undo and redo** work as in Overleaf: `Ctrl+Z`, `Ctrl+Y` or `Ctrl+Shift+Z`, or the ↶ ↷ buttons. Each file keeps its own history while the page is open, so undo never brings in the text of another file.

**Spelling** is checked as you type, as in Overleaf: a red wave marks a word; hover it to take a suggestion or **Add to dictionary** (kept in `.paper_materials/dictionary.txt`, so co-authors share it). Commands, maths, citation keys, file names and comments are skipped. Words with Vietnamese letters are checked in Vietnamese, the others in the paper's writing language (a Vietnamese paper also accepts English terms). **ABC ✓** above the editor, or Settings > Appearance, switches it off. `lgit latex spell` does the same in the terminal. It uses the system's `hunspell` (package `hunspell`, dictionaries `hunspell-en-US` and `hunspell-vi`).

## Compile

Press **▶ Compile** (or `Ctrl+S`), or run `lgit compile -p NAME`.

- Engines: `pdflatex` (default), `xelatex`, `lualatex`, `latexmk` (`-e` on the command line). With a bibliography, `latexmk` runs all passes and ignores `.latexmkrc`.
- Everything a build writes goes to `build/`, including `build/main.pdf`; it is not committed or sent to Overleaf.
- **Recompile from scratch** (the ▾ next to Compile, or `lgit compile --clean`) starts without old build files. **Clear cached files** (`lgit clean`) only deletes them. Switching branch deletes the old `.aux`/`.bbl` files but keeps the PDF on screen until you compile again.
- **Auto-compile** (off by default; tick it once in the editor toolbar and LeafGit remembers it) saves and compiles 2 seconds after you stop typing, and waits while another compile runs.
- TeX Live is the toolbox's own and is not pinned: after an update, check the layout again.

**Highlight citations and bookmarks** (in the ▾ menu next to Compile, or `lgit compile --highlight` / `--no-highlight`) colours and links citations and references and adds PDF bookmarks, using `hyperref` and `bookmark` at compile time only. The choice is remembered for the paper; your `.tex` files and Overleaf are not changed. With it off, the PDF is what the paper itself declares.

## Git graph

**Git & Sync** shows **GitTree**, the commit graph: branch lanes, branches and tags, date, author and short commit id, with a row for uncommitted changes. Click a commit to see the files it changed. **Load more commits** reads further back. A second panel lists the files of the worktree.

The **GitHub Commit & Push** card lists changed files with checkboxes: **Commit**, **Commit & Push** or **Push (N)**. After a merge from a worktree it says *Merged, not committed yet*, ticks only the merged files and fills the message ("Merge worktree intro into main"); both stay editable, and your other changes stay unticked. Push is never forced and does not touch Overleaf. The same from a terminal:

```bash
lgit git commit [file...] -m "message" [--push] -p NAME
lgit git push -p NAME
lgit git pull -p NAME
```

## Sync

`lgit sync` (or **⇄ Sync → 3-Way Sync**) keeps your repository, GitHub and Overleaf together:

1. a backup commit,
2. merge of GitHub,
3. merge of the Overleaf copy into your branch,
4. push of what changed to GitHub and Overleaf, then a check by downloading Overleaf again.

If two sides changed the same place, the merge is aborted and your files stay as they were: see the **Conflicts** section.

| Command | What it does |
|---|---|
| `lgit sync -p NAME` | Two-way sync (`--dry-run` previews, `--no-github` skips GitHub, `-d pull` or `-d push` for one way) |
| `lgit pull -p NAME` | Backup, then make your copy match Overleaf |
| `lgit push -p NAME` | Send your changes to GitHub and Overleaf; files edited or deleted on Overleaf are left alone unless `--force` |
| `lgit daemon` | Sync every 300 seconds (`-i`); also **Settings → Auto-sync** |
| `lgit monitor` | Sync status, differences and Git graph in the terminal |
| `lgit export-zip` | A zip of sources and figures to upload to Overleaf by hand |

### What goes to Overleaf

- Never: Git-ignored files, `others/`, `.ref/`, `.paper_materials/`, `skills/`, `.claude/`, `.agents/`, `AGENT.md`, `AGENTS.md`, `CLAUDE.md`.
- Exception: PDF figures used by `\includegraphics` are sent even when ignored.
- A file already on Overleaf by mistake is only named in the report; delete it there, and change any secret it held.
- Text documents over 2 MB are skipped and named.

### Reading the result

| Message | What to do |
|---|---|
| `3-way synced: ...` | Nothing |
| `Merge conflict in: <file>` | Resolve it, see **Conflicts** |
| `edited on Overleaf during the sync ...` | Someone is typing there: wait, sync again |
| `CONFLICT, changed on Overleaf and not overwritten` | An ignored figure changed there. Take theirs: delete your file and sync. Keep yours: `lgit push --force` |
| `git-ignored here but on Overleaf` | Delete it on Overleaf |
| `not synced (do it on Overleaf)` | Do that change by hand, then sync |
| `too large for Overleaf (2 MB)` | Split the file |

### The same paper on two computers

GitHub is the copy both computers work from; Overleaf gets what you sync, and your edits there come back with the next sync. Pull when you start (**Pull from GitHub**, or `lgit git pull`), sync or push when you finish. LeafGit says when GitHub has commits you do not have yet.

Nothing is overwritten: uncommitted work is committed first, a push that is behind is refused, and when both sides changed the same lines you pick the version (see Conflicts). The last synced Overleaf state travels with the repository, so the second computer does not take deleted files back or ask about edits it only had not seen.

Each paper carries `.config/leafgit.yaml` (name, main document, engine, writing language, the Overleaf project and notebook; no token or path). On the second computer create the project **From GitHub**; Git & Sync then shows where the file differs and you choose **Use the repository's** or **Keep mine** (`lgit project config --apply` or `--keep`). Nothing changes without that choice, and a link to a project your account does not have is refused.

## Versions

A version is a Git tag shared with GitHub: **Versions** in Git & Sync, or `lgit version create v1.0 -m "submitted"`. A version is never moved. **Go back** (`lgit version restore v1.0`) shows the files that would change and makes a new commit with that version's files, so history stays; then sync or push as usual. **GitHub Release** (`--release`, or `lgit version release v1.0`) attaches `<project>-leafgit.zip` (the repository) and `<project>-overleaf.zip` (what Overleaf needs: New Project > Upload Project), never the compiled PDF. On a public repository the release is public.

## Conflicts

A conflict means your version and Overleaf's (or GitHub's) differ in the same place. Nothing is merged until you choose.

### In the Web UI

**Git & Sync → Resolve conflicts…** (also offered after a conflicting sync). Pick per piece **local**, **Overleaf**, **both** or edit by hand, press **Review result**, then **Apply and sync**.

### In a terminal

```bash
lgit conflicts -p NAME                 # files in conflict and what is chosen
lgit conflicts show [FILE] [--hunk N]  # last common version, yours, theirs
lgit resolve                           # ask piece by piece
```

Keys in `lgit resolve`: `l` local, `o` the other side, `b` both (yours first), `r` both (theirs first), `e` edit in `$EDITOR`, `L`/`O` rest of this file, `s` skip, `p` previous, `q` quit. Choices are saved, so you can come back.

Without questions:

```bash
lgit resolve --local | --overleaf | --github | --both | --both-reversed [--file F] [--hunk N]
lgit resolve --text-file P --file F --hunk N
lgit resolve --reset
```

`--source overleaf|github` picks which conflict, `--yes` does not ask again, `--no-github` does not push afterwards.

- Applying needs a terminal (or the Web UI), and no agent tool can do it.
- The list reflects your last sync. Applying downloads Overleaf again and refuses if anything moved.
- Your choice settles the conflicting pieces only; other edits of both sides are kept. Both versions stay in the Git history.
- Conflicting symlinks or submodules must be solved with Git.

## Agents

LeafGit works with Claude Code (`claude`), Antigravity (`agy`) and Codex (`codex`). They must be installed in the same toolbox and signed in.

### Connect an agent over MCP

`lgit mcp-config` prints the settings, for example:

```bash
claude mcp add leafgit -- lgit mcp
```

For other clients: `{"mcpServers": {"leafgit": {"command": "lgit", "args": ["mcp"]}}}`. While the server runs, MCP is also at `http://127.0.0.1:8765/mcp?agent=<name>`. LeafGit has 73 MCP tools (files, compile, layout, Git and sync, references, NotebookLM, reviews, tickets, skills, session log) and 4 MCP prompts: `leafgit-remote`, `leafgit-scoped-edit`, `leafgit-revise`, `leafgit-notebooklm-research`. **Agents → MCP tools** lists and runs them.

No tool can link or unlock Overleaf or a notebook, approve a ticket or resolve a conflict.

### Chat in the Web UI

**Agents → Sessions**: press **＋ New Mapped Session**, choose Claude, Agy or Codex and a model, and type. You can paste screenshots (`Ctrl+V`) and attach files; they are kept in `.paper_materials/chat_attachments/`.

- The list under the chat box sets what the agent may do. **Ask for approval** reads and changes nothing. **Accept edits** and **Approve for me** let it edit the paper (and read the files attached to the chat); Claude and agy may then run only the LaTeX tools, `lgit`, `notebooklm` and `git status`, `diff` and `log`, while Codex runs commands inside its own sandbox, which keeps what they write in the paper. **Full access** has no limit. When agy is refused something, its whole turn stops and offers to run again with Full access. Every turn that changes files shows the diff with **Undo**. At every permission level, Ask included, the agent may search the web and open pages to check a fact or a reference (Claude's WebSearch and WebFetch, Codex's live web search, Gemini's Google Search); only Edit with AI on a selection and the ghost text work without tools.
- `/leafgit-ask <question>` only answers and changes no file (`/ask` still works).
- Skills and the CLI's custom commands, such as `/critical-peer-reviewer`, work in the chat.
- **Writing while the agent works**: press Enter (or `↑`) during a turn and the message waits in a small card above the composer; the composer empties. The server keeps the queue, so it survives a reload and shows in every tab. A card has **✎** (edit), **✕** (remove) and **Steer**. When the turn ends normally the next card is sent by itself, in order; a turn you stopped (`■` or `Esc`) or that failed leaves the queue as it is. **Steer** hands the message to the agent now: Claude reads it in the same turn, right after the tool it is running, and the message appears in the chat at once. Codex, Agy, Gemini and Ollama cannot take input during a turn, so Steer stops their turn (the partial answer is kept) and sends the message as the next turn of the same session. If Claude can no longer take it (the turn is finishing), the card stays queued and is sent when the turn ends.

### Usage limits of the agents

The inspector (**Processes** tab) shows, for Claude, Codex and agy, how much of each limit window is used and when it resets. It refreshes after each turn and every minute while it is open; **Refresh** asks again.

- Codex is asked through `codex app-server`, agy through `agy usage`. Claude reports its numbers only to LeafGit's own sessions (a chat turn, or a terminal LeafGit opens): they appear after the first turn and may be incomplete. Your Claude settings are not changed.
- No token is read and no private web address is called. What an agent does not report is shown as **unknown**, never as 0%.

### Native sessions and the CLI Terminal

Each chat keeps one session of the agent CLI, per provider, so the agent remembers the conversation.

Commands that only work in an interactive CLI (`/model`, `/status`, `/permissions`, `/mcp`, `/clear`, `/help` and others; the `/` menu marks them **terminal**) open the **CLI Terminal** on that chat's session and run there. The menu offers only what each CLI has.

- Claude can open the terminal before your first message; for agy and Codex send one message first.
- `/compact` runs in the chat for Claude (with what to keep, if you like: `/compact keep the outline`), and the reply says how many tokens are left. For Codex it opens the terminal; agy has no such command.
- One place writes to a session at a time. When you send a message and the terminal only waits at an empty prompt, LeafGit closes it and goes on in the chat. When something runs or is typed there, or Remote Control is on, it asks you first.
- `/clear` in the terminal starts a new CLI session that the chat does not follow.
- Web terminals run in tmux: they survive closing the page; only **Kill** ends them.

### Remote control

- **Claude:** `/remote-control` opens the chat's terminal with Claude Code's Remote Control, and the link to continue on claude.ai appears on the chat.
- **agy:** `/remote-control` is passed to agy's own Remote Control.
- **Codex:** has no per-session web link; `/rc` manages Codex's background server.
- Remote Control needs an account that has the feature; if the CLI refuses, LeafGit shows what it said.
- **`/leafgit-remote`** (Claude) also installs, after asking, a command and hooks into the paper (`.claude/`), so turns made elsewhere are copied into the chat. `lgit remote init-hooks` installs them from a terminal.
- `lgit remote publish <claude|agy|codex> <url>` stores a session link in the paper so another machine can open it with `lgit remote open`; `lgit remote list` shows them.

### Agent memory

A paper with memory has `AGENTS.md` and `.agents/` (decisions, handoff, pitfalls, skills, tickets). **Agents → Memory** or `lgit memory [name]` shows them.

## Skills

Skills are written rules that agents follow.

**Core skills** come with LeafGit, in folders by task: grounding with NotebookLM, PaperOrchestra stages, drafting, TikZ and charts, tables and figures, QA and review, self-review, venues, system tools, revision after reviews, doctoral thesis. They are locked: nobody can change or delete them. **Paper skills** are your own: Markdown files in the paper's `skills/` folder, in folders as deep as you like. A folder with a `SKILL.md` (or `skill.md`) is one skill, and other files in it, such as `references/symbols.md`, belong to it; a single `.md` file is a skill too. `lgit skills init` copies the starter set (`ieee_conference`, `acm_sigconf`, `thesis_monograph`, `tikz_diagram` and others) for agents that work without LeafGit. LeafGit itself uses its Core skills of those names, so the tree marks the copies *not used*.

**Agents → Skills** shows both as a tree:

- **+ Skill** makes a skill in the folder you name, empty or as a copy of a Core skill. Write a description: agents see it in their list and choose by it. **+ File** adds a file to a skill, **+ Folder** makes a folder.
- **Rename / Move** and **Delete** are at the top right for a skill, and appear on a folder when you point at it. Delete lists every file that goes and says which ones Git cannot bring back. Only an empty folder can be deleted.
- `Ctrl+S` or **Save** saves. ⚠ marks a skill with a problem, for example a header that cannot be read.
- **The page follows the files.** A skill that you, an agent or `git pull` writes into `skills/` shows within a few seconds, here and in the `@` menu, and a message always carries the file as it is when its turn starts. If a file changes while you edit it, your text stays and the page asks which version to keep.
- **Worktrees:** a chat in a worktree also gets the skills that were added or changed there. They carry the worktree's name until you merge them. While you are in a worktree, every skill that you or an agent create or edit is saved in that worktree, and **the merge brings it to main** with the rest. Skills that the worktree did not change come from the main folder as they are now.

In a terminal: `lgit skills list`, `show`, `auto`, `pick`, `add NAME --file FILE [--folder writing]` and `remove NAME` (`--whole` when the skill has more files). **Use in chat** attaches the open skill to your message.

**Self-review:** type `@self-review-orchestrator` in the chat. The agent reads the paper like a strict reviewer and writes its report into `.paper_materials/reviews/` without changing the paper (no `.tex` or `.bib` file is edited); its comments then appear under Reviews as review items you can act on.

**Skill auto:** with the *Skill auto* switch under the chat box, LeafGit picks the skills itself. For every message it looks at your words (Vietnamese, with or without accents, or English) and at the paper: paper, ACM paper or thesis, the PaperOrchestra stage, whether there are reviews. It adds up to three skills (two for a local model); those you attach with `@` count first. Green chips show the choice while you type, and pointing at one says why. Small talk, commands and simple questions get none. No model is asked, so it costs no extra call, only the length of the skills. A message that waits in the queue gets its skills when its turn starts. The switch is off at first and holds for this computer: `lgit skills auto on|off` is the same switch. `lgit skills pick "what you want"` shows the choice without sending anything, and `--text` prints the instructions for an agent that you start yourself.

**Doctoral thesis:** attach `@thesis-chapter-orchestrator`. It tells the agent how a thesis differs from a paper, which of the other Core skills help with which chapter, and which IEEE rules do not apply. Ten more skills go deeper: the research questions, turning papers into chapters, literature chapter, technical chapters, introduction and conclusion, notation, references inside the thesis, reading it as a whole, layout, and the defence. Put your university's rules into the *guideline* material: they win over every skill. In a paper with a `chapters/` folder LeafGit suggests the skill under the chat box.

**Using a skill in the chat:** type `@` anywhere in the message, even right after a word (`fix this,@ieee`), and pick one of LeafGit's skills (`@ieee`, `@tikz`, `@orchestra`). `/` is the agent's own menu, anywhere in the message: the skills of the agent picked for the chat (Claude's `~/.claude/skills` and the paper's `.claude/skills`, the Codex and Antigravity skill folders, the global skills), marked **AGENT**, and, at the very start of the message only, its CLI commands. Picking an agent skill writes `/name` where you typed the `/`, for the agent to use; Ollama has no skills or commands of its own. Right after a word, `/` lists every agent skill, and once you type on, only names that start with at least three of those letters, so `sections/intro.tex`, `and/or` or an e-mail address opens nothing. A LeafGit skill picked with `@` becomes a chip above the box. A chip is *once* (this message only) until you click its pin, which keeps it for every message of that chat and worktree. LeafGit gives the skill's text to any agent (Claude, Codex, Antigravity, Gemini, Ollama) as instructions for that message, not as part of what you wrote, and logs `skill_injected` in the Execution Stream. `/` still runs commands. A local model with more than 2 skills gets a warning. Under the box, LeafGit suggests the skills for the stage of the paper or the worktree you are in.

**Attaching a review item or a ticket to a message:** type `?` for a reviewer's review item or `!` for a revision ticket, at the start of the message or after a space (never right after a word, so `sao vậy?`, `Hi!`, `a?b` and `!=` open nothing). A list shows the paper's items: for `?` the id (such as `ROUND_1_IEEE-C3`), the reviewer, severity, status and the first words of the comment; for `!` the id (such as `REV-004`), status and title. Type to narrow it by id or by words of the text, move with ↑↓, pick with Enter or a click, close with Esc; when nothing matches the list closes, so Enter never takes an item you did not want. When the paper has no reviews or tickets yet, or a review was not read into comments, a bare `?` or `!` says so. In a worktree, the items of the paper's main folder are listed as well. A pick becomes a chip (`💬 ROUND_1_IEEE-C3`, `🎫 REV-004`) above the box and the typed `?` or `!` goes away; typing or pasting a whole id and a space (`!REV-004 `, `?ROUND_1_IEEE-C3 `) makes the chip too. The ✕ on a chip removes it; chips are for one message. When the turn starts, LeafGit reads each item again from the paper's files (the worktree of the chat, then the paper's main folder), so a queued message sees the latest state, and gives the agent its text as instructions, not as part of what you wrote: for a ticket the title, status, target file and lines, request, your guidance, conflicts and what it waits on, and the way to hand the fix in (`leafgit_issue_submit_fix`); for a review item the reviewer, comment, severity, action type, status and linked diff, and how to record the outcome (`update_review_item`). An id that does not exist is not sent and you get a warning. LeafGit logs `refs_attached` in the Execution Stream. Settings lists these shortcuts under *Chat shortcuts*.

**Reviewer revisions** (see Reviews): *Auto-Fix* stays off for a comment that nobody read yet or whose direction waits for you ("Awaiting you"), ("Awaiting Logs") for a reviewer item that needs experiments until a new file is added to `.paper_materials/02_experimental_logs/`, and for any item whose Target Span is `TBD` or not in the paper: type one such as `main.tex:L10-L20` and press Set. Agents are held to the same rule.

**Global skills** are for the agent CLIs on your machine and are installed once:

```bash
/usr/share/leafgit/global-skills/install-global-skills.sh   # --uninstall removes them
```

| Skill | Job |
|---|---|
| `paper-workflow-orchestrator` | Writes in five gated steps, reading the project first |
| `academic-prose-guard` | Academic style and typography |
| `fact-and-citation-lock` | Numbers match your data; no invented citations |
| `latex-figure-craft` | Figures and tables |
| `critical-peer-reviewer` | Strict review before submission |
| `git-overleaf-release-guard` | Checks before pushing or submitting |
| `leafgit-ask` | Answers without changing files |

## Research

### References

**Research → References** shows `refs.bib` as cards: open Google Scholar, DOI or PDF links, fetch Scholar BibTeX, enrich with Semantic Scholar, read the cited paper, and verify citations.

| Command | What it does |
|---|---|
| `lgit bib list` / `search "title" [--add]` | List entries; fetch BibTeX from Google Scholar |
| `lgit bib normalize` / `enrich` | Clean up entries; add abstract and citation data |
| `lgit bib read KEY` | Abstract and PDF text of a cited paper |
| `lgit bib verify` | Check every `\cite` against `refs.bib` |
| `lgit bib paste [--file F] [--keep-keys]` | Replace entries with BibTeX copied from Google Scholar |
| `lgit bib sync-cites [--dry-run] [--map OLD=NEW]` | Make every `\cite{}` use the keys of the `.bib` |

**Scholar's own BibTeX.** Google Scholar answers automatic requests with its robot check, so **Sync** and **Fetch** often get the BibTeX from Crossref, OpenAlex or arXiv instead, and say so. To get Scholar's exact BibTeX, click **📋 Paste from Scholar** (or **📋 Paste Scholar BibTeX** on a reference, which opens Scholar for that paper). On Scholar, click **Cite** → **BibTeX**, copy the page, and paste it into the box. You can paste several entries at once. Each one replaces the reference with the same DOI or title (or is added), keeps its DOI and URL, and every `\cite{}`, `\citep{}` or `\parencites{}{}` in the `.tex` files of this worktree takes the new key. In a terminal: `lgit bib paste`, paste, then Ctrl+D.

**Numbers.** The cards are numbered 1, 2, 3… in the order of the `.bib` file, to count the entries and spot duplicates. The number is only shown; it is not written anywhere.

**Save replaces only the same paper.** With a reference selected, Save replaces it with the BibTeX in the editor only when it is the same paper (same DOI, or the same title, with matching years). Other BibTeX is added as a new entry, and the selected one and its `\cite{}` stay as they were.

**🔄 Sync \cite{} with paper** lists the keys that the `.tex` files cite and the `.bib` no longer has:
- keys LeafGit renamed (ticked);
- close keys (offered, not ticked);
- keys found nowhere.

**Replace in the paper** writes the new keys into every `\cite{}`, using only keys that are in the `.bib`. The `.tex` files keep plain `\cite{key}`; the history of renamed keys stays in `.leafgit/`, which never goes to Overleaf. In a terminal: `lgit bib sync-cites` (`--dry-run`, `--map OLD=NEW`).

**Keys follow the BibTeX.** With **Sync @key → \cite{}** ticked (the default), Sync, Save and Paste rename the key in every `\cite{}`. `lgit bib normalize` and the MCP tool `normalize_references` do the same unless you pass `--keep-keys` or `sync_cite_keys=false`. Keys from Crossref, OpenAlex or arXiv are written the way Scholar writes them (`vaswani2017attention`, accents dropped).

Google Scholar and Semantic Scholar may limit requests; LeafGit says so.

#### Lock a .bib against AI agents

When you are done with `refs.bib`, press **🔒 Lock** next to the file list in **Research → References**. The badge "🔒 Locked for AI" appears, and the file has a lock icon in the file tree. From then on no AI agent can change that file: MCP tools (`write_latex_file`, `normalize_references`, `enrich_bib_metadata`, Edit with AI and the like) refuse it, the chat puts the file back at the end of a turn and says "Locked by you, put back", and the Claude terminals that LeafGit opens deny `Edit` and `Write` on it. Agents are told which files are locked and should propose entries in their reply instead.

You can still do everything yourself: the editor, Save, Paste, Sync and Delete in the Reference Manager, and pulls from Overleaf (a co-author's changes still arrive). Only a person can unlock, with **🔓 Unlock** or in a terminal. The lock follows the same file in every worktree of the paper.

| Command | What it does |
|---|---|
| `lgit bib lock [--bib FILE]` | Lock the file (default `refs.bib`) |
| `lgit bib unlock [--bib FILE]` | Unlock it; needs a terminal, so an agent's shell cannot |
| `lgit bib locks [--json]` | List the locked files |

While a file is locked, `lgit bib normalize`, `enrich` and `search --add` on it also need a terminal. The lock is a guard against agents, not access control: anything that can write your files or call the Web API as you can still change them.

#### PDFs of the references

LeafGit keeps one PDF per reference in `.ref/pdfs/` and knows which NotebookLM source is the same paper. `.ref/` **stays on this computer**: it goes neither to GitHub nor to Overleaf, so back it up yourself if you need to. All worktrees of a paper share it.

**Add a PDF you downloaded** (for example from IEEE Xplore with your own account):

- press **📄 Add PDFs** in **Research → References**, or drop one or more PDFs on the page;
- or run `lgit ref add FILE...`;
- or copy the files into `.ref/inbox/`, then press **File N new PDFs** or run `lgit ref scan`.

LeafGit reads the first pages, on this computer, and looks for the paper:

| It finds | What happens |
|---|---|
| The DOI or arXiv ID of an entry of the `.bib`, and its title | The PDF is filed under that key at once |
| Only the title of an entry | It proposes the key; you accept |
| A paper the `.bib` does not have | A window with the official BibTeX (Crossref, OpenAlex, arXiv). **Accept Default & Save** takes it as it is, **Save Changes** takes your edits in the form or in the BibTeX. **Accept All Valid** saves every complete one. When no register knows the paper, fill in the fields by hand |
| A paper that has a PDF already | *Duplicate*: skip it or replace the PDF |

A web page saved as `.pdf`, a PDF with a password and a file over 200 MB are refused. A scan without text has to be filled in by hand.

**On another computer.** Import the paper from GitHub and open **References**: **Get N missing PDFs** (or `lgit ref pull`) fetches the papers that have an open-access copy, from arXiv, OpenAlex and Semantic Scholar only, and checks the title on the first page before keeping one. For the others it shows the publisher's link: download the PDF there with your account and drop it on the page. LeafGit does not sign in to publishers.

**NotebookLM.** When a notebook is linked, a new PDF is uploaded as a source named `[citekey] Title`, unless you untick **Upload to NotebookLM**. **⇅ Sync to NotebookLM** (or `lgit ref sync`) uploads those still missing. Which source is which paper is saved with the paper, so another computer knows it without the PDFs. When a key changes in the `.bib`, the PDF and the source are renamed too. Sources that LeafGit cannot match are listed below the bar: choose the paper there. Whether you may upload a publisher's PDF to NotebookLM depends on that publisher's terms; that is your decision.

The badge of each reference:

| Badge | Meaning |
|---|---|
| ● synced | PDF here and in NotebookLM |
| ◐ pending-sync | PDF here, not in NotebookLM yet; ⚠ with the reason when an upload failed |
| ● PDF here | PDF here; the paper has no linked notebook |
| ☁ remote-only | In NotebookLM, no PDF on this computer |
| ○ no PDF | Neither |

**Read a PDF** with **📄 PDF** on its card: it opens beside the list, with zoom and **New tab** (to search and copy text). While it is open, choosing another card shows that paper's PDF. **✕ Close** brings the BibTeX back.

Removing an entry from the `.bib` does not delete its PDF. Only you delete a PDF: **🗑 Delete PDF here**, or `lgit ref remove KEY` in a terminal.

| Command | What it does |
|---|---|
| `lgit ref list [--status S] [--json]` | References with their badge |
| `lgit ref add FILE... [--yes] [--no-sync]` | File PDFs you downloaded |
| `lgit ref scan [--yes]` | File the PDFs in `.ref/inbox/` |
| `lgit ref pull [KEY...]` | Fetch the open-access PDFs this computer lacks |
| `lgit ref sync [--ids-only]` | Match NotebookLM sources; upload what is missing |
| `lgit ref remove KEY` | Delete a PDF from this computer |
| `lgit ref ask KEY... [-q "question"] [--each] [--verify]` | Ask about up to 12 papers; without `-q`, what each one is about |
| `lgit ref search "words" [-k KEY]` | Find a value or a definition word for word |
| `lgit ref check [FILE...] [--json]` | Check that the cited papers say what your sentences claim |
| `lgit ref accept ID [--reason "why"] [--undo]` | Keep a sentence that the check doubts |

#### Asking about references

`lgit ref ask` and the agents' tool `ref_query` ask NotebookLM about the papers you name and return a few lines, with the citation key behind each statement. An agent therefore does not read whole PDFs, which saves most of the tokens of a literature survey: one answer about three papers has about 1,000 characters, where `read_cited_paper` returned 29,000.

- A paper that NotebookLM does not have, or all of them while it is unavailable, is quoted from the PDF on this computer: a few passages with their page.
- Under an answer stand the papers' own words behind it, with the page when the PDF is here.
- `--each` asks about every paper alone. NotebookLM reads one paper closer than several, so use it when "not stated" surprises you.
- `--verify` quotes the PDF, word for word. Agents are told to see a number in the paper's words before they write it.
- `lgit ref search "words"` (agents: `ref_search`) finds passages of the papers in about 5 seconds, and tells which of your papers says something.
- The same question about the same papers is answered from `.ref/answers.json`, without asking again. Delete that file to ask anew.
- The summaries of papers are kept in `.paper_materials/ref_cards/` and go to GitHub with the paper, so another computer has them too.

NotebookLM can be wrong. Check what matters in the PDF.

Agents also talk ideas through with NotebookLM: where your papers disagree, what they all take for granted, what speaks against a sentence. They decide themselves what they ask and when they know enough; LeafGit only checks what they write (next section). In a terminal, `lgit nlm ask "question"` does the same, `-k KEY` keeps it to some papers, and `--after ID` goes on from an answer.

NotebookLM has one conversation per notebook, so these questions show in its chat. LeafGit never deletes that conversation.

#### Do the papers say so?

**🔎 Check N sentences** in **References** (or `lgit ref check`; agents: `ref_check`) asks NotebookLM about each sentence that cites a paper: does the paper really say this? LeafGit then checks the answer itself. The quote has to be in the paper, and so does every number of your sentence.

- What does not hold is listed with its line, the paper's own words and, when you seem to have cited the wrong paper, the one you may have meant. Click the place to open the line.
- Correct the sentence, or keep it with **It is right…** and a reason (in a terminal: `lgit ref accept`). Only you can keep a sentence; agents have no tool for it. When you change the sentence later, it is checked again.
- A sentence without a citation is checked too when it has a number and follows on one that cites a single paper. If that paper does not have the number, LeafGit only points it out: cite the source, or leave it when the number is yours.
- A sentence that takes over the paper's wording, as it stands or with a few words changed, is listed as **The words of the paper**: say it in your own words and keep the citation. The sentences around a citation are compared too. Names, numbers, titles and what stands in quotation marks do not count.
- Only new and changed sentences are asked about. About 150 citations take two to three minutes, a section about one.

The paper needs a linked notebook that has the papers as sources. **Your sentences are sent to that notebook** and show in its chat. The verdicts are kept in `.paper_materials/claim_checks/` and go to GitHub with the paper.

Not checked: wording taken from a paper that the paragraph does not cite, or translated from one; tables, formulas, numbers that stand before the citation in another sentence, numbers after a sentence that cites several papers, and papers that the notebook does not have (these are listed). The check finds most mistakes, not all of them.

PaperOrchestra does not go on to **Writing** or **Refinement** while a sentence has to be corrected. Compiling, Git and syncing never wait for this check.

#### Citation check

**✓ Verify Citations** (or `lgit bib verify`) lists the keys that are cited but not in the `.bib`, with file and line, and the references that are never cited. Click a place to open that line, or an unused reference to show its card. Commented-out text does not count, and `\nocite{*}` uses every reference.

Agents can list the references with a line on what each is about (`ref_list`), ask about them (`ref_query`, `ref_search`), check their text (`ref_check`) and add one by DOI, arXiv ID or a PDF inside the paper (`ref_draft_pdf`, `ref_commit_pdf`). Such PDFs are marked as added by an agent, a locked `.bib` is refused, and no tool lets an agent delete a PDF or create a notebook.

### NotebookLM

**Research → NotebookLM** has the paper's notebook in three columns: sources, chat with citations, and studio notes. Link a notebook first. From a terminal: `lgit nlm status`, `lgit nlm sync`, `lgit nlm ask "question"`. When NotebookLM is unavailable, answers come from your `.bib` files and `REFERENCES.md`, and say so.

### Materials and PaperOrchestra

`.paper_materials/` holds your idea, experiment logs, venue template and guideline: `lgit materials import FILE --kind idea|experiment|template|guideline`, then `list` or `remove`. **Agents → Orchestra** (and `lgit orchestra status|prompt|reset`) follows a five-step writing workflow with these materials.

## Reviews

### Review rounds

`lgit review import review.md` stores a review or a whole decision letter in `.paper_materials/reviews/` (Web UI: **Agents → Reviews → Upload .md**). LeafGit cuts it into the comments of each reviewer, word for word; it does not guess what they ask for.

1. **The agent reads.** Type `/leafgit-revise` in the chat, or attach `@leafgit_revise` and name the file. For each comment the agent writes down the worry behind it and what it would do: change the text, change a figure or table, run an experiment, or answer in the letter only. It names comments with the same root and reviewers who want opposite things. Small things (typos, wording) it does at once.
2. **You decide the direction.** Major comments, experiments and rebuttals wait for you, in the table under **Reviews** or with `lgit review plan FILE`. Agree with one or with all, choose another way, or add a note for the agent. Agents have no tool for this, and when the plan changes you are asked again.
3. **The agent revises the paper**, everywhere the change has to be felt, and records the passages that answer each comment. LeafGit checks that they really are new. A comment that needs an experiment waits until you add its log to `.paper_materials/02_experimental_logs/`.
4. **Check answers** (or `lgit review check`; agents: `review_check`) finds what a reviewer could hold against you: a comment without an answer, a change that the paper does not have, a promise, a number that is neither in the paper nor in the logs, a new sentence that its cited paper does not support or whose words are copied.
5. **A comment is closed** when it is answered. The table shows where each one stands: *Fixed in the paper*, *Fixed, not merged* (still in a worktree), or *✓ Done, checked* after an agent has read the revised paper against the comment again. An agent can close a comment only with proof: every request of the reviewer in the reviewer's words, each with the sentence of the paper that answers it. LeafGit looks for all of them, and refuses while you have not agreed to a big change, a number has no source, or an experiment has no new log. **What was checked** shows you the pairs. If the passage goes from the paper later, the comment opens again by itself.
   You end comments yourself with **Resolve** (it is done, and its answer stays in the letter) or **Close** (you do not answer it, and the letter leaves it out), for one or for all. **Reopen** takes both back, and an agent then needs a new answer. **Delete** takes a comment out of the table (**Put back** returns it), and **Delete review** moves the file and its table to `.paper_materials/reviews/trash/`. Agents have no tool for any of these.
6. **Export** (or `lgit review letter --pdf`) writes the letter: every comment, the answer, and the changed passages with their section and page. What is still open is marked in it, and it says that it is a draft.

LeafGit does not judge the writing. Read the paper yourself before you send it. An agent with a terminal on this computer could write the files directly; the agreement keeps honest agents on your course and is no protection against others.

### Revision tickets

One ticket per comment, in `.agents/issues/REV-xxx.md`. Keep the three headings.

| Command | What it does |
|---|---|
| `lgit issue new --source "..." --type TYPE --target "file#L1-L9"` | Types: `minor-wording`, `major-method`, `new-exp`, `figure` |
| `lgit issue list` / `show ID [--diff]` | List; details with the fix's word diff |
| `lgit issue approve ID` / `reject ID --note "..."` | Your decision; needs a terminal |
| `lgit issue export-rebuttal [--with-latexdiff COMMIT]` | Writes `response_to_reviewers.tex` (and `manuscript_diff.tex`) |

- Statuses: `open` or `blocked`, `in_progress`, `needs_review`, `resolved`. An agent can only submit up to `needs_review`.
- A ticket that conflicts with another stays locked until you write its **Revision guidance**.
- The **Issues** tab does the same, and **＋ Ticket** creates one from selected lines.
- This guards the process; an agent with a terminal can still edit the files.

## VS Code

There are two separate things.

### VS Code inside the Web IDE

```bash
lgit vscode install     # once: about 260 MB to download, 750 MB on disk; asks first
lgit vscode status
lgit vscode remove
```

Then the **VS Code** button in the left bar opens VS Code (code-server) with LaTeX Workshop on the active paper. The first time in a browser, VS Code asks whether you trust the folder; LaTeX Workshop stays off until you do. While the tab is open the IDE editor lets go of its file (unsaved text is saved first) and reloads it when you return. It stops with the server.

### LeafGit for your own VS Code

Under **Git & Sync**, the **LeafGit for VS Code** card gives you the `.vsix` package. Install it with `code --install-extension leafgit.vsix`, then use **open in VS Code** (opens the paper's folder) and **set server address**.

The extension shows project files at any commit, changes, history, branches and GitHub issues and pull requests, and can sync, compile and commit. It only talks to your LeafGit server (setting `leafgit.serverUrl`; for a server with a token run **LeafGit: Set server token**). It cannot discard changes, force push or change links.

## Remote servers

Write on a laptop while the files, TeX Live, Git and agents run on a PC at home. Install LeafGit the same way on both, connect them over your Tailscale or ZeroTier network, and use SSH keys.

| Where | Command | What it does |
|---|---|---|
| PC | `lgit serve on` / `off` | Server mode, which requires a token |
| PC | `lgit serve status` | Lists what is missing (sshd, linger, tmux); changes nothing |
| PC | `lgit serve open` | Opens the interface on the PC |
| Laptop | `lgit connect scan` | Finds machines on Tailscale and ZeroTier |
| Laptop | `lgit connect add NAME` | Saves one (from the scan, or `--address`, `--user`) |
| Laptop | `lgit connect NAME` | Opens the tunnel and the interface (port 8801 and up) |
| Laptop | `lgit connect list`, `stop NAME`, `remove NAME` | Show, disconnect, forget |
| Laptop | `lgit connect login NAME overleaf` or `notebooklm` | Signs the server in with the laptop's Firefox |

- Run `lgit serve on` from an ordinary terminal, not the one in the Web UI.
- The project button in the header lists **This machine** and each server. On a server the header changes colour and names it. The active project there is shared by everyone who has it open.
- Jobs run in tmux on the PC: closing the laptop does not stop them; the PC sleeping or rebooting does.
- If the tunnel drops, the page shows an error and reconnects; nothing runs on the laptop instead.
- Anyone who can SSH into the PC can use it, with a terminal: treat it as shell access.

## Terminal

`lgit ps` lists your papers like `podman ps`: name (`*` is the active one), state, branch, changed files, Overleaf and notebook links, path. `--json` is for scripts and agents.

```bash
lgit attach my-paper      # a shell in the paper's folder
lgit compile              # lgit commands now act on my-paper
exit                      # leave
```

Without attaching, pass `-p NAME`, or set the active paper with `lgit project use NAME`.

## Settings and updates

**⚙ Settings** has: Accounts, Project settings, Projects, Remote, Auto-sync, Agents (machine name, role, MCP configuration), Appearance, Updates and Info.

`lgit update` downloads the new release's package for the way you installed (RPM, `.deb` or macOS; on Windows the `.deb` inside WSL), checks its sha256, installs it with `sudo dnf`, `apt-get` or `installer` and restarts the server; it also upgrades the `texlive*` packages on Fedora, Debian and Ubuntu (`--no-tex` to skip; on macOS run `sudo tlmgr update --self --all`) and offers plugin updates (`--no-plugins`). `lgit update --check` only looks. The Web UI only tells you that a release exists.

`lgit plugin list`, `update` and `reset` manage the Overleaf and NotebookLM tools LeafGit bundles. An update is third-party code that uses your sign-ins; you are asked before anything runs.

## Commands

Every command accepts `--help`. `-p NAME` chooses the paper; without it, the attached or active one.

| Command | What it does |
|---|---|
| `lgit up [--port]` | Start the server in the background |
| `lgit down` | Stop it |
| `lgit ui [--host] [--port]` | Run the server in the foreground |
| `lgit logs [-f]` | Server log |
| `lgit info` | Versions and server state |
| `lgit guide [TOPIC]` | This guide, by section |
| `lgit help [NAME]` | Chat commands and skills |
| `lgit mcp` | MCP server over stdio |
| `lgit mcp-config` | How to connect agents |
| `lgit update [--check] [--no-tex] [--no-plugins]` | Update LeafGit |
| `lgit auth status` | Sign-in status |
| `lgit auth github [--logout]` | GitHub sign-in |
| `lgit auth overleaf [--cookie]` | Overleaf sign-in |
| `lgit auth notebooklm` | NotebookLM sign-in |
| `lgit login --cookie C` | Sign `overleaf-cli` in with a cookie |
| `lgit new NAME` | Create a paper (`--template`, `--from-zip`, `--from-overleaf`, `--parent`, `--language`, `--with-memory/--no-memory`, `--save-template`, `--github`, `--overleaf`, `--notebooklm`, `--visibility`, `--private`, `--interactive`) |
| `lgit remotes` | Create or pick a paper's remotes (`-p`, `--github`, `--overleaf`, `--notebooklm`, `--visibility`, `--private`, `--retry`); `lgit remotes visibility [private]` |
| `lgit register [PATH]` | Register a repository (`--name`, `--overleaf-id`) |
| `lgit unregister [PATH]` | Forget it |
| `lgit bootstrap URL` | Clone and register |
| `lgit project add NAME PATH` | Register with `--overleaf-id`, `--main-tex`, `--engine` |
| `lgit project list` | List projects |
| `lgit project use NAME` | Set the active one |
| `lgit project remove NAME` | Forget one |
| `lgit ps [--json]` | Projects and their state |
| `lgit attach NAME` | Shell for one paper |
| `lgit status` | Active paper, Git and Overleaf health |
| `lgit config [--device] [--role]` | Machine name and sync role |
| `lgit language [CODE] [--add-packages]` | Writing language (`en` or `vi`) |
| `lgit overleaf list [--json]` | Overleaf projects |
| `lgit link SERVICE [ID]` | Link and lock (`overleaf` or `notebooklm`) |
| `lgit unlock SERVICE` | Unlock |
| `lgit compile [-e ENGINE] [--clean]` | Compile |
| `lgit clean` | Delete build files |
| `lgit latex outline` | Sections, figures, labels |
| `lgit latex lint [FILE]` | Check sources without compiling |
| `lgit latex problems` | Errors and warnings of the last compile |
| `lgit latex wordcount` | Word count |
| `lgit repo init [PATH] [--title] [--type]` | Create the standard layout |
| `lgit repo check [PATH] [--all] [--strict]` | Check the layout |
| `lgit repo init-lfs` | Git LFS for large files |
| `lgit git commit [FILE...] -m MSG [--push]` | Commit |
| `lgit git push` | Push to GitHub |
| `lgit git pull` | Merge what other computers pushed (Web: Pull from GitHub) |
| `lgit version list\|fetch\|create\|restore\|release` | Versions of the paper |
| `lgit worktrees` | Git worktrees and newer edits elsewhere |
| `lgit sync [-d] [-m] [--dry-run] [--no-github]` | Two-way sync |
| `lgit pull [--no-backup]` | Copy Overleaf here |
| `lgit push [-m] [--no-github] [--force]` | Send to GitHub and Overleaf |
| `lgit daemon [-i] [--once] [--no-github]` | Automatic sync |
| `lgit monitor [-n]` | Status dashboard |
| `lgit export-zip [-o FILE]` | Zip for Overleaf |
| `lgit conflicts [--source]` | List conflicts |
| `lgit conflicts show [FILE] [--hunk]` | Show both versions |
| `lgit resolve` | Pick and merge |
| `lgit memory [NAME] [--json]` | Agent memory |
| `lgit skills init` | Create default skills |
| `lgit skills list` | List skills |
| `lgit skills show NAME` | Read one |
| `lgit skills add NAME [-f FILE] [-c TEXT]` | Add or change one |
| `lgit skills remove NAME` | Delete one |
| `lgit bib list` | References |
| `lgit bib search QUERY [--add]` | Search Google Scholar |
| `lgit bib normalize` | Clean up `.bib` |
| `lgit bib paste` | Paste Scholar BibTeX |
| `lgit bib sync-cites` | Bring `\cite{}` in line with the `.bib` |
| `lgit bib enrich` | Add metadata |
| `lgit bib read KEY` | Read a cited paper |
| `lgit bib verify` | Check citations |
| `lgit ref list` | References with their PDFs |
| `lgit ref add FILE...` | File PDFs you downloaded |
| `lgit ref scan` | File the PDFs in `.ref/inbox/` |
| `lgit ref pull [KEY...]` | Fetch missing open-access PDFs |
| `lgit ref sync` | Match and upload to NotebookLM |
| `lgit ref remove KEY` | Delete a PDF from this computer |
| `lgit ref ask KEY... -q "question" [--each] [--verify]` | Ask NotebookLM about references |
| `lgit ref search "words"` | Find words in the references |
| `lgit ref check [FILE...]` | Check that the cited papers say what you wrote |
| `lgit ref accept ID` | Keep a sentence that the check doubts |
| `lgit nlm list [--json]` | Notebooks |
| `lgit nlm status` | The paper's notebook |
| `lgit nlm bind ID` | Same as `lgit link notebooklm ID` |
| `lgit nlm sync` | Sync sources |
| `lgit nlm ask QUESTION [-k KEY] [--after ID] [--no-cache]` | Ask the notebook, or go on from an answer |
| `lgit materials import FILE --kind K` | Add a material |
| `lgit materials list [-k K]` | List materials |
| `lgit materials remove KIND NAME` | Delete one |
| `lgit orchestra status` | Workflow progress |
| `lgit orchestra prompt STAGE` | Prompt of a stage |
| `lgit orchestra reset` | Start over |
| `lgit review import FILE` | Add a review |
| `lgit review list` | Review rounds |
| `lgit review plan FILE` | The comments, the worry behind each, how they are to be answered |
| `lgit review approve FILE [ITEM...] [--as WAY] [--note TEXT] [--undo]` | Agree, or choose `revise`, `figure`, `experiment` or `rebut` |
| `lgit review resolve FILE [ITEM...] [--undo]` | These comments (or all) are done |
| `lgit review close FILE [ITEM...] [--reason TEXT] [--undo]` | Do not answer them; the letter leaves them out |
| `lgit review delete FILE [ITEM...] [--undo]` | Delete comments, or the whole review (moved to `trash/`) |
| `lgit review check [FILE...]` | Is every comment answered, and is every answer true? |
| `lgit review letter [FILE...] [--pdf]` | Write the response letter |
| `lgit issue list` | Tickets |
| `lgit issue new` | New ticket |
| `lgit issue show ID` | One ticket |
| `lgit issue approve ID` | Accept a fix |
| `lgit issue reject ID --note TEXT` | Send it back |
| `lgit issue export-rebuttal` | Response letter |
| `lgit remote list` | Published session links |
| `lgit remote publish PROVIDER URL` | Publish a link |
| `lgit remote open [PROVIDER]` | Print the latest link |
| `lgit remote init-hooks` | `/leafgit-remote` command and hooks |
| `lgit orca status` | External Orca box |
| `lgit orca connect URL [--token]` | Connect to it |
| `lgit orca export-sidecar` | Its sidecar script |
| `lgit orca dispatch PROMPT` | Send it a task |
| `lgit orca send ID MESSAGE` | Follow-up to a worker |
| `lgit plugin list` | Overleaf and NotebookLM tools in use |
| `lgit plugin update [NAME]` | Update, after asking |
| `lgit plugin reset NAME` | Back to the bundled one |
| `lgit vscode install` | Install VS Code for the Web IDE |
| `lgit vscode status` | Its state |
| `lgit vscode remove` | Delete it |
| `lgit serve on` | Server mode |
| `lgit serve off` | Leave server mode |
| `lgit serve open` | Open the UI on this PC |
| `lgit serve status [--json]` | Check prerequisites |
| `lgit connect NAME` | Connect to a saved server |
| `lgit connect scan` | Find machines |
| `lgit connect add NAME` | Save a server |
| `lgit connect list` | Saved servers |
| `lgit connect stop NAME` | Close the tunnel |
| `lgit connect remove NAME` | Forget a server |
| `lgit connect login NAME SERVICE` | Sign a server in |

## Troubleshooting

- **The Web UI does not answer:** `lgit info`, `lgit logs`, `lgit up`. If the port is busy: `lgit up --port 8766`.
- **Sign in with Firefox is disabled:** the server has no graphical session. Run `lgit down && lgit up` from a desktop terminal.
- **Open Project says `zenity` is missing:** `sudo dnf reinstall leafgit`, or use `lgit register`.
- **`lgit register` refuses:** the folder must be inside a Git repository; check the name.
- **`lgit ps` shows `missing` or `no git`:** the folder moved or is no longer a repository. `lgit project remove NAME`, then register again.
- **Compile fails:** read the Problems panel or `lgit latex problems`; try **Recompile from scratch**.
- **Overleaf fails close to a deadline:** you can still compile and commit, and sync still pushes GitHub. Run `lgit export-zip` and on Overleaf choose **New Project → Upload Project**.
- **A file does not reach Overleaf:** see **What goes to Overleaf** under **Sync** and run `lgit repo check`.
- **NotebookLM fails:** answers come from your local references; sign in again with `lgit auth notebooklm`.
- **The chat says the terminal holds the session:** close the CLI Terminal of that chat.
- **No Remote Control link:** look at the CLI Terminal; the CLI may ask you something or your account may not have the feature.
- **The VS Code tab is empty:** run `lgit vscode install`, then **Check again**.

## Uninstall

```bash
lgit down
lgit vscode remove                                          # if you installed it
/usr/share/leafgit/global-skills/install-global-skills.sh --uninstall   # if you installed them
sudo dnf remove leafgit
```

That is for Fedora. The last command differs elsewhere:

| System | Remove LeafGit |
|---|---|
| Debian, Ubuntu | `sudo apt remove leafgit` (then `sudo apt autoremove` for what came with it) |
| macOS | `sudo /usr/local/lib/leafgit/uninstall.sh` (global skills first: `/usr/local/lib/leafgit/global-skills/install-global-skills.sh --uninstall`) |
| Windows | **Settings → Apps → LeafGit → Uninstall**; the WSL distribution and your files in it stay |

Disconnect servers first (`lgit connect stop NAME`); running tmux sessions are not stopped (`tmux -L leafgit kill-server`). Your papers and home folder are untouched. To also delete settings and sign-ins: `rm -rf ~/.config/leafgit ~/.local/share/leafgit ~/.config/overleaf-cli`.

If you come from the old container version: move your papers into ordinary folders, remove the old container or host package (it holds port 8765), then register each paper again.


## Workspace Mode: Simple Mode vs Pro Mode

Open **Settings → Appearance → Workspace Mode** to switch between **Simple Mode** and **Pro Mode** at any time (saved locally in your browser; switching never loses unsaved edits or Git history).

- **Simple Mode** is designed for focused academic writing without Git/Dev clutter:
  - Keeps only the essentials: **IDE (LaTeX + PDF)**, **AI Chat**, **Reviews**, **Compile**, **Sync**, **Submission / Revise Mode**, **OCR**, **AI Edit Selection**, and **Settings**.
  - Hides advanced controls (**Branch Switcher**, **Worktrees**, **Command Palette ⌘K**, **Live Diff**, **TikZ**, **Linux Terminal**, and **MCP**) while Git backups and Revise Mode continue working safely underneath.
- **Pro Mode** (default) exposes the full engineering studio: multi-worktree isolation, branch switching with Stash & Switch, full-width Linux PTY Terminal, Live Processes, MCP server, and TikZ live editor.

## Direct Browser Links (Tailscale / ZeroTier / LAN — No SSH)

Open the full Web IDE on an iPhone, iPad or another laptop. Nothing has to be installed there.

1. Open **Settings → Remote → Direct Browser Links** on the computer that runs LeafGit.
2. Scan the QR code with the camera of the phone or iPad, or copy the link next to it.

| Where the device is | What it needs |
|---|---|
| This computer | Nothing |
| Your Tailscale or ZeroTier network | Nothing: the link opens at once |
| The same Wi-Fi or LAN | Press **Share on this Wi-Fi / LAN** first. The link and its QR code then hold a token |

The browser remembers the token, so later the address alone is enough. **Stop sharing** closes the Wi-Fi or LAN again; **New link** ends all earlier links of that network. Whoever has a link with a token can use the Web IDE and its terminal, so keep it private. Links on a Wi-Fi are not encrypted (`http`); Tailscale and ZeroTier encrypt.

From a terminal, also when you are signed in over SSH:

```bash
lgit serve share           # links and QR codes; says which network is closed
lgit serve share on        # start LeafGit if needed, share with the Wi-Fi or LAN, print link and QR code
lgit serve share off       # close it again; its links end
lgit serve share --no-qr   # links only
```

In one line from another computer: `ssh -t <user>@<pc> toolbox run -c <toolbox> lgit serve share on` (`-t` gives the command a terminal, which it needs). With `lgit serve on` every device needs the token, and the links hold it.

## Advisor Collaboration (PDF Comments & Review Pack)

When collaborating with an advisor or co-author who prefers reading PDFs instead of using Git or LeafGit:

1. **Share Advisor Review Pack**: in the **Reviews** tab click **Advisor Review Pack** (or run `lgit submit advisor-pack`). LeafGit bundles your Clean PDF, Revise Colored PDF (if compiled), `Response_to_Reviewers.pdf` (if compiled), and a Markdown summary of modified files into `others/review_packs/<project>_advisor_pack.zip`.
2. **Import PDF Comments**: when your advisor sends back an annotated PDF (Adobe Acrobat, macOS Preview, Zotero, or Okular sticky notes / highlights), click **Import PDF Comments** in the **Reviews** tab. LeafGit extracts every annotation with its page number and author directly into your **Revision Matrix**, ready to resolve item by item.

## 100% Offline-First Web IDE

All Web IDE libraries (CodeMirror 6 + LaTeX syntax highlighting, PDF.js viewer, xterm.js Linux terminal, KaTeX math preview, and Tailwind CSS) are bundled directly inside LeafGit under `/vendor/`. You can open `lgit ui`, edit LaTeX, compile PDFs, and run local AI models on flights, at conferences, or on air-gapped lab machines with zero Internet access.

## Project Lifecycle: Import Local, Import from GitHub, Remove & Delete

- **Import Local Folder** (Project Picker → **Import Project → Local Folder**, `+ New Project → 📁 Local Folder`, or `lgit project import <path>`):
  - Browse folders on the server, inspect whether `.git` and `.tex` files exist, optionally initialize Git (`main` + initial commit) for unzipped Overleaf folders, or **Re-attach** a previously removed project preserving `.leafgit/` worktrees and session history. LeafGit excludes `.leafgit/` via `.git/info/exclude` without modifying `.gitignore`.
- **Import from GitHub** (`+ New Project → ↓ Import from GitHub`, Project Picker → **Import Project → GitHub Repo**, or `lgit project import <url>`):
  - Paste an SSH/HTTPS repository URL (with optional PAT via `GIT_ASKPASS`, never saved or logged) or click **Load Repos** to browse your GitHub repositories, pick a save directory with **Save in (location) → Browse…**, watch live clone progress, or click **Cancel** (which cleans up partial folders automatically).
- **Remove Project vs. Delete Project (Local)** (**Settings → Paper → Danger Zone** or `lgit project remove` / `lgit project delete`):
  - **Remove Project** only unregisters the project from LeafGit while keeping 100% of files on disk.
  - **Delete Project (Local)** checks for active runs, uncommitted files, and unpushed commits across `main` and worktrees, requires typing the exact project name, moves the folder to `~/.config/leafgit/trash/` (auto-purged after 7 days) unless **Delete permanently** is checked, and never touches remote GitHub or Overleaf projects.

## Live AI Reasoning Stream, Stop Control, Auto-Worktree & Ollama Diagnostics

- **Live Reasoning & Tool Stream**: Chat sessions stream thinking, tool calls, and text deltas in real time from Claude, Codex, Antigravity, Gemini, and local Ollama (`stream: true`, `think: true`).
- **Idle Timeout & Stop (`■`)**: While an AI turn runs a separate `■` button appears next to `↑` (which then queues messages) — click `■` (or press `Esc`) to stop the CLI process group immediately and keep partial output. Configure **Idle timeout** (default `600s` of silence) and **Max runtime** (default `4h`) in **Settings → Agents**.
- **Auto-Worktree & Worktree-Scoped MCP**: On a protected `main` branch, editing turns automatically route into `leafgit/wt/chat-<session>` (both CLI `cwd` and LeafGit MCP tools over HTTP/stdio), keeping `main` clean. When the turn ends, anything the agent changed in the main folder anyway is put back (the warning names the folder in `.leafgit/put-back/` that keeps a copy, in case it was yours); what you saved in the IDE meanwhile, a merge or sync into main, and ticket and review files are kept. On an active worktree, the chat and pre-configured **CLI Terminal** open directly inside that worktree folder.
- **Merging while main has uncommitted work**: main does not have to be committed before a merge. Edited files, staged changes and files an agent wrote into `others/data/` stay exactly as they are; LeafGit never commits, stashes or discards them. The merge only touches the files the worktree also changes. If you edited one of those, your edit and the incoming change are merged and your result stays uncommitted. If both changed the same place (or you deleted a file the worktree changed, or the worktree deleted a file you edited, or it is binary), a window titled **Your uncommitted changes in main vs the worktree** opens. For each file it shows your main edit (*main (uncommitted)*) and the *worktree* version side by side: choose **Keep my main edit**, **Take worktree**, both, or write the text yourself, per region; a deleted or binary file takes a whole side. **Apply & merge** stays off until every file is settled; **Cancel** writes nothing. The Merge Center says how many uncommitted files in main are kept as they are, and marks a file you edited with *main edited*. A file you edited and the merge rewrote becomes an unstaged change if you had staged it. Whatever the merge replaces on disk is first copied to `.git/leafgit/merge-backup/<time>/` (inside `.git`, never tracked or synced); the message after the merge names that folder. Main is refused (nothing written) while it is in the middle of a merge, rebase or cherry-pick, or when a folder or link of yours sits where an incoming file goes. The Merge button in the worktrees list and the Merge into main button in the Worktrees tab work the same way.
- **A merge does not commit**: every merge (Merge Center, selected hunks, the Worktrees tab, the Git tab) only writes the worktree's changes into main's files. Main's history changes only when you commit: the Git tab ticks the merged files and offers the message "Merge worktree <name> into main". When that commit leaves none of the merged files uncommitted, LeafGit adds the worktree branch as a second parent, so Git knows the worktree is merged; a selection of hunks is an ordinary commit. You can merge again or merge several worktrees before one commit; newer work of a worktree lands on top of what main's files already took. Until the commit the worktrees list marks the worktree *merged · not committed*. A commit made in a terminal is an ordinary one; the next commit you make in LeafGit records the merge. If you put the merged files back instead, the merge is dropped. **Sync** still commits everything uncommitted ("auto-backup") before it syncs, merged files included, and records the merge there. The worktree's own **Auto-commit** before a merge is unchanged.
- **What is left to merge**: the Worktrees tab and the Merge Center follow the files while they are open (about every three seconds), whoever changes them. The diff shows only what main does not have yet. Once main's files hold everything, by a merge or because you copied it, the merge buttons go away and the page says **✓ Merged**, with the number of files that wait for your commit. A new edit in the worktree, or a merge you drop in main, brings them back.
- **Merge Center (choose what goes into main)**: open it from the header's worktree menu, **Merge Center** in the Agents tab, or **Choose parts…** in the Worktrees tab. It lists the files the worktree changed; click one to see its hunks and tick the ones you want. **All**/**None** tick or untick everything; new, deleted and binary files go whole. A hunk marked *in main* is already in main's files, committed or not; a file main's files already hold whole is left out, and when that is every file the list says **Nothing to merge**. One marked *conflict* clashes with an edit made on `main`: under it each clashing region shows the `main` and worktree text side by side; choose **Keep main**, **Take worktree**, **Both** (either order), **Original** or **Edit…** (write the text yourself) for each region, or a whole side for the file. The merge button stays off until every ticked conflict is settled. **Merge selected into main** writes only what is ticked into main's files and leaves the rest in the worktree for later; **Merge all into main** merges the whole branch. Uncommitted edits in the worktree are not listed until you click **Commit them**. When **Update from main** stops on conflicts, the Merge Center lists every conflicting file and region the same way (**Keep worktree**, **Take main**, both, original, or your own text; a deleted or binary file takes a whole side); **Apply choices & commit** finishes the update, **Abort update** undoes it. **Settle each conflict…** in the Worktrees tab opens it.
- **Ollama Diagnostics**: Configure a custom Ollama URL or click **Test connection** in **Settings → Agents** to probe `OLLAMA_HOST`, localhost, container gateways, and `ollama list` with concrete status reasons.
- **Ollama context length**: In **Settings → Agents** set the context length in tokens (`0` = the model's default). LeafGit shows this machine's RAM and VRAM and an estimate for the chosen model, and warns when the length will not fit: above the GPU memory Ollama moves part of the model to the CPU and slows down a lot; above RAM it can fail to load or freeze the machine. If Ollama runs on another computer, its memory cannot be checked.
- **Edit with AI**: the model list in the selection editor and the ghost-text bar is the same live list as the chat's model picker, and starts on the chat's current model. Ollama is looked at again every few seconds (the agent CLIs every 5 minutes, or at once with the picker's Refresh), so a model you `ollama pull` shows up while the list is open. Each provider says in words whether it is Available, Not logged in, Missing CLI or Rate-limited. The ring beside the picker shows how full the chat's context window is (amber from 75%, red from 90% or when the model's quota is used up). It moves with every call the agent makes, also in the CLI Terminal; `~` marks an estimate right after compacting. **Compact context** in it runs `/compact`.
