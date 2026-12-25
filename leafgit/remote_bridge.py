"""Real-time /leafgit-remote bridge between ai-agents container (Claude/Agy/Codex) and LeafGit."""

from __future__ import annotations

import contextlib
import fcntl
import json
import re
import shutil
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from leafgit.agent_sessions import AgentSessionStore, get_device_id, save_active_remote
from leafgit.fsutil import atomic_write_text

REMOTE_URL_RE = re.compile(
    r"https://("
    r"claude\.ai/code/[^\s\x1b\"'<>]+"
    r"|antigravity\.google/[^\s\x1b\"'<>]+"
    r"|chatgpt\.com/codex[^\s\x1b\"'<>]*"
    r")"
)

LEAFGIT_REMOTE_COMMAND_MD = """---
description: Bind live Claude/Agy/Codex session to LeafGit Web UI alongside /remote-control
---

# `/leafgit-remote` — Real-Time LeafGit Remote Session Sync

You are connecting this live local AI session to the **LeafGit MCP server** so that:
1. It is mapped in real time to **LeafGit Web UI (Tab 5)** and
   `.paper_materials/agent_sessions/active_remotes.json`.
2. If you also enabled official **Claude Web `/remote-control`** (or **Antigravity Web**),
   pass that URL as `remote_url` so both remote interfaces stay synchronized simultaneously.

## Steps to Execute Immediately
1. Call MCP tool `bind_remote_session` with:
   - `provider`: `"claude"` (or `"agy"` / `"codex"`)
   - `session_title`: concise title of the paper task we are working on
   - `remote_url`: the `/remote-control` URL if provided in `$ARGUMENTS`
     (e.g. `https://claude.ai/code/...`)
   - `model_name`: your active model name
2. Confirm the bound `session_uid` and LeafGit Web UI link to the user.
3. After each completed editing step, call `push_remote_turn` (unless the automatic Claude Code
   hook is active) to keep LeafGit Web UI synchronized in real time.

User arguments: $ARGUMENTS
"""

HOOK_SYNC_SCRIPT = '''#!/usr/bin/env python3
"""Stdlib-only Claude Code Hook script streaming live session events to LeafGit."""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path


def _read_last_assistant_turn(transcript_path: str) -> tuple[str, str | None]:
    p = Path(transcript_path)
    if not transcript_path or not p.is_file():
        return "", None
    last_text = ""
    model_name = None
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines()[-40:]:
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
        if msg.get("model"):
            model_name = str(msg["model"])
        if obj.get("type") == "assistant" or msg.get("role") == "assistant":
            content = msg.get("content", "")
            if isinstance(content, str) and content.strip():
                last_text = content.strip()
            elif isinstance(content, list):
                parts = [
                    str(b.get("text", "")).strip()
                    for b in content
                    if isinstance(b, dict) and b.get("type") == "text" and b.get("text")
                ]
                if parts:
                    last_text = "\\n".join(parts)
    return last_text[:4000], model_name


def main() -> None:
    raw = sys.stdin.read().strip()
    if not raw:
        return
    try:
        hook_data = json.loads(raw)
    except json.JSONDecodeError:
        return
    if not isinstance(hook_data, dict):
        return

    event = str(hook_data.get("hook_event_name") or "Stop")
    session_id = str(hook_data.get("session_id") or "")
    transcript = str(hook_data.get("transcript_path") or "")
    prompt_text = str(hook_data.get("prompt") or "")

    assistant_text = ""
    model_name = None
    if event in {"Stop", "PreCompact"}:
        assistant_text, model_name = _read_last_assistant_turn(transcript)

    payload = {
        "provider": "claude",
        "native_session_id": session_id,
        "hook_event": event,
        "user_message": prompt_text,
        "assistant_message": assistant_text,
        "model_name": model_name,
        "is_compaction": event == "PreCompact",
        "repo": str(Path(__file__).resolve().parents[2]),
    }
    base_url = os.environ.get("LEAFGIT_URL", __LEAFGIT_URL_JSON__).rstrip("/")
    req = urllib.request.Request(
        f"{base_url}/api/remote-sync/event",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    token = os.environ.get("LEAFGIT_AUTH_TOKEN", "").strip()
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=3):
            pass
    except Exception:
        pass


if __name__ == "__main__":
    main()
'''


def extract_remote_url(text: str | None) -> str | None:
    """Extract an official Claude Web, Antigravity Web, or Codex Web URL if present."""
    if not text:
        return None
    m = REMOTE_URL_RE.search(text)
    return m.group(0) if m else None


