# Standard Layout of Paper & Thesis Repositories in LeafGit

This document defines the standard directory tree for every paper (`paper`) and thesis (`thesis`) repository used with **LeafGit (`lgit`)**, explains the difference between `.paper_materials/` and `others/`, which files are synced to GitHub or Overleaf, every check made by `lgit repo check`, and copy-paste-ready setup steps.

LeafGit provides two commands that standardize and check the layout (with matching MCP tools for AI agents):

- `lgit repo init [PATH] [-p NAME] [--title T] [--type paper|thesis]` (MCP: `init_repo_layout(project, title, kind)`): only creates the files/folders that are missing from the standard, and **never moves, renames or overwrites** existing files. A `--type` other than `paper`/`thesis` is an error even when the repo already has `.tex` files.
- `lgit repo check [PATH] [-p NAME] [--all] [--strict]` (MCP: `check_repo_layout(project)`): compares the repo with the standard layout; returns exit code `1` on an `error` (and also on a `warning` with `--strict`). Use `lgit repo check --all` to check every registered project.

> **Privacy (public / private):** Whether the GitHub repository is public or private is your choice; if the paper is under double-blind review, or stores confidential review comments in `.paper_materials/reviews/`, you should consider making it private.

---

## 1. Standard directory tree

The status labels in the two trees below:

- **`[REQUIRED]`**: its absence breaks registration, compiling or the check (`lgit register` / `lgit compile` / `lgit repo check` report an `error`).
- **`[CREATED BY LEAFGIT]`**: created/added by `lgit repo init` or LeafGit commands (`sync`, `materials`, `skills`, `review`, `nlm`, `remote`, `repo init-lfs`, TikZ MCP, Web UI).
- **`[RECOMMENDED CONVENTION]`**: a layout worth following to stay tidy and to satisfy `lgit repo check`.

### 1.1. Scientific paper (`--type paper`, the default)

```text
my-paper/
├── .git/                           # [REQUIRED] Ordinary Git store, or the .git file of a real worktree (not a symlink)
├── .gitignore                      # [CREATED BY LEAFGIT] Blocks .leafgit/, build/, root /*.pdf, LaTeX build files + the !others/ and !.paper_materials/ exceptions
├── .gitattributes                  # [CREATED BY LEAFGIT] Git LFS rules for .paper_materials/ and others/ (on `lgit repo init-lfs`)
├── .leafgit/                       # [CREATED BY LEAFGIT] Local sync state (NOT committed, NOT pushed to Overleaf)
│   └── sync_state.json             #   Incremental SHA-256 hashes of the last Overleaf sync
├── .claude/                        # [CREATED BY LEAFGIT] On `lgit remote init-hooks` (GitHub only, NOT pushed to Overleaf)
│   ├── commands/leafgit-remote.md  #   The /leafgit-remote slash command
│   └── settings.local.json         #   Claude Code hooks (UserPromptSubmit, Stop, PreCompact)
├── .paper_materials/               # [CREATED BY LEAFGIT] Research materials & AI workflow data (GitHub only, NOT pushed to Overleaf)
│   ├── 01_idea_summary.md          #   Idea & main contributions (`lgit materials import -k idea`)
│   ├── 02_experimental_logs/       #   CSV, JSON results and experiment logs for PaperOrchestra (`-k experiment`)
│   ├── 03_latex_template/          #   Original conference/journal template (`-k template`)
│   ├── 04_conference_guideline.md  #   Page limit, double-blind, submission rules (`-k guideline`)
│   ├── reviews/                    #   Review comments (`lgit review import`), *_matrix.json, rebuttal_response.{md,tex}
│   ├── orchestra_state.json        #   State of the 5 PaperOrchestra steps & rollback checkpoint
│   ├── bib_knowledge.json          #   Cached Semantic Scholar / Crossref metadata (`lgit bib enrich`)
│   ├── notebooklm_*.{json,md}      #   NotebookLM configuration, Q&A cache, sources & Studio Notes
│   ├── agent_sessions/             #   AI session history, active_remotes.json, hooks, orca_pool.json (blocked from Git)
│   └── chat_attachments/           #   Images/files attached in the Web UI chat
├── others/                         # [CREATED BY LEAFGIT] The project's other data/scripts/documents (GitHub only, NOT pushed to Overleaf)
│   ├── data/                       #   Created by `lgit repo init`; raw data, spreadsheets, exported results
│   ├── scripts/                    #   [RECOMMENDED CONVENTION] Code for plotting and data processing, notebooks (.py, .ipynb, .sh, .m)
│   └── <purpose>/                  #   [RECOMMENDED CONVENTION] Organize freely by purpose (slides/, notes/, drafts/, ...)
├── .ref/                           # [CREATED BY LEAFGIT] PDFs of the references (this computer only, neither GitHub nor Overleaf)
├── skills/                         # [CREATED BY LEAFGIT] Starter skills (`lgit repo init` / `lgit skills init`) + your own, in folders: `skills/<folder>/<name>/SKILL.md`
├── main.tex                        # [REQUIRED] Main LaTeX file (\documentclass{article}); holds only the preamble & loads sections/
├── refs.bib                        # [CREATED BY LEAFGIT] BibTeX database in the root folder (default of `lgit bib` & `lgit nlm`)
├── sections/                       # [CREATED BY LEAFGIT] One .tex file per section, loaded with \input{sections/<name>}
│   ├── abstract.tex                #   \begin{abstract}...\end{abstract}
│   ├── introduction.tex            #   \section{Introduction}
│   ├── related_work.tex            #   \section{Related Work}
│   ├── methodology.tex             #   \section{Methodology}
│   ├── experiments.tex             #   \section{Experiments}
│   └── conclusion.tex              #   \section{Conclusion}
├── images/                         # [CREATED BY LEAFGIT] ALL figures (.png, .jpg, .pdf, .eps, .svg) & standalone TikZ (<name>.tex -> <name>.pdf)
├── tables/                         # [RECOMMENDED CONVENTION] Separate LaTeX tables (\input{tables/...})
├── appendices/                     # [RECOMMENDED CONVENTION] Separate LaTeX appendices
├── styles/                         # [RECOMMENDED CONVENTION] Custom .cls, .sty, .bst files (or in the root if the template requires it)
├── AGENT.md / AGENTS.md / CLAUDE.md# [RECOMMENDED CONVENTION] Instructions for AI agents (GitHub only, NOT pushed to Overleaf)
├── README.md                       # [RECOMMENDED CONVENTION] Repo description for GitHub
└── LICENSE                         # [RECOMMENDED CONVENTION] License for GitHub
```

