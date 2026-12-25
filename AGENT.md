# LeafGit AI Agent Operating Guide (`claude` CLI & `agy` CLI)

This repository is managed by **LeafGit (`lgit`)** with Dual-Mode MCP (Streamable HTTP `/mcp`, SSE `/mcp/sse`, and `stdio`) and the **PaperOrchestra** 5-stage scientific writing pipeline.

## 1. Connect via MCP & Register the Repository

LeafGit is installed in the same Fedora Toolbx as you. `lgit mcp-config` prints the client configuration:

- **Claude Code (`claude` CLI):**
  ```bash
  claude mcp add leafgit -- lgit mcp
  ```
- **Antigravity (`agy` CLI):** add to `mcp_config.json`:
  ```json
  {"mcpServers": {"leafgit": {"command": "lgit", "args": ["mcp"]}}}
  ```

While the author's server runs (`lgit up`), HTTP also works: `http://127.0.0.1:8765/mcp?agent=<name>`.

**Discover & select the project first:** Before running project-scoped commands or edits, inspect the registered projects with **`lgit ps --json`** (CLI) or **`list_projects()`** (MCP). `lgit ps [--json]` lists every registered project with its state (`ok`, `missing`, `no git`), Git branch, number of changed files, Overleaf link status, path, and active marker (`*`). Pick the target project name and pass **`-p <name>`** on `lgit` CLI calls (or `project="<name>"` on MCP tool calls) so you never accidentally operate on the wrong paper.

**Register before use:** if the repository is missing from `lgit ps --json`, register it first:

```bash
cd /path/to/paper-repo
lgit register --name <project> --overleaf-id <OVERLEAF_ID>
```

If a repository is missing the standard folders/files, call `init_repo_layout(project=..., title=..., kind="paper")` (or `kind="thesis"`) — it only adds what is missing and never moves, renames, or overwrites existing files.

**The author owns the links — never create or choose one:** which Overleaf project and which NotebookLM notebook a paper uses is the author's decision. **Never create** an Overleaf project or a notebook (not through LeafGit, `overleaf`, `notebooklm` or any other tool), and never link, unlock or relink one. `lgit ps --json` shows what each paper is linked to (`overleaf_name`, `notebook_title`, `*_locked`). If a link is missing or looks wrong, stop and ask the author to run `lgit link overleaf|notebooklm -p <name>` or to use Settings > Active paper.

**When Overleaf or NotebookLM is unavailable, keep working.** Compiling, checks and Git do not need either. `notebooklm_query` answers from the local `.bib` files and `materials/REFERENCES.md` and says why in `degraded`. If a sync fails, tell the author, and use `export_zip()` (`lgit export-zip`) when the paper has to be uploaded to Overleaf by hand. Never work around a failed sign-in yourself.

## 2. Where Every File Goes

Follow the standard repository layout (details in `docs/PROJECT_LAYOUT.md`):

| Content | Location | Synced to GitHub? | Synced to Overleaf? |
|---|---|---|---|
| Main entry & bibliography | `main.tex`, `refs.bib` | Yes | Yes |
| Paper sections (`\input`) | `sections/<name>.tex` | Yes | Yes |
| Thesis front matter & chapters | `frontmatter/<name>.tex` (`\input`), `chapters/<name>.tex` (`\include`) | Yes | Yes |
| All figures (raster, vector, standalone TikZ `.tex` & compiled `.pdf`) | `images/` | Yes | Yes (`.pdf` only when referenced by `\includegraphics`) |
| Standalone LaTeX tables / appendices / style files | `tables/`, `appendices/`, `styles/` | Yes | Yes |
| Research inputs & AI workflow artifacts read by PaperOrchestra / agents | `.paper_materials/` (`01_idea_summary.md`, `02_experimental_logs/`, `03_latex_template/`, `04_conference_guideline.md`, `reviews/`, `agent_sessions/`) | Yes (except Git-ignored files) | **Never** |
| All other project data, scripts, notebooks, raw exports | `others/<purpose>/` (e.g. `others/data/`, `others/scripts/`) | Yes (except Git-ignored files) | **Never** (and never `\input`/`\includegraphics` from `others/`) |
| Mandatory writing & TikZ skills | `skills/` | Yes | **Never** |
| PDFs of the references | `.ref/` (written by LeafGit: `ref_draft_pdf`, `ref_commit_pdf`) | **Never** (this computer only) | **Never** |
| Agent operating guides | `AGENT.md`, `AGENTS.md`, `CLAUDE.md` | Yes | **Never** |
| Secrets, tokens, cookies, private keys | **Never inside the repository** | **Never** | **Never** |

Git-ignored files never go to Overleaf (except PDF figures included via `\includegraphics`). Keep filenames ASCII without spaces (`[A-Za-z0-9._/+-]`), keep text files under Overleaf's 2 MB limit, and use Git LFS (`lgit repo init-lfs`) for large files (>50 MB warning, >100 MB error).