def process_remote_sync_event(
    payload: dict[str, Any],
    session_store: AgentSessionStore,
    repo_path: Path,
    project: str,
) -> dict[str, Any]:
    """Process a real-time sync event from /leafgit-remote MCP tool or Claude Code Hook."""
    provider = str(payload.get("provider") or "claude").strip() or "claude"
    native_uid = str(payload.get("native_session_id") or payload.get("session_uid") or "").strip()
    title = str(payload.get("session_title") or f"Live {provider.title()} Remote Session").strip()
    model_name = payload.get("model_name")
    user_msg = str(payload.get("user_message") or "").strip()
    asst_msg = str(payload.get("assistant_message") or "").strip()
    is_compaction = bool(payload.get("is_compaction")) or payload.get("hook_event") == "PreCompact"

    remote_url = (
        str(payload.get("remote_url") or "").strip()
        or extract_remote_url(user_msg)
        or extract_remote_url(asst_msg)
    )

    sessions = session_store.list_sessions(project=project, limit=100)
    # Claude writes its session id with dashes; a LeafGit chat is the same id without them.
    same = {native_uid, native_uid.replace("-", "")} if native_uid else set()
    existing = next((s for s in sessions if s.session_uid in same), None)

    if existing is None:
        session = session_store.log_session(
            project=project,
            agent_name=provider,
            model_name=model_name,
            session_title=title,
            user_intent=user_msg,
            agent_response_summary=asst_msg,
            remote_url=remote_url or None,
            status="live",
            repo_path=repo_path,
            session_uid=native_uid or None,
        )
        sid = session.id
        uid = session.session_uid
    else:
        sid = existing.id
        uid = existing.session_uid
        if remote_url:
            session_store.update_remote_url(sid, remote_url, repo_path=repo_path)
        if is_compaction:
            session_store.compact_session(sid, summary=asst_msg or None, repo_path=repo_path)
        else:
            if user_msg:
                session_store.add_message(sid, "user", user_msg, repo_path=repo_path)
            if asst_msg:
                session_store.add_message(sid, "assistant", asst_msg, repo_path=repo_path)

    if remote_url:
        save_active_remote(
            repo_path=repo_path,
            provider=provider,
            url=remote_url,
            device_id=get_device_id(),
            model_name=model_name,
            session_uid=uid,
        )

    detail = session_store.get_session_detail(sid)
    return {
        "session_id": sid,
        "session_uid": uid,
        "provider": provider,
        "remote_url": remote_url or (detail["session"]["remote_url"] if detail else None),
        "compacted": is_compaction,
    }


def remote_command_installed(repo_path: Path) -> bool:
    """Whether /leafgit-remote and its hooks are in this repo."""
    root = repo_path.resolve()
    try:
        settings = (root / ".claude" / "settings.local.json").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return "leafgit_hook_sync.py" in settings and all(
        (root / name).is_file()
        for name in (
            ".claude/commands/leafgit-remote.md",
            ".paper_materials/agent_sessions/leafgit_hook_sync.py",
        )
    )