How a paper's `main.tex` loads the sections (as created by `lgit repo init`):

```latex
\documentclass{article}
\usepackage[utf8]{inputenc}
\usepackage{graphicx}
\usepackage{booktabs}
\usepackage{hyperref}

\title{Paper Title}
\author{}

\begin{document}
\maketitle

\input{sections/abstract}
\input{sections/introduction}
\input{sections/related_work}
\input{sections/methodology}
\input{sections/experiments}
\input{sections/conclusion}

\bibliographystyle{plain}
\bibliography{refs}
\end{document}
```

### 1.2. Thesis / monograph (`--type thesis`)

LeafGit's system folders (`.git/`, `.gitignore`, `.gitattributes`, `.leafgit/`, `.claude/`, `.paper_materials/`, `others/`, `skills/`, `images/`, `refs.bib`) are exactly the same as for a paper; for the content, `sections/` is replaced by `frontmatter/` and `chapters/`:

```text
my-thesis/
├── .git/                           # [REQUIRED] Ordinary Git store or real worktree
├── .gitignore                      # [CREATED BY LEAFGIT] The standard GITIGNORE_LINES
├── .leafgit/                       # [CREATED BY LEAFGIT] Local sync state
├── .paper_materials/               # [CREATED BY LEAFGIT] Research materials, reviews, AI sessions (GitHub only)
├── others/                         # [CREATED BY LEAFGIT] Data, scripts, defense slides, other documents (GitHub only)
│   └── data/
├── skills/                         # [CREATED BY LEAFGIT] Includes thesis_monograph.md, tikz_diagram.md, ... (GitHub only)
├── main.tex                        # [REQUIRED] \documentclass[12pt,a4paper]{report}; loads frontmatter/ and chapters/
├── refs.bib                        # [CREATED BY LEAFGIT] BibTeX database in the root folder
├── frontmatter/                    # [CREATED BY LEAFGIT] Thesis front matter
│   └── abstract.tex                #   \begin{abstract}...\end{abstract} (loaded with \input)
├── chapters/                       # [CREATED BY LEAFGIT] One .tex file per chapter (loaded with \include)
│   ├── introduction.tex            #   \chapter{Introduction}
│   ├── related_work.tex            #   \chapter{Related Work}
│   ├── methodology.tex             #   \chapter{Methodology}
│   ├── results.tex                 #   \chapter{Results}
│   └── conclusion.tex              #   \chapter{Conclusion}
├── images/                         # [CREATED BY LEAFGIT] ALL figures & TikZ diagrams (do NOT use figures/)
├── tables/                         # [RECOMMENDED CONVENTION] Separate LaTeX tables
├── appendices/                     # [RECOMMENDED CONVENTION] Thesis appendices
└── README.md                       # [RECOMMENDED CONVENTION] Repo description for GitHub
```

