"""Local Ollama HTTP API client for LeafGit (stdlib-only, zero external dependencies).

Talks directly to the local Ollama daemon (`OLLAMA_HOST`, default `http://127.0.0.1:11434`):
- `list_local_models()`: discovers pulled models via `GET /api/tags`.
- `run_ollama_turn()`: runs multi-turn chat via `POST /api/chat` with optional workspace
  context and safe `<leafgit_edit path="...">...</leafgit_edit>` file edits in `agent` mode.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"
_TAG_TIMEOUT = 1.5
_EDIT_BLOCK_RE = re.compile(
    r'<leafgit_edit\s+path="([^"]+)">\s*\n?(.*?)\n?</leafgit_edit>',
    re.DOTALL,
)


def ollama_host() -> str:
    """Return normalized Ollama base URL from `OLLAMA_HOST` or localhost default."""
    raw = (os.environ.get("OLLAMA_HOST") or DEFAULT_OLLAMA_HOST).strip().rstrip("/")
    if not raw.startswith(("http://", "https://")):
        raw = f"http://{raw}"
    return raw


def _format_size(num_bytes: int | float | None) -> str:
    if not num_bytes or num_bytes <= 0:
        return ""
    gb = float(num_bytes) / (1024**3)
    return f"{gb:.1f} GB" if gb >= 1.0 else f"{float(num_bytes) / (1024**2):.0f} MB"


def list_local_models(timeout: float = _TAG_TIMEOUT) -> tuple[bool, list[dict[str, str]]]:
    """Query `GET /api/tags` on the local Ollama daemon.

    Returns `(reachable, models)`. Never raises on connection errors.
    """
    url = f"{ollama_host()}/api/tags"
    req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return False, []
    raw_models = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(raw_models, list):
        return True, []
    models: list[dict[str, str]] = []
    for item in raw_models:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("model") or "").strip()
        if not name:
            continue
        details_raw = item.get("details")
        details: dict[str, Any] = details_raw if isinstance(details_raw, dict) else {}
        param_size = str(details.get("parameter_size") or "").strip()
        quant = str(details.get("quantization_level") or "").strip()
        size_str = _format_size(item.get("size"))
        meta = " · ".join(part for part in (param_size, quant, size_str) if part)
        models.append(
            {
                "id": name,
                "label": f"{name} ({meta})" if meta else name,
                "provider": "ollama",
                "cli": "ollama",
                "tier": "Local",
                "best_for": "Private offline local LLM via Ollama",
            }
        )
    return True, models


def _workspace_snippet(cwd: Path, *, max_chars: int = 6000) -> str:
    """Build a compact workspace file overview (including main.tex when present)."""
    tex_files = sorted(
        p.relative_to(cwd).as_posix()
        for p in cwd.rglob("*.tex")
        if ".leafgit" not in p.parts and ".git" not in p.parts
    )[:30]
    parts: list[str] = []
    if tex_files:
        parts.append("LaTeX files in workspace: " + ", ".join(tex_files))
    main_tex = cwd / "main.tex"
    if main_tex.is_file():
        content = main_tex.read_text(encoding="utf-8", errors="replace")
        if len(content) > max_chars:
            content = content[:max_chars] + "\n... [truncated]"
        parts.append(f'<file path="main.tex">\n{content}\n</file>')
    return "\n\n".join(parts)


def _apply_safe_edits(cwd: Path, reply: str) -> tuple[str, list[str]]:
    """Apply `<leafgit_edit path="...">...</leafgit_edit>` blocks safely within `cwd`."""
    root = cwd.resolve()
    edited: list[str] = []
    for match in _EDIT_BLOCK_RE.finditer(reply):
        rel = match.group(1).strip().lstrip("/")
        body = match.group(2)
        target = (root / rel).resolve()
        if not target.is_relative_to(root) or ".git" in target.parts:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            body + ("\n" if body and not body.endswith("\n") else ""), encoding="utf-8"
        )
        edited.append(rel)
    if not edited:
        return reply, []
    cleaned = _EDIT_BLOCK_RE.sub("", reply).strip()
    summary = "Edited: " + ", ".join(f"`{p}`" for p in edited)
    return (f"{cleaned}\n\n{summary}".strip() if cleaned else summary), edited


def run_ollama_turn(
    prompt: str,
    cwd: Path,
    *,
    model: str | None = None,
    mode: str = "agent",
    history: list[dict[str, str]] | None = None,
    timeout: int = 300,
    on_tokens: Callable[[dict[str, int]], object] | None = None,
) -> str:
    """Send one turn to the local Ollama `/api/chat` endpoint and return the assistant reply."""
    from leafgit.agent_runner import AgentError

    chosen = (model or "").strip()
    if not chosen:
        reachable, models = list_local_models()
        if not reachable:
            raise AgentError(
                f"Ollama is not reachable at {ollama_host()}. Start it with `ollama serve`."
            )
        if not models:
            raise AgentError(
                "No local Ollama models found. Pull one first, e.g. `ollama pull qwen2.5-coder:7b`."
            )
        chosen = models[0]["id"]

    system_lines = [
        "You are an expert LaTeX academic writing assistant "
        "running locally via Ollama inside LeafGit."
    ]
    if mode == "agent":
        system_lines.append(
            "When you need to modify or create a file in the workspace, wrap the full updated "
            'file contents in <leafgit_edit path="relative/path.tex">...</leafgit_edit>.'
        )
    if mode in ("agent", "ask"):
        snippet = _workspace_snippet(cwd)
        if snippet:
            system_lines.append(snippet)

    messages: list[dict[str, str]] = [{"role": "system", "content": "\n\n".join(system_lines)}]
    for turn in history or []:
        role = str(turn.get("role") or "")
        content = str(turn.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": prompt})

    body = json.dumps({"model": chosen, "messages": messages, "stream": False}).encode("utf-8")
    req = urllib.request.Request(
        f"{ollama_host()}/api/chat",
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data: dict[str, Any] = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:400]
        raise AgentError(f"Ollama HTTP {exc.code} ({chosen}): {detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise AgentError(f"Ollama request failed ({ollama_host()}): {exc}") from exc

    msg = data.get("message") if isinstance(data, dict) else None
    reply = str(msg.get("content") or "").strip() if isinstance(msg, dict) else ""
    if not reply:
        raise AgentError(f"Ollama ({chosen}) returned an empty reply.")

    if on_tokens is not None:
        in_tok = int(data.get("prompt_eval_count") or 0)
        out_tok = int(data.get("eval_count") or 0)
        if in_tok + out_tok > 0:
            on_tokens(
                {
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "context_tokens": in_tok + out_tok,
                }
            )

    if mode == "agent":
        reply, _ = _apply_safe_edits(cwd, reply)
    return reply
