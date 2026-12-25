# LeafGit (`lgit`)

**Write LaTeX papers on your own computer, with AI agents beside you, and keep them in step with GitHub and Overleaf Free.**

![The Web IDE: files, LaTeX source and the compiled PDF side by side](https://raw.githubusercontent.com/Duy-Huan/leafgit/main/docs/screenshots/intro-ide.png)

LeafGit runs on your machine and works on ordinary Git repositories. You edit, compile and review in the browser; Claude Code, Codex or Antigravity work on the same paper. Give an agent its own Git worktree, and nothing it writes reaches your main version until you merge it.

### Agents write in their own copy

Open a chat, give the agent a task and attach the skills it should follow. With a Git worktree for the chat, its changes stay apart from your paper.

![An agent chat that works in its own worktree](https://raw.githubusercontent.com/Duy-Huan/leafgit/main/docs/screenshots/intro-chat.png)

### You decide what goes in

The Merge Center shows what changed, word by word. Take all of it or only the parts you agree with.

![The Merge Center with the changes of a worktree](https://raw.githubusercontent.com/Duy-Huan/leafgit/main/docs/screenshots/intro-merge.png)

### Teach it your house rules

Skills are plain Markdown files in the paper's `skills/` folder. Write them on the page or in any editor: they show up within seconds. The locked, gold Core skills come with LeafGit.

![The Skills tab with the folder tree and the editor](https://raw.githubusercontent.com/Duy-Huan/leafgit/main/docs/screenshots/intro-skills.png)

### Answer reviewers comment by comment

LeafGit splits a review into its comments, word for word. An agent proposes how to answer each one, you agree or change the direction, and the answers go into the rebuttal letter.

![Reviewer comments with the proposed answers](https://raw.githubusercontent.com/Duy-Huan/leafgit/main/docs/screenshots/intro-reviews.png)

### References you can check

Find papers, keep their PDFs on your computer, and check whether each citing sentence says what the cited paper says.

![The reference manager](https://raw.githubusercontent.com/Duy-Huan/leafgit/main/docs/screenshots/intro-references.png)

### Also included

- **Safe three-way sync** between your repository, GitHub and Overleaf Free (powered by [`dylantmoore/overleaf-cli`](https://github.com/dylantmoore/overleaf-cli)). A conflict stops the sync and waits for you.
- **NotebookLM** as a research colleague for you and your agents.
- **VS Code in the browser**, web terminals, and remote work over SSH.
- **Three ways in:** the Web IDE, the `lgit` command line, and an MCP server with 73 tools for any agent that speaks MCP.

*The pictures show an invented paper.* Overleaf and NotebookLM are reached through unofficial tools; when one of them fails, compiling, Git and the MCP server keep working.

> **Documentation:**
> - System architecture: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)
> - Full User Guide (with CLI reference): [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md)
> - Standard Paper & Thesis Repository Layout: [`docs/PROJECT_LAYOUT.md`](docs/PROJECT_LAYOUT.md)
> - Instructions for AI agents writing papers: [`AGENT.md`](AGENT.md)

---

## 1. Install

Each GitHub release carries, side by side, a package for every system and `SHA256SUMS`. The npm package is `@winxkin/leafgit`. Nothing is signed (signing needs paid accounts).

| System | File | Install |
|---|---|---|
| Fedora (Toolbx) | `leafgit-<version>-1.noarch.rpm` | the steps below |
| Debian 12+, Ubuntu 24.04+ | `leafgit_<version>_amd64.deb` / `_arm64.deb` | `sudo apt update && sudo apt install ./leafgit_*.deb` |
| Windows (WSL2) | `leafgit-<version>-windows-setup.exe` | run it (`wsl --install` first if WSL is not set up) |

Opening an unsigned installer: on **Windows** SmartScreen, **More info** → **Run anyway**. Requirements, sign-ins, updating and removing per system are in the [User Guide](docs/USER_GUIDE.md). `lgit update` always fetches the package matching the way you installed.

The rest of this section is the Fedora install.

### Inside a Fedora Toolbx

LeafGit is one `noarch` RPM that you install **inside** the toolbox your agent CLIs run in. Nothing is installed on the host.

### Requirements

- Fedora with `toolbox`, and a Fedora 45 toolbox (the release CI installs the RPM in `fedora-toolbox:45`).
- `sudo` inside that toolbox.
- Firefox on the **host**, for the Overleaf and NotebookLM sign-ins.
- Internet access and a few GB of free disk if the toolbox does not have TeX Live yet.

The examples use a toolbox named `ai-agents`; replace it with yours (`toolbox list`). To make a new one: `toolbox create ai-agents`.

### Step 1: download

```bash
toolbox enter ai-agents
cd ~/Downloads
gh release download -R Duy-Huan/leafgit -p '*.noarch.rpm'    # latest release
```

Without a signed-in `gh`, download `leafgit-<version>-1.noarch.rpm` in a browser from [GitHub Releases](https://github.com/Duy-Huan/leafgit/releases).

Check the file: the two sha256 values must be identical. The RPM is not GPG-signed.

```bash
sha256sum leafgit-*.noarch.rpm
gh release view -R Duy-Huan/leafgit --json assets -q '.assets[] | .name + "  " + .digest'
```

### Step 2: install

```bash
sudo dnf install ./leafgit-<version>-1.noarch.rpm
```

dnf lists what it will add (TeX Live, git, gh, nodejs, zenity, the Python libraries, ...) before you confirm. Packages you already have are reused. To preview without changing anything, add `--assumeno`.

### Step 3: start and check

```bash
lgit up      # prints the Web UI and MCP addresses
lgit info    # versions (TeX Live, plugins, tools, agents) and server state; also in Settings → Info
```

Open <http://127.0.0.1:8765> in a browser on the host, then [sign in](#3-sign-in-github-overleaf-notebooklm).

### Step 4: connect your agent (optional)

```bash
claude mcp add --scope user leafgit -- lgit mcp   # Claude Code, run inside the toolbox
claude mcp list                                   # leafgit should be connected
lgit mcp-config                                   # settings for other agents (stdio or HTTP)
```

The stdio form does not need `lgit up`; the HTTP form does.

### Coming from 1.5–1.7 (host RPM or container)

1. On the **host**: `leafgit down && sudo dnf remove leafgit` if the old RPM is installed, and `podman rm -f leafgit` for a container started by hand (it holds port 8765). The 1.7.0 **Update** button cannot reach this version: it fails at the image download and installs nothing.
2. In the **toolbox**: remove the old links if you made them, `sudo rm -f /usr/local/bin/lgit /usr/local/bin/leafgit` (the RPM removes those that point to `/run/host`), then install as above.
3. Register your repos again with `lgit register` and sign in again. Old named volumes (`leafgit-papers`, `leafgit-config`, `leafgit-overleaf`) are left alone; copy your papers out before deleting them.

## 2. Use

```bash
lgit up              # Web UI http://127.0.0.1:8765 and MCP /mcp, in the background; see the note below
lgit info            # versions (TeX Live, plugins, tools, agents) and server state; also in Settings → Info
lgit logs -f
lgit down
cd ~/papers/my-paper
lgit register --name my-paper --overleaf-id <OVERLEAF_PROJECT_ID>
lgit ps              # projects, branch, changes, Overleaf link
lgit link overleaf -p my-paper     # pick the existing project; the choice is locked
lgit link notebooklm -p my-paper
lgit unregister      # forget it; files are untouched
```

There is no autostart: run `lgit up` again after a reboot. The toolbox sees the same paths as the host (`/home`, `/mnt`, `/run/media`), so nothing needs mounting.

> `lgit up` answers on all addresses of the computer and asks for no token, so that a phone or laptop on your Tailscale, ZeroTier or home network opens the page by a link. Whoever reaches port 8765 can use the Web IDE and its terminal: on a network you do not trust, run `lgit serve on` (requires a token) or `lgit down`.

> A toolbox is **not** a sandbox. The Web IDE, its terminal and LaTeX compiles can access everything your user can.

### Update

**⚙ Settings → Updates** shows a dot when a newer release exists. In a toolbox terminal run:

```bash
lgit --version         # what is installed
lgit update --check    # only report
lgit update            # download, check sha256, sudo dnf install, restart the server,
                       # then sudo dnf upgrade 'texlive*'
lgit update --no-tex --no-plugins   # LeafGit only
```

**TeX Live is not pinned.** `lgit update` also brings the toolbox's `texlive*` packages to the newest build Fedora ships, and Settings → Updates says when some are waiting. `lgit info` shows the installed TeX Live year; a newer year comes with a newer Fedora toolbox, not with this command. A paper may therefore lay out differently after an update: recompile and check it before submitting.

By hand it is the same as installing: download the newer RPM, `sudo dnf install ./leafgit-<version>-1.noarch.rpm`, then `lgit up`, which restarts a server still running the old version. To go back, download the older release and run `sudo dnf downgrade ./leafgit-<version>-1.noarch.rpm`. Settings, sign-ins and registered projects are kept.

### Plugins (Overleaf and NotebookLM)

The two unofficial tools are plugins that install with the package, in `/usr/lib/leafgit/plugins/`. They can move ahead of LeafGit's releases:

```bash
lgit plugin list                # version in use, shipped or updated
lgit plugin update [name]       # newest of the tool's own project, after asking
lgit plugin reset <name>        # back to the shipped version
```

`lgit update` offers the same (`--no-plugins` to skip) and **Settings → Updates** shows what is newer. A new version is downloaded and run first; it is installed in `/var/lib/leafgit/plugins/` only if it starts, and only after you say yes. LeafGit does not review that code, and it uses your Overleaf or Google sign-in. `overleaf-cli` is taken from the latest commit of its repository and gets LeafGit's patches; if they no longer apply, or it needs other libraries, the update is refused and the old version stays.

### Uninstall

Run these inside the toolbox, **in this order**. Steps 1–3 need LeafGit to still be installed.

```bash
# 1. Stop the server (waits for a running sync)
lgit down

# Only if you use the remote feature; uninstalling does not stop these
lgit connect stop <name>          # on the laptop
tmux -L leafgit kill-server       # running web terminals and agents

# 2. Remove the global paper skills, only if you installed them
/usr/share/leafgit/global-skills/install-global-skills.sh --uninstall

# 3. Disconnect your agents
claude mcp remove --scope user leafgit

# 4. Remove the package and the dependencies nothing else needs
sudo dnf remove leafgit
```

Step 4 also removes both plugins, including updated ones. Read dnf's list before confirming: it should show `leafgit` and the packages that came with it. Anything you had installed yourself stays.

**Your data stays.** dnf never touches your home folder. Delete these only if you also want to drop LeafGit's settings and sign-ins:

| Path | Content |
|---|---|
| `~/.config/leafgit` | Project list, links, NotebookLM sign-in, agent session history |
| `~/.config/overleaf-cli` | Overleaf sign-in |
| `~/.local/share/leafgit` | Server log and LeafGit's Firefox profile (browser sessions) |

```bash
rm -rf ~/.config/leafgit ~/.config/overleaf-cli ~/.local/share/leafgit
```

Inside each paper repo, `.leafgit/` (sync state), `.paper_materials/`, `skills/` and `others/` are part of your project and are left as they are. If you ran `lgit remote init-hooks`, also remove the `/leafgit-remote` command and the LeafGit hooks from that repo's `.claude/` folder (`commands/`, `settings.local.json`). Your `gh` sign-in, Git configuration and papers are not touched.

**Check that it is gone:**

```bash
rpm -q leafgit                 # "package leafgit is not installed"
command -v lgit leafgit        # prints nothing
ls /usr/lib/leafgit /var/lib/leafgit   # neither exists
curl -sS http://127.0.0.1:8765 # connection refused
```

### Troubleshooting

| Symptom | What to do |
|---|---|
| `lgit: command not found` | You are on the host or in another toolbox: `toolbox enter ai-agents`. |
| `Something else already listens on port 8765` | An old LeafGit container is the usual cause (`podman rm -f leafgit` on the host). Or `lgit up --port 8766`. |
| `LeafGit did not start` | Read `~/.local/share/leafgit/server.log`, or `lgit logs`. |
| Web UI unreachable after a reboot | There is no autostart: run `lgit up`. |
| **Sign in with Firefox** or **Open Project** does nothing | They need your desktop session. Run `lgit down && lgit up` from a terminal opened on the desktop, not over SSH. |

## 3. Sign In (GitHub, Overleaf, NotebookLM)

Open **⚙ Settings → Accounts** in the Web UI:

- **GitHub:** `gh auth login` only (no Personal Access Tokens). It is your own `gh` session, so if `gh` is already signed in there is nothing to do. Otherwise click **Sign in with Firefox** or run `lgit auth github`.
- **Overleaf & NotebookLM:** **Sign in with Firefox** opens the host's Firefox with LeafGit's own profile (`~/.local/share/leafgit/firefox`) and keeps the session once it works. From a terminal, `lgit auth overleaf` and `lgit auth notebooklm` open the same window. An Overleaf `overleaf_session2` cookie can also be pasted, or given to `lgit auth overleaf --cookie "..."`.

---

## 4. Repository Layout & Sync Rules

Initialize or verify a paper or thesis repository layout at any time:

```bash
lgit repo init --title "My Paper"              # or --type thesis (never overwrites existing files)
lgit repo check                                # check layout rules; --strict fails on warnings too
lgit repo init-lfs                             # configure Git LFS for .paper_materials/ and others/
```

**What goes to GitHub vs Overleaf:**

- **Git-ignored files** never go to Overleaf — **except** PDF figures included by `\includegraphics` (e.g. `images/fig1.pdf`).
- **`others/`**, **`.paper_materials/`**, **`skills/`**, **`.claude/`**, **`AGENT.md`**, **`AGENTS.md`**, and **`CLAUDE.md`** never go to Overleaf.
- All of the above (except Git-ignored files) **do** go to GitHub.

See [`docs/PROJECT_LAYOUT.md`](docs/PROJECT_LAYOUT.md) for the full paper/thesis tree and every `lgit repo check` rule.

---

## New Papers and Revision Tickets

```bash
lgit new my-paper --template ieee            # or article, thesis; --from-overleaf <project id>
lgit issue new --source "Reviewer 2, comment 4" --type minor-wording --target "sections/method.tex#L45-L62"
lgit issue list
lgit issue show REV-001 --diff
lgit issue approve REV-001                   # or: reject REV-001 --note "..." (terminal only)
lgit issue export-rebuttal --with-latexdiff <base commit>
```

`lgit new` sets up Git (`main` plus a `dev` work branch), the standard layout and, unless `--no-memory`, `.agents/` (memory, skills, tickets), which never goes to Overleaf. GitHub, Overleaf and NotebookLM are optional: create or pick each one (`--github`, `--overleaf`, `--notebooklm`, or plain `lgit new` to be guided); nothing is created without your confirmation, and a new GitHub repository is public unless you choose otherwise. Agents may take a ticket as far as `needs_review`; only you approve it. That is a workflow rule, not a security barrier: an agent with a terminal can still edit the files.

## Work on Your Home PC From a Laptop (SSH)

Install LeafGit the same way on both machines, inside the toolbox. Projects, TeX Live, Git, plugins and agents (claude, agy, codex) run on the PC; the laptop only shows the interface. The two reach each other over your own Tailscale or ZeroTier network, with SSH keys.

On the PC (its host needs `sshd`; `lgit serve status` lists what is missing and changes nothing):

```bash
lgit serve on       # require a token; LeafGit still listens on 127.0.0.1 only
lgit serve open     # open the PC's own Web UI, signed in
```

On the laptop:

```bash
ssh-copy-id you@the-pc
lgit connect scan                # machines on Tailscale / ZeroTier
lgit connect add home            # pick from the scan, or --address and --user
lgit connect home                # tunnel and open http://127.0.0.1:8801
lgit connect list | stop home | remove home
```

The project button in the header lists "This machine" and each server. On a server the header changes colour and names it. Terminals run in `tmux` on the PC, so closing the laptop or restarting the server leaves jobs running; a PC that sleeps or reboots does not. If the tunnel drops, the page shows an error and nothing is run on the laptop instead.

Signing Overleaf or NotebookLM in while on a server (Settings → Accounts, or `lgit connect login home overleaf`) opens Firefox on the laptop with a fresh profile; the cookies are sent over SSH, tested and stored on the PC only. "Open Project..." on a server browses the PC's folders. A dropped connection comes back by itself; Disconnect stays disconnected.

Whoever can SSH into the PC can use it, and the Web UI has a terminal: treat that access as a shell. `lgit down` and uninstalling do not end running `tmux` sessions (`tmux -L leafgit ls`, `tmux -L leafgit kill-server`).

## When Overleaf or NotebookLM Breaks

Both are reached through unofficial tools, so either can stop working at any time. Writing does not stop with them:

| What broke | What still works | What to do |
|---|---|---|
| Overleaf sign-in or `overleaf-cli` | Editing, compiling, checks, commits. `lgit sync` still pushes your commits to GitHub, then reports the Overleaf error. | `lgit export-zip` (or **Sync → Download zip**) packs the sources and figures; upload the zip to Overleaf by hand (**New Project → Upload Project**). |
| NotebookLM sign-in or `notebooklm-py` | Everything else. `notebooklm_query` / `lgit nlm ask` answer from the repository's `.bib` files and `materials/REFERENCES.md` (or `.paper_materials/REFERENCES.md`) and say why. | Sign in again in **Settings → Accounts** when convenient. |

`lgit export-zip [-o FILE] [-p PROJECT]` leaves out what a sync leaves out (`others/`, agent notes, Git-ignored files) and dotfiles.

---

## 5. MCP Integration (Claude Code / Antigravity)

`lgit mcp-config` prints these:

```bash
claude mcp add leafgit -- lgit mcp        # stdio, no server needed
```

```json
{"mcpServers": {"leafgit": {"command": "lgit", "args": ["mcp"]}}}
```

While `lgit up` runs, HTTP also works: `http://127.0.0.1:8765/mcp?agent=<name>`.

---

## Global Paper Skills

`global-skills/` holds six skills that raise the quality of agent-written papers: workflow order, prose, facts and citations, figures and tables, adversarial review, and release safety. Install them for Claude Code, agy, Orca and Hermes Agent, then verify:

```bash
global-skills/install-global-skills.sh          # copies to ~/.agents/global-skills and links each agent
global-skills/verify_global_skills.py           # frontmatter, copies, links (needs PyYAML)
global-skills/verify_global_skills.py --live    # also asks the claude and agy CLIs (uses a little quota)
```

## 6. Local Development & Testing

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

ruff check .
ruff format --check .
mypy leafgit
pytest                              # 100% coverage of leafgit/
lgit ui                             # dev server on http://127.0.0.1:8765

NFPM=/path/to/nfpm packaging/build_rpm.sh   # dist/leafgit-<version>-1.noarch.rpm
NFPM=/path/to/nfpm packaging/build_deb.sh   # dist/leafgit_<version>_{amd64,arm64}.deb
packaging/build_windows.sh                  # after build_deb.sh; needs makensis
packaging/build_macos.sh                    # on a Mac
```