def install_remote_command_and_hooks(
    repo_path: Path, leafgit_url: str = "http://localhost:8765"
) -> dict[str, str]:
    """Install /leafgit-remote slash command and stdlib Claude Code real-time hooks into a repo."""
    clean_url = leafgit_url.strip().rstrip("/")
    if not clean_url.startswith(("http://", "https://")) or any(
        ch in clean_url for ch in ("\r", "\n", "\x00")
    ):
        raise ValueError(f"Invalid LeafGit URL: {leafgit_url!r}")
    url_json = json.dumps(clean_url)

    root = repo_path.resolve()
    cmd_dir = root / ".claude" / "commands"
    cmd_file = cmd_dir / "leafgit-remote.md"
    atomic_write_text(cmd_file, LEAFGIT_REMOTE_COMMAND_MD)

    hook_dir = root / ".paper_materials" / "agent_sessions"
    hook_script = hook_dir / "leafgit_hook_sync.py"
    atomic_write_text(hook_script, HOOK_SYNC_SCRIPT.replace("__LEAFGIT_URL_JSON__", url_json))

    settings_file = root / ".claude" / "settings.local.json"
    existing_cfg: dict[str, Any] = {}
    if settings_file.is_file():
        try:
            loaded = json.loads(settings_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing_cfg = loaded
        except (json.JSONDecodeError, OSError, UnicodeDecodeError):
            # Often one comma too many: the author's permissions in it must not be lost.
            shutil.copy2(settings_file, settings_file.with_name(f"{settings_file.name}.bak"))

    hooks = existing_cfg.get("hooks")
    if not isinstance(hooks, dict):
        hooks = {}
        existing_cfg["hooks"] = hooks
    hook_cmd = "python3 .paper_materials/agent_sessions/leafgit_hook_sync.py"
    entry = {"hooks": [{"type": "command", "command": hook_cmd}]}
    for event_name in ("UserPromptSubmit", "Stop", "PreCompact"):
        ev_list = hooks.get(event_name)
        if not isinstance(ev_list, list):
            ev_list = []
            hooks[event_name] = ev_list
        if not any(
            isinstance(item, dict)
            and isinstance(item.get("hooks"), list)
            and any(isinstance(h, dict) and h.get("command") == hook_cmd for h in item["hooks"])
            for item in ev_list
        ):
            ev_list.append(entry)

    atomic_write_text(settings_file, json.dumps(existing_cfg, indent=2) + "\n")
    bridge_script = hook_dir / "leafgit_agent_bridge.py"
    atomic_write_text(bridge_script, AGENT_BRIDGE_SCRIPT.replace("__LEAFGIT_URL_JSON__", url_json))
    return {
        "command_file": cmd_file.relative_to(root).as_posix(),
        "hook_script": hook_script.relative_to(root).as_posix(),
        "bridge_script": bridge_script.relative_to(root).as_posix(),
        "settings_file": settings_file.relative_to(root).as_posix(),
        "leafgit_url": clean_url,
    }


AGENT_BRIDGE_SCRIPT = '''#!/usr/bin/env python3
"""Stdlib 2-way runner inside ai-agents container: dispatches LeafGit chat shell prompts to
native claude / agy / codex CLI and streams real replies back to LeafGit Tab 5."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

# the paper this script was written into; none when the text is run without a file
REPO = str(Path(__file__).resolve().parents[2]) if "__file__" in globals() else ""


def _api_request(base_url: str, path: str, payload: dict | None = None) -> dict:
    url = f"{base_url.rstrip('/')}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data else {}
    token = os.environ.get("LEAFGIT_AUTH_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        url, data=data, headers=headers, method="POST" if data else "GET"
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _claude_commands(prompt: str, session_uid: str, model: str | None) -> list[list[str]]:
    """Resume the chat's Claude conversation; on its first turn, create it under that id."""
    base = ["claude", "-p"]
    if model and not model.startswith("-"):
        base.extend(["--model", model])
    tail = ["--", prompt]  # everything after "--" is read as prompt text
    try:
        sid = str(uuid.UUID(session_uid))  # LeafGit chat ids are UUIDs without dashes
    except ValueError:
        return [base + tail]
    return [base + ["--resume", sid] + tail, base + ["--session-id", sid] + tail]


def _agy_state_path() -> str:
    default = os.path.join(os.path.expanduser("~"), ".leafgit_bridge_agy.json")
    return os.environ.get("LEAFGIT_BRIDGE_STATE", default)


def _agy_conversations() -> dict:
    """LeafGit chat id -> agy conversation id, kept across bridge restarts."""
    try:
        with open(_agy_state_path(), encoding="utf-8") as fp:
            data = json.load(fp)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _agy_command(prompt: str, session_uid: str) -> list[str]:
    cmd = ["agy", "-p", prompt, "--output-format", "json"]  # agy rejects positional prompts
    conversation = _agy_conversations().get(session_uid)
    if conversation:
        cmd.extend(["--conversation", conversation])
    return cmd


def _agy_reply(stdout: str, session_uid: str) -> str:
    try:
        data = json.loads(stdout)
        reply = str(data["response"]).strip()
    except (ValueError, KeyError, TypeError):
        return stdout.strip()
    conversation = str(data.get("conversation_id") or "")
    if session_uid and conversation and not conversation.startswith("-"):
        state = _agy_conversations()
        state[session_uid] = conversation
        try:
            with open(_agy_state_path(), "w", encoding="utf-8") as fp:
                json.dump(state, fp)
        except OSError as exc:
            print(f"[leafgit-bridge] cannot save agy conversation: {exc}", file=sys.stderr)
    return reply


def _run_native_cli(provider: str, prompt: str, session_uid: str, model: str | None) -> str:
    timeout_s = int(os.environ.get("LEAFGIT_BRIDGE_TIMEOUT", "300"))
    if provider == "claude":
        commands = _claude_commands(prompt, session_uid, model)
    elif provider == "codex":
        commands = [["codex", "exec", "--", prompt]]
    else:
        commands = [_agy_command(prompt, session_uid)]
    try:
        for cmd in commands:
            proc = subprocess.run(
                cmd, text=True, capture_output=True, timeout=timeout_s, check=False
            )
            if proc.returncode == 0 or "No conversation found" not in proc.stderr + proc.stdout:
                break
    except FileNotFoundError:
        return f"({provider} CLI binary not found in PATH)"
    except subprocess.TimeoutExpired:
        return f"({provider} timed out after {timeout_s}s)"
    except OSError as exc:
        return f"({provider} execution error: {exc})"
    stdout = (proc.stdout or "").strip()
    if provider not in ("claude", "codex"):
        stdout = _agy_reply(stdout, session_uid)
    output = stdout or (proc.stderr or "").strip()
    return output or f"({provider} exited with code {proc.returncode})"


def run_once(base_url: str, provider: str | None = None) -> int:
    q = f"?repo={urllib.parse.quote(REPO)}"
    if provider:
        q += f"&provider={urllib.parse.quote(provider)}"
    data = _api_request(base_url, f"/api/remote-sync/pending{q}")
    items = data.get("prompts") or []
    for item in items:
        reply = _run_native_cli(
            item.get("provider", "claude"),
            item.get("prompt", ""),
            item.get("session_uid", ""),
            item.get("model_name"),
        )
        _api_request(
            base_url,
            "/api/remote-sync/event",
            payload={
                "provider": item.get("provider", "claude"),
                "native_session_id": item.get("session_uid", ""),
                "assistant_message": reply,
                "model_name": item.get("model_name"),
                "repo": REPO,
            },
        )
    return len(items)


def main() -> None:
    base_url = os.environ.get("LEAFGIT_URL", __LEAFGIT_URL_JSON__)
    provider = sys.argv[1] if len(sys.argv) > 1 else None
    print(f"[leafgit-bridge] Listening on {base_url} (provider={provider or 'all'})")
    while True:
        try:
            run_once(base_url, provider)
        except Exception as exc:
            print(f"[leafgit-bridge] poll warning: {exc}", file=sys.stderr)
        time.sleep(1.5)


if __name__ == "__main__":
    main()
'''


def _pending_queue_path(repo_path: Path) -> Path:
    return repo_path.resolve() / ".paper_materials" / "agent_sessions" / "pending_prompts.json"


@contextlib.contextmanager
def _queue_lock(repo_path: Path) -> Iterator[Path]:
    qpath = _pending_queue_path(repo_path)
    qpath.parent.mkdir(parents=True, exist_ok=True)
    lock_path = qpath.with_suffix(".lock")
    with lock_path.open("a+", encoding="utf-8") as lock_fp:
        fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX)
        try:
            yield qpath
        finally:
            fcntl.flock(lock_fp.fileno(), fcntl.LOCK_UN)