## 3. Mandatory Skills, PaperOrchestra, Layout Check & TikZ Rules

0. **Global paper skills (if installed, see `global-skills/` in the LeafGit source):** start with `paper-workflow-orchestrator`; it brings in `academic-prose-guard`, `fact-and-citation-lock`, `latex-figure-craft`, `critical-peer-reviewer` and `git-overleaf-release-guard`. The repository's own `skills/` (including `proj-*`) override them where they differ.
1. **Load Paper Skills FIRST (Mandatory):** Before writing or editing any section, call `list_paper_skills()` and `get_paper_skill(<skill_name>)` (e.g. `ieee-academic-style`, `orchestra_section_dispatch`, `acm_sigconf`; for a thesis start with `thesis-chapter-orchestrator`; the old names `ieee_conference`, `tikz_diagram`, `notebooklm_research` still work). `list_paper_skills(task="what the author asked for")` names the few that fit the request and this paper. `list_paper_skills()` returns the locked Core skills (with their `category`) and the files in `<repo>/skills/`. When the author attaches `@skill` chips, their text is already at the top of your message. Never fabricate results for a reviewer item marked Needs Exp: `create_review_scoped_edit` refuses it until a new log is in `.paper_materials/02_experimental_logs/`, and refuses a span that does not exist.
2. **Inspect Materials:** Call `orchestra_status()` and `orchestra_get_materials()` to read `.paper_materials/`.
3. **TikZ Figures (`images/` folder — Synced to Overleaf):**
   - ALL figures (papers & theses) MUST live in `images/`.
   - Always use `create_and_compile_tikz_figure(figure_name, tikz_code, layout, caption)` to create standalone `images/<name>.tex`, compile to `images/<name>.pdf`, and import into `main.tex`.
4. **Literature (Introduction, Related Work, baselines, rebuttals):** NotebookLM has read the cited papers. Work with it as with a colleague who knows them; what you ask and how you write is up to you.
   - `notebooklm_query(question)` talks an idea through: where papers disagree, what they all take for granted, what speaks against a sentence, whether a draft is fair to them. `cite_keys` keeps it to some papers, and `after=<id>` goes on from an answer. It does not know this paper, so tell it what matters.
   - `ref_query(cite_keys, question)` gets facts about certain papers (closer with `each=True`), `ref_search(words)` their exact words, `ref_list()` shows what each paper is about and which NotebookLM has. Ask rather than read PDFs or `.ref/`: `read_cited_paper(cite_key, full_text=True)` costs about ten times as much.
   - Two things hold for the result. Write nothing about a paper from memory. And `ref_check(text=...)` or `ref_check(file=...)` finds nothing wrong before you call a text with citations done; only the author can accept a sentence that its paper does not support, and PaperOrchestra does not go on to Writing before. It also finds sentences that take over a paper's wording. Write as a researcher writes an article: take what a paper found, say it in your own sentences where your argument needs it, and cite it.
   - `enrich_bib_metadata()` completes the BibTeX, and `verify_citations()` checks the keys.
5. **Reviewer Revisions (`.paper_materials/reviews/`):**
   - Read the skill `leafgit_revise` and work in your own way. `ingest_and_parse_review(review_file)` gives the comments word for word; `update_review_item(...)` records what each is really about, how you would answer it, and later the changed passages and the answer.
   - The author agrees to the direction of big comments (Major, experiments, rebuttals) in LeafGit before you change the paper for them. Propose them together, then wait.
   - When the paper answers a comment, read the skill `revision-closing-check`, read the revised paper as that reviewer, and close it with `resolve_review_item`. If it is refused, mend the paper or tell the author what is left. Never close comments in a batch.
   - Think about the paper first: one good argument often answers several comments, and a changed claim has to change everywhere. Never invent a result, never promise. `review_check()` finds nothing open before you call the revision done; `export_rebuttal_letter()` writes the letter.
6. **Layout Check, Compile, Commit, Sync & Session Log:** Before syncing, call `check_repo_layout()` and resolve all `error` findings (and warnings where practical). Then run `compile_project()`, `git_commit_and_push()`, `sync_3way()`, and **always** call `log_agent_session(...)` at the end of every task.

## 4. Mandatory Session Logging

After completing **every** writing, editing, or review task, you **MUST** call:

```text
log_agent_session(
  agent_name="claude",          # or "agy"
  session_title="Short title",
  user_intent="What the user asked for",
  agent_response_summary="Concise summary of edits, compile status, and commit SHA"
)
```

This records the session in LeafGit's SQLite audit log and appends a git-friendly summary to `.paper_materials/agent_sessions/sessions.jsonl` (excluded from Overleaf sync).

## For maintainers of LeafGit itself

This guide is for writing papers. The rules for releasing LeafGit are in `CLAUDE.md`, "Releases".