How a thesis `main.tex` loads the front matter and chapters (as created by `lgit repo init --type thesis`):

```latex
\documentclass[12pt,a4paper]{report}
\usepackage[utf8]{inputenc}
\usepackage{graphicx}
\usepackage{booktabs}
\usepackage{hyperref}

\title{Thesis Title}
\author{}

\begin{document}
\maketitle
\input{frontmatter/abstract}
\tableofcontents

\include{chapters/introduction}
\include{chapters/related_work}
\include{chapters/methodology}
\include{chapters/results}
\include{chapters/conclusion}

\bibliographystyle{plain}
\bibliography{refs}
\end{document}
```

### 1.3. `.paper_materials/` versus `others/<purpose>/`

Both folders are **stored on GitHub only, never pushed to Overleaf**, and are kept intact when `PaperOrchestra` performs a Git rollback. The difference is **who reads them**:

| Folder | For whom? | What to put here? |
|---|---|---|
| **`.paper_materials/`** | **PaperOrchestra & AI agents** read it automatically through `orchestra_get_materials()`, `lgit materials`, `lgit review` | Exactly the inputs with a fixed structure: `01_idea_summary.md`, `02_experimental_logs/`, `03_latex_template/`, `04_conference_guideline.md`, `reviews/` (and generated state such as `agent_sessions/`, `orchestra_state.json`, `bib_knowledge.json`, `notebooklm_*`) |
| **`others/<purpose>/`** | **Everything else in the project** (organize subfolders freely by purpose) | Raw data (`others/data/`), analysis/plotting scripts (`others/scripts/`), Jupyter notebooks, Word/PowerPoint/Excel files, presentation decks, `.zip`/`.tar.gz` archives, personal notes — anything that should be kept with the paper on GitHub but is not Overleaf LaTeX source |

> **Note:** Never point `\input`, `\include`, `\bibliography`, `\addbibresource` or `\includegraphics` at a file in `others/`, because Overleaf does not receive `others/` (`lgit repo check` reports an `error`). If a figure is generated by a script in `others/scripts/`, export the resulting image to `images/`.

### 1.4. How to add a new section or chapter

- **Paper (`paper`):** create `sections/ablation.tex` (a name without diacritics or spaces) starting with `\section{Ablation Study}`, add the line `\input{sections/ablation}` to `main.tex`, then run `lgit repo check`.
- **Thesis (`thesis`):** create `chapters/discussion.tex` starting with `\chapter{Discussion}`, add the line `\include{chapters/discussion}` to `main.tex`, then run `lgit repo check`.
- Do not write `\section{...}` or `\chapter{...}` directly in `main.tex` (see the warning rule in section 3).

---

## 2. GitHub / Overleaf sync table

The table below maps directly onto `_is_private()`, `is_ignored_path()`, `is_local_only()`, `referenced_pdfs()`, `withheld_files()` in `leafgit/overleaf_wrapper.py` and `compute_file_hashes()`, `mirror_pull()`, `mirror_push()`, `sync_bidirectional()` in `leafgit/sync_engine.py`.