def _read_queue_items(qpath: Path) -> list[dict[str, Any]]:
    if not qpath.is_file():
        return []
    try:
        raw = json.loads(qpath.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            return []
        return [it for it in raw if isinstance(it, dict)]
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return []


def enqueue_outbound_prompt(
    repo_path: Path,
    provider: str,
    prompt: str,
    session_uid: str = "",
    model_name: str | None = None,
) -> dict[str, Any]:
    """Queue a user prompt from the thin Chatbot Shell for native claude/agy/codex execution."""
    entry = {
        "id": uuid.uuid4().hex[:12],
        "provider": provider.strip() or "claude",
        "session_uid": session_uid.strip(),
        "model_name": model_name,
        "prompt": prompt,
        "created_at": datetime.now(UTC).isoformat(),
    }
    with _queue_lock(repo_path) as qpath:
        items = _read_queue_items(qpath)
        items.append(entry)
        atomic_write_text(qpath, json.dumps(items, indent=2) + "\n")
    return entry


def pop_pending_prompts(repo_path: Path, provider: str | None = None) -> list[dict[str, Any]]:
    """Atomically claim and return queued outbound prompts for a native provider CLI."""
    with _queue_lock(repo_path) as qpath:
        items = _read_queue_items(qpath)
        if not items:
            return []
        if not provider:
            atomic_write_text(qpath, "[]\n")
            return items
        matched = [it for it in items if it.get("provider") == provider]
        remaining = [it for it in items if it.get("provider") != provider]
        atomic_write_text(qpath, json.dumps(remaining, indent=2) + "\n")
        return matched