| File / folder type (examples) | To GitHub? | To Overleaf? | Can `sync` / `mirror` delete it? |
|---|---|---|---|
| **LaTeX & BibTeX source** (`main.tex`, `refs.bib`, `sections/*.tex`, `frontmatter/*.tex`, `chapters/*.tex`, `tables/*.tex`, `appendices/*.tex`, `styles/*.sty`, `*.cls`, `*.bst`, `images/*.tex`) | **Yes** | **Yes** (sent as text docs) | **Yes** — deletions are synced both ways between the local copy and Overleaf |
| **Non-PDF images** (`images/*.png`, `*.jpg`, `*.eps`, `*.svg`) | **Yes** | **Yes** (uploaded as binaries) | **Yes** — same as LaTeX source |
| **PDF figures embedded with `\includegraphics`** (`images/fig_arch.pdf`) | **Yes** (`.gitignore` only blocks root `/*.pdf`) | **Yes** (the `referenced_pdfs()` exception, even when in `.gitignore`) | **Not deleted automatically** — both mirror `pull` and `push`/`sync` skip the `.pdf` suffix when deleting; if you drop a figure, delete it by hand on Overleaf |
| **PDF figures not `\includegraphics`'d** (`images/unused.pdf`) | **Yes** | **No** (`is_ignored_path=True` and not in `referenced_pdfs()`) | **No** |
| **Compiled PDF and build files** (`build/`; a `main.pdf` in the root) | **No** (blocked by `/build/` and `/*.pdf`) | **No** (`is_ignored_path=True`) | **No** |
| **LaTeX build products** (`*.aux`, `*.bbl`, `*.blg`, `*.fdb_latexmk`, `*.fls`, `*.log`, `*.out`, `*.synctex.gz`, `*.toc`, `*.lof`, `*.lot`, `*.nav`, `*.snm`, `*.xdv`) | **No** (blocked by `.gitignore`, except files inside `others/` and `.paper_materials/`) | **No** (`is_ignored_path=True`) | **No** |
| **Any other Git-ignored (`.gitignore`) file** (e.g. `*.bcf`, `*.run.xml`, draft files listed in `.gitignore`) | **No** | **No** (blocked by `withheld_files()`, **except** PDF figures that are `\includegraphics`'d) | **No** — kept on `pull` and not deleted on Overleaf on `push`/`sync` |
| **`others/`** (`DATA_DIR`, e.g. `others/data/`, `others/scripts/`) | **Yes** (except Git-ignored files) | **No** (`_is_private=True`, `is_local_only=True`) | **No** |
| **`.paper_materials/`, `skills/`, `.claude/`** | **Yes** (except Git-ignored files such as `orca_pool.json`) | **No** (`IGNORED_DIRS`, `_is_private=True`) | **No** |
| **`.ref/`** (PDFs of the references) | **No** (`.gitignore` and `.git/info/exclude`; `lgit repo check` reports an `error` if it was committed) | **No** (`IGNORED_DIRS`) | **No** |
| **`AGENT.md`, `AGENTS.md`, `CLAUDE.md`** in the root (`AGENT_NOTES`) | **Yes** | **No** (`_is_private=True`, `is_local_only=True`) | **No** |
| **`README.md`, `LICENSE`** | **Yes** | **Yes** (unless in `.gitignore`) | **Local: No** (`is_local_only=True`). **Overleaf: Yes**, if deleted locally |
| **Local state & environment** (`.git/`, `.leafgit/`, `.venv/`, `__pycache__/`, `node_modules/`) | **No** | **No** (`IGNORED_DIRS`) | **No** |
| **Text files (`TEXT_SUFFIXES`) over 2 MB** (`> 2,097,152` characters) | **Yes** (unless in `.gitignore`) | **No** (skipped, reported as `too_large` & `lgit repo check` reports an `error`) | **Local: No** (`mirror_pull` keeps the oversized file) |

**The 3 core rules in short:**

1. **Git-ignored (`.gitignore`) files never go to Overleaf**; the only exception is **PDF figures embedded with `\includegraphics`** in the LaTeX source (`referenced_pdfs()`).
2. **`others/`, `.paper_materials/`, `skills/`, `.claude/`, `AGENT.md`, `AGENTS.md`, `CLAUDE.md` never go to Overleaf** — and all of them (except files in `.gitignore`) go to **GitHub**.
3. **`lgit pull` makes a Git auto-backup by default** before mirroring from Overleaf (unless `--no-backup` is passed), so local changes saved in Git are not lost for good.

---

## 3. Layout rules & every `lgit repo check` rule

### 3.1. Folder location and project name (`lgit register`)

`lgit register` (and **Open Project…** in the Web UI) requires:

- **Git store:** the folder (or a parent) has `.git`; a Git worktree works too.
- **Project name (`--name`):** matches `^[A-Za-z0-9_][A-Za-z0-9._-]{0,63}$`. Left empty, the folder name is used.
- **Overleaf ID (`--overleaf-id`):** left empty means `local_only` (not linked yet).

### 3.2. Main file, compile engine, figures, BibTeX, large files & security

- **Main file & engine (`leafgit/compiler.py`):** defaults are `main.tex` and `pdflatex` (`pdflatex`, `xelatex`, `lualatex`, `latexmk` are supported). With `pdflatex`/`xelatex`/`lualatex`, LeafGit runs `latexmk -norc` itself, so BibTeX/Biber and every further pass that citations and references need are done without executing `.latexmkrc`. The Web UI and MCP forbid writing `.latexmkrc`/`latexmkrc`, because `latexmk` runs them as Perl code.
- **References:** keep them in `refs.bib` in the root folder. All `lgit bib *` commands, the Web UI and MCP use `refs.bib` by default; `lgit nlm sync` scans `*.bib` in the root and writes URLs pulled from NotebookLM into `refs.bib`.
- **Figures:** every figure (`.png`, `.jpg`, `.jpeg`, `.pdf`, `.eps`, `.svg`) and standalone TikZ source (`images/<name>.tex` -> `images/<name>.pdf`) goes in **`images/`** (do not use `figures/`).
- **Overleaf's 2 MB limit:** any text file in `TEXT_SUFFIXES` (`.tex`, `.bib`, `.bst`, `.cls`, `.sty`, `.txt`, `.md`, `.csv`, `.json`, `.yaml`, `.yml`, `.tikz`) outside `others/` and `IGNORED_DIRS` that exceeds `2,097,152` characters (~2 MB) is rejected by Overleaf and never pushed. Move large data/logs to `others/` or `.paper_materials/02_experimental_logs/`.
- **Large files on GitHub (50 MB / 100 MB & Git LFS):** GitHub warns on files > 50 MB and refuses to push files > 100 MB without Git LFS. Run **`lgit repo init-lfs`** to configure `.gitattributes` for binary/data files in `.paper_materials/` (`pdf`, `png`, `webp`, `csv`) and `others/` (`bin`, `csv`, `gz`, `h5`, `mat`, `npy`, `npz`, `parquet`, `pdf`, `pkl`, `png`, `tar`, `zip`).
- **No secrets/cookies in the repo:** do not store `.env`, `.env.*`, `.git-credentials`, `git-credentials`, `credentials.json`, `cookies.*`, `session.json`, `storage_state.json`, private keys (`id_rsa`, `id_ed25519`, `*.pem`, `*.key`, `*.p12`) in the repo. The GitHub (`gh`), Overleaf and NotebookLM sign-in sessions are stored outside the repo in `~/.config/leafgit/` (`0600`) and `~/.config/overleaf-cli/`. (The Orca configuration file `.paper_materials/agent_sessions/orca_pool.json` is given `0600` permissions automatically and blocked by `.paper_materials/agent_sessions/.gitignore`.)

### 3.3. All the rules of `lgit repo check` (`leafgit/repo_layout.py`)

Before the rules below run, if the folder has no `.git` at its root the command reports an `error` (`<path> is not the top folder of a Git repository that LeafGit can see. Run git init, then lgit register.`) and exits with code `1`.

| # | Check | Level | Why it matters | How to fix |
|---|---|---|---|---|
| 1 | The main file is missing (`main.tex` or the configured `main_tex`) | `error` | Cannot be compiled by `lgit compile` or the Web IDE | Run `lgit repo init` (new repo) or create `main.tex` / set the right `--main-tex` |
| 2 | The main file has no `\documentclass` | `error` | LaTeX cannot compile a main file without a document class | Add `\documentclass{...}` at the top of `main.tex`, or point `--main-tex` at the right root file |
| 3 | A secret file is found (`.env`, `.env.*`, `.git-credentials`, `git-credentials`, `credentials.json`, `session.json`, `storage_state.json`, `cookies.{txt,json,sqlite}`, `id_rsa`, `id_ed25519`, `*.pem`, `*.key`, `*.p12`) among the tracked/untracked files that are not ignored — checked **also inside `others/` and `IGNORED_DIRS`** | `error` | Risk of leaking keys/cookies to GitHub or Overleaf | Remove it from the repo (`rm` / `git rm --cached`), and revoke and recreate the session/key if it was ever pushed |
| 4 | A text file (`TEXT_SUFFIXES`, outside `others/` and `IGNORED_DIRS`) longer than `2,097,152` characters (~2 MB) | `error` | Overleaf rejects documents > 2 MB (it may leave an empty file), so LeafGit does not push it | Split the large `.tex`/`.csv`/`.json` file, or move data/logs to `others/` or `.paper_materials/` |
| 5 | A file not using Git LFS (`filter=lfs`) is **> 100 MB** | `error` | GitHub refuses to push files over 100 MB | Run `lgit repo init-lfs` (or add an LFS rule to `.gitattributes`), then commit again |
| 6 | A file not using Git LFS is **> 50 MB and ≤ 100 MB** | `warning` | GitHub warns about files over 50 MB, and they bloat the Git history | Run `lgit repo init-lfs` to manage large files with Git LFS |
| 7 | `\input`, `\include`, `\bibliography`, `\addbibresource` or `\includegraphics` points at a file inside `others/` | `error` | `others/` is never pushed to Overleaf, so the build on Overleaf would break | Move the figure to `images/`, or move the `.tex`/`.bib` file to the right LaTeX source folder |
| 8 | `\input{...}` or `\include{...}` in a `.tex` file points to a file that does not exist (`%` comments and macros containing `\`/`#` are ignored) | `error` | LaTeX compilation is sure to fail | Create the missing file or fix the path in `\input`/`\include` |
| 9 | `\bibliography{...}` or `\addbibresource{...}` points to a `.bib` file that does not exist | `error` | No citation can be resolved | Create `refs.bib` (or run `lgit repo init`) or fix the name in the bibliography command |
| 10 | `refs.bib` is missing from the root folder | `warning` | `lgit bib *` commands, the Web UI and `lgit nlm sync` look for `refs.bib` in the root by default | Run `lgit repo init`, or rename/merge the `.bib` files into `refs.bib` |
| 11 | `.gitignore` lacks any of `.leafgit/`, `*.aux`, `*.log` | `warning` | Easy to commit local sync state and temporary build files by mistake | Run `lgit repo init` to add all of `GITIGNORE_LINES` |
| 12 | A data file in `others/` or `.paper_materials/` is blocked by `.gitignore` (hidden subfolders starting with `.` and `__pycache__/` are skipped) | `warning` | A Git-ignored file never reaches GitHub (e.g. `.log`/`.out` logs when `.gitignore` lacks the `!others/...` exception) | Run `lgit repo init` to add the `!others/**/*.<ext>` / `!.paper_materials/**/*.<ext>` exception lines, or edit `.gitignore` |
| 13 | A data/script file lies loose in the root folder (`.csv`, `.tsv`, `.dat`, `.json`, `.xlsx`, `.xls`, `.docx`, `.pptx`, `.zip`, `.tar`, `.gz`, `.py`, `.ipynb`, `.m`, `.r`, `.sh`, `.mat`, `.npy`, `.npz`, `.pkl`, `.h5`, `.parquet`) | `warning` | Data/scripts in the root get pushed to Overleaf and clutter the LaTeX source | Move them into `others/` (e.g. `others/data/`, `others/scripts/`) |
| 14 | A top-level folder outside the standard list (`sections`, `chapters`, `frontmatter`, `appendices`, `tables`, `images`, `others`) that contains no LaTeX source file (`.tex`, `.bib`, `.cls`, `.sty`, `.bst`) | `warning` | A misplaced data/image folder gets synced to Overleaf or breaks the standard | Move it into `others/` (data/scripts) or `images/` (figures) |
| 15 | Build products have been committed to Git (`*.aux`, `*.bbl`, `*.log`, `*.out`, `*.toc`, `*.lof`, `*.lot`, `*.blg`, `*.fls`, `*.fdb_latexmk`, `*.synctex.gz`, `*.nav`, `*.snm`) | `warning` | Litters the Git history and causes constant merge conflicts between machines | Run `git rm --cached <file>` and make sure it is in `.gitignore` |
| 16 | The repo has `.latexmkrc` or `latexmkrc` | `warning` | `latexmk` executes this file as Perl code; the Web UI & MCP block editing it | Delete it if not truly needed; note that the default engine runs `latexmk -norc` |
| 17 | A file/folder name (outside `others/` and `IGNORED_DIRS`) contains spaces, Vietnamese diacritics or characters outside `[A-Za-z0-9._/+-]` | `warning` | Easily breaks `\includegraphics`, `synctex`, shell scripts and cross-platform sync | Rename with `git mv` using unaccented letters, digits, `.`, `_`, `-` |
| 18 | A `.tex` file other than `main_tex` lies directly in the root folder | `warning` | Clutters the root, makes many sections/chapters hard to manage and the main file easy to confuse | Move it with `git mv` into `sections/` (paper), `chapters/` (thesis) or `images/` (TikZ figure), then update `main.tex` |
| 19 | A figure file (`.png`, `.jpg`, `.jpeg`, `.pdf`, `.eps`, `.svg`) lies directly in the root folder (except `<main_stem>.pdf`) | `warning` | Loose figures in the root mix with build files and are blocked by `/*.pdf` in `.gitignore` | Move it into `images/` and update `\includegraphics{images/...}` |
| 20 | `main.tex` directly contains `\section`, `\section*`, `\chapter` or `\chapter*` (`%` comments removed) | `warning` | Loses the modular structure and causes conflicts when several people/agents edit different parts | Split each section into `sections/<name>.tex` (or each chapter into `chapters/<name>.tex`) and load it with `\input`/`\include` |
| 21 | `\includegraphics` / `\includegraphics*` points to a figure not found in the repo (searched through `\graphicspath`, the root folder and the `.tex` file's folder) | `warning` | May fail to compile unless it is a figure shipped with a TeX package (such as `example-image`) | Put the figure in `images/` or fix the path; for a TikZ figure, compile `images/<name>.tex` to `.pdf` |

---

## 4. Setup guide (copy-paste)

### The standard `.gitignore` (`GITIGNORE_LINES`)

This is exactly what `lgit repo init` creates or adds to `.gitignore` — it blocks temporary build files in the LaTeX source but **unblocks (`!`)** them inside `others/` and `.paper_materials/`, so training logs and experiment outputs are still committed to GitHub:

```gitignore
.leafgit/
/build/
/*.pdf
*.aux
*.bbl
*.log
*.out
*.toc
*.lof
*.lot
*.blg
*.fls
*.fdb_latexmk
*.synctex.gz
*.nav
*.snm
*.xdv
!others/**/*.aux
!others/**/*.bbl
!others/**/*.log
!others/**/*.out
!others/**/*.toc
!others/**/*.lof
!others/**/*.lot
!others/**/*.blg
!others/**/*.fls
!others/**/*.fdb_latexmk
!others/**/*.synctex.gz
!others/**/*.nav
!others/**/*.snm
!others/**/*.xdv
!.paper_materials/**/*.aux
!.paper_materials/**/*.bbl
!.paper_materials/**/*.log
!.paper_materials/**/*.out
!.paper_materials/**/*.toc
!.paper_materials/**/*.lof
!.paper_materials/**/*.lot
!.paper_materials/**/*.blg
!.paper_materials/**/*.fls
!.paper_materials/**/*.fdb_latexmk
!.paper_materials/**/*.synctex.gz
!.paper_materials/**/*.nav
!.paper_materials/**/*.snm
!.paper_materials/**/*.xdv
```

> **Note:** LeafGit compiles into `build/`, which is ignored. The `/*.pdf` line only ignores PDFs in the **root folder** (such as `main.pdf`), so `images/*.pdf` figures are still committed to Git. If you use `biblatex`/`biber` or `beamer`, which also produce `*.bcf`, `*.run.xml`, `*.vrb`, just add them to `.gitignore` — Git-ignored files are not pushed to Overleaf either.

### (a) Creating a new repo

The standard order for a new paper:

```bash
mkdir -p ~/papers/my-paper && cd ~/papers/my-paper
git init -b main
lgit register . --name my-paper --overleaf-id <OVERLEAF_ID>
lgit repo init --title "My Paper Title"
lgit repo check
```

For a **new thesis**, just add `--type thesis` at the `repo init` step:

```bash
mkdir -p ~/papers/my-thesis && cd ~/papers/my-thesis
git init -b main
lgit register . --name my-thesis --overleaf-id <OVERLEAF_ID>
lgit repo init --type thesis --title "My Thesis Title"
lgit repo check --strict
```

Once `lgit repo check` reports `matches the standard layout`, make the first commit and (optionally) push to GitHub / enable Git LFS:

```bash
git add .
git commit -m "chore: initialize standard paper layout"
git remote add origin https://github.com/<user>/<repo>.git
git push -u origin main

# Optional: enable Git LFS for large files in .paper_materials/ and others/
lgit repo init-lfs
# Optional: import the initial materials and install the /leafgit-remote hook
lgit materials import /path/to/idea.md --kind idea
lgit remote init-hooks
```

*(Note: if there is no Overleaf project yet at the start, you can leave out `--overleaf-id` — the project gets the ID `local_only`.)*

### (b) Standardizing an old, messy repo

```bash
cd ~/papers/existing-paper
# 1. Make sure it is a Git repo (skip if .git/ already exists) and register it with LeafGit
git init -b main   # only if it is not a Git repo yet
lgit register . --name existing-paper --overleaf-id <OVERLEAF_ID>

# 2. See all current errors & warnings
lgit repo check

# 3. Add what is missing (.gitignore, refs.bib, images/, others/data/, .paper_materials/, skills/)
#    Does NOT overwrite main.tex or existing files
lgit repo init
```

Next, handle each group of problems that `lgit repo check` reports:

```bash
# Remove build products committed to Git by mistake (the files on disk are not deleted)
git rm --cached --ignore-unmatch *.aux *.bbl *.blg *.fdb_latexmk *.fls *.log *.out *.synctex.gz *.toc *.lof *.lot *.nav *.snm *.xdv main.pdf

# Move section/chapter .tex files, figures and data/scripts into the right folders
mkdir -p sections images others/scripts
git mv intro.tex sections/introduction.tex
git mv fig1.pdf images/fig1.pdf
git mv plot.py others/scripts/plot.py

# If there are files > 50 MB / 100 MB, enable Git LFS
lgit repo init-lfs

# Check again until there are no errors/warnings
lgit repo check --strict

# Preview the Overleaf sync, then sync for real
lgit sync --dry-run
lgit sync
```

### (c) Cloning a repo to a second machine

One command to clone, register and reload the AI session history from `.paper_materials/agent_sessions/records/` (on a secondary machine, also run `lgit config --device laptop --role secondary`):

```bash
lgit bootstrap https://github.com/<user>/<repo>.git --dir ~/papers/my-paper --name my-paper --overleaf-id <OVERLEAF_ID>
lgit repo check -p my-paper
```

### Checking several projects at once

```bash
lgit ps                         # status of all projects (ok|missing|no git, branch, changes, Overleaf)
lgit ps --json                  # JSON output for scripts / AI agents (then pass -p <name>)
lgit repo check --all           # check all registered repos (errors -> exit code 1)
lgit repo check --all --strict  # treat warnings as errors too (good before submitting / in CI)
```

---

## 5. Quick checklist before syncing / submitting

- [ ] The repo path is under `$HOME` or `/mnt`, with no spaces and no hidden folder, on `btrfs`/`ext2`/`ext3`/`ext4`/`xfs` (if SELinux is on).
- [ ] Registered with `lgit register`, and `lgit repo check --strict` reports `matches the standard layout` (or `lgit repo check --all` for several papers).
- [ ] `main.tex` holds only the preamble and `\input{sections/...}` (paper) or `\input{frontmatter/abstract}` + `\include{chapters/...}` (thesis); all references are in `refs.bib`.
- [ ] All figures (including TikZ `.tex` and the compiled `.pdf`) are in `images/` and referenced with `\includegraphics` in `.tex`; no `.tex` file imports from `others/`.
- [ ] PaperOrchestra/review materials are in `.paper_materials/`; other data, scripts and notebooks are in `others/<purpose>/` and are not left out of GitHub by `.gitignore`.
- [ ] Large files (>50 MB / 100 MB) are managed with Git LFS (`lgit repo init-lfs`).
- [ ] No secret files, tokens or cookies (`.env`, `cookies.*`, `*.pem`, `*.key`, ...) in the repo.
- [ ] No source text file exceeds 2 MB (`2,097,152` characters).
- [ ] Citations are checked and the compile is clean: `lgit bib verify` and `lgit compile`.
