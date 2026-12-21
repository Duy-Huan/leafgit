"""Local Ollama HTTP API client for LeafGit (stdlib-only, zero external dependencies).

Supports multi-host discovery (`configured_url`, `OLLAMA_HOST`, loopback, container host aliases,
and container gateway), `ollama list` CLI fallback with concrete failure diagnostics, live NDJSON
streaming with `think: true` reasoning events, idle-timeout, and Stop cancellation.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from leafgit import platforms
from leafgit.agent_stream import DEFAULT_IDLE_TIMEOUT, DEFAULT_MAX_WALL, AgentEvent

DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"
_REQUEST_ERRORS = (
    urllib.error.URLError,
    TimeoutError,
    OSError,
    ValueError,
    http.client.HTTPException,
)
_TAG_TIMEOUT = 4.0
_SECONDARY_TIMEOUT = 1.5
_DEFAULT_CANDIDATES: tuple[str, ...] = (
    "http://127.0.0.1:11434",
    "http://localhost:11434",
    "http://[::1]:11434",
    "http://host.containers.internal:11434",
    "http://host.docker.internal:11434",
)
_EDIT_BLOCK_RE = re.compile(
    r'<leafgit_edit\s+path="([^"]+)">\s*\n?(.*?)\n?</leafgit_edit>',
    re.DOTALL,
)
_CLI_ROW_RE = re.compile(r"^(\S+)\s+([0-9a-f]{6,})\s+(\S+\s+\S+)\s+(.+)$")


def normalize_ollama_url(raw: str) -> str:
    """Normalize an Ollama host string into a clean ``http(s)://host:port`` URL."""
    val = raw.strip().rstrip("/")
    if not val:
        return ""
    if not val.startswith(("http://", "https://")):
        val = f"http://{val}"
    return val


def ollama_host(configured_url: str = "") -> str:
    """Return normalized primary Ollama base URL from config, ``OLLAMA_HOST``, or loopback."""
    chosen = configured_url.strip() or (os.environ.get("OLLAMA_HOST") or "").strip()
    return normalize_ollama_url(chosen) or DEFAULT_OLLAMA_HOST


def _container_gateway_host(route_file: Path | None = None) -> str | None:
    """Parse Linux ``/proc/net/route`` for the default gateway IPv4 address, if available."""
    path = route_file or Path("/proc/net/route")
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[1:]
    except OSError:
        return None
    for line in lines:
        cols = line.split()
        if len(cols) >= 3 and cols[1] == "00000000":
            try:
                gw_bytes = bytes.fromhex(cols[2])
                if len(gw_bytes) == 4:
                    ip = socket.inet_ntoa(gw_bytes[::-1])
                    if ip not in ("0.0.0.0", "127.0.0.1"):
                        return f"http://{ip}:11434"
            except (ValueError, OSError):
                continue
    return None


def candidate_hosts(configured_url: str = "") -> list[str]:
    """Return deduplicated Ollama host URLs in priority order."""
    raw_list: list[str] = []
    if configured_url.strip():
        raw_list.append(configured_url)
    if env_host := (os.environ.get("OLLAMA_HOST") or "").strip():
        raw_list.append(env_host)
    raw_list.extend(_DEFAULT_CANDIDATES)
    if gw := _container_gateway_host():
        raw_list.append(gw)

    seen: set[str] = set()
    ordered: list[str] = []
    for item in raw_list:
        norm = normalize_ollama_url(item)
        if norm and norm not in seen:
            seen.add(norm)
            ordered.append(norm)
    return ordered


def find_ollama_cli(*, include_user_local: bool = True) -> str | None:
    """Locate the ``ollama`` CLI on PATH or standard user-local install locations."""
    found = shutil.which("ollama")
    if found:
        return found
    if include_user_local:
        local_bin = Path.home() / ".local" / "ollama" / "bin" / "ollama"
        if local_bin.is_file() and os.access(local_bin, os.X_OK):
            return str(local_bin)
    return None


def _format_size(num_bytes: int | float | None) -> str:
    if not num_bytes or num_bytes <= 0:
        return ""
    gb = float(num_bytes) / (1024**3)
    return f"{gb:.1f} GB" if gb >= 1.0 else f"{float(num_bytes) / (1024**2):.0f} MB"


def _parse_tags_payload(payload: Any) -> list[dict[str, str]]:
    raw_models = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(raw_models, list):
        return []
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
    return models


def _format_url_error(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code}"
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        if isinstance(reason, OSError) and reason.errno is not None:
            return f"errno {reason.errno}: {reason.strerror or reason}"
        return str(reason or exc)
    if isinstance(exc, TimeoutError):
        return "timed out"
    if isinstance(exc, OSError) and exc.errno is not None:
        return f"errno {exc.errno}: {exc.strerror or exc}"
    return str(exc)


def _query_tags_url(url: str, *, timeout: float) -> tuple[bool, list[dict[str, str]], str]:
    req = urllib.request.Request(
        f"{url}/api/tags", headers={"Accept": "application/json"}, method="GET"
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except _REQUEST_ERRORS as exc:
        return False, [], _format_url_error(exc)
    return True, _parse_tags_payload(payload), ""


def _cli_list_models(
    cli_path: str, *, host: str = "", timeout: float = 4.0
) -> tuple[bool, list[dict[str, str]], str]:
    """Fallback to ``ollama list`` CLI when direct HTTP probes fail."""
    env = dict(os.environ)
    if host:
        env["OLLAMA_HOST"] = host
    try:
        proc = subprocess.run(
            [cli_path, "list"],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, [], str(exc)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip().splitlines()
        return False, [], (detail[-1] if detail else f"exit {proc.returncode}")
    models: list[dict[str, str]] = []
    for raw in proc.stdout.splitlines()[1:]:
        line = raw.strip()
        if not line:
            continue
        match = _CLI_ROW_RE.match(line)
        name = match.group(1) if match else line.split()[0]
        size_str = match.group(3) if match else ""
        models.append(
            {
                "id": name,
                "label": f"{name} ({size_str})" if size_str else name,
                "provider": "ollama",
                "cli": "ollama",
                "tier": "Local",
                "best_for": "Private offline local LLM via Ollama",
            }
        )
    return True, models, ""


def probe_hosts(
    *,
    configured_url: str = "",
    timeout: float = _TAG_TIMEOUT,
    retries: int = 1,
    cli_path: str | None = None,
    use_cli_fallback: bool = True,
    include_user_local_cli: bool = True,
) -> dict[str, Any]:
    """Probe candidate Ollama hosts with retry and optional ``ollama list`` fallback.

    Returns a rich diagnostic dictionary including ``reachable``, ``status``, ``active_host``,
    ``models``, ``reason``, ``attempts``, ``cli_path``, and ``cli_fallback_used``.
    """
    hosts = candidate_hosts(configured_url)
    resolved_cli = (
        cli_path
        if cli_path is not None
        else find_ollama_cli(include_user_local=include_user_local_cli)
    )
    attempts: list[dict[str, str]] = []

    for idx, host in enumerate(hosts):
        host_timeout = timeout if idx == 0 else min(timeout, _SECONDARY_TIMEOUT)
        tries = (1 + max(0, retries)) if idx == 0 else 1
        last_err = ""
        for _ in range(tries):
            ok, models, err = _query_tags_url(host, timeout=host_timeout)
            if ok:
                status = "available" if models else "no_models"
                return {
                    "reachable": True,
                    "status": status,
                    "active_host": host,
                    "models": models,
                    "reason": "" if models else "no_models",
                    "attempts": attempts,
                    "cli_path": resolved_cli or "",
                    "cli_fallback_used": False,
                }
            last_err = err
        attempts.append({"host": host, "error": last_err})

    if use_cli_fallback and resolved_cli:
        cli_ok, cli_models, cli_err = _cli_list_models(resolved_cli, host=hosts[0])
        if cli_ok:
            status = "available" if cli_models else "no_models"
            return {
                "reachable": True,
                "status": status,
                "active_host": hosts[0],
                "models": cli_models,
                "reason": "" if cli_models else "no_models",
                "attempts": attempts,
                "cli_path": resolved_cli,
                "cli_fallback_used": True,
            }
        attempts.append({"host": f"cli:{resolved_cli}", "error": cli_err})

    primary = attempts[0] if attempts else {"host": hosts[0], "error": "unreachable"}
    if not resolved_cli:
        return {
            "reachable": False,
            "status": "missing_cli",
            "active_host": "",
            "models": [],
            "reason": "cli_missing",
            "attempts": attempts,
            "cli_path": "",
            "cli_fallback_used": False,
        }
    return {
        "reachable": False,
        "status": "offline",
        "active_host": "",
        "models": [],
        "reason": f"unreachable: {primary['host']} ({primary['error']})",
        "attempts": attempts,
        "cli_path": resolved_cli,
        "cli_fallback_used": False,
    }


def list_local_models(
    timeout: float = _TAG_TIMEOUT,
    *,
    configured_url: str = "",
    retries: int = 0,
) -> tuple[bool, list[dict[str, str]]]:
    """Query candidate Ollama hosts for local models. Never raises on connection errors."""
    diag = probe_hosts(
        configured_url=configured_url,
        timeout=timeout,
        retries=retries,
        use_cli_fallback=True,
    )
    return bool(diag["reachable"]), list(diag["models"])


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
    """Apply ``<leafgit_edit path="...">...</leafgit_edit>`` blocks safely within ``cwd``."""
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


def _iter_json_lines(resp: Any) -> Any:
    """Yield decoded JSON lines from either a streaming HTTPResponse or a `.read()` test stub."""
    if hasattr(resp, "readline"):
        while True:
            raw = resp.readline()
            if not raw:
                break
            yield raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
        return
    raw_all = resp.read()
    text = raw_all.decode("utf-8", errors="replace") if isinstance(raw_all, bytes) else str(raw_all)
    for line in text.splitlines():
        if line.strip():
            yield line


def _post_chat(
    base_url: str,
    payload: dict[str, Any],
    *,
    timeout: float,
) -> Any:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}/api/chat",
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/x-ndjson"},
        method="POST",
    )
    return urllib.request.urlopen(req, timeout=timeout)


def _open_chat_stream(
    base_url: str,
    chosen: str,
    payload: dict[str, Any],
    *,
    timeout: float,
) -> Any:
    """POST ``/api/chat``; on HTTP 400 rejecting ``think``, retry once without ``think``."""
    from leafgit.agent_runner import AgentError

    try:
        return _post_chat(base_url, payload, timeout=timeout)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:400]
        if exc.code == 400 and "think" in detail.lower() and "think" in payload:
            fallback_payload = {k: v for k, v in payload.items() if k != "think"}
            try:
                return _post_chat(base_url, fallback_payload, timeout=timeout)
            except urllib.error.HTTPError as retry_exc:
                retry_detail = retry_exc.read().decode("utf-8", errors="replace")[:400]
                raise AgentError(
                    f"Ollama HTTP {retry_exc.code} ({chosen}): {retry_detail}"
                ) from retry_exc
            except _REQUEST_ERRORS as retry_exc:
                raise AgentError(f"Ollama request failed ({base_url}): {retry_exc}") from retry_exc
        raise AgentError(f"Ollama HTTP {exc.code} ({chosen}): {detail}") from exc
    except _REQUEST_ERRORS as exc:
        raise AgentError(f"Ollama request failed ({base_url}): {exc}") from exc


def _consume_chat_stream(
    resp_cm: Any,
    *,
    base_url: str,
    chosen: str,
    started_at: float,
    max_wall: float,
    on_event: Callable[[AgentEvent], object] | None,
    cancel_event: threading.Event | None,
    clock: Callable[[], float],
) -> tuple[str, str, int, int, bool, bool]:
    """Read an Ollama NDJSON stream and return reply, thinking, tokens, and stop flags."""
    from leafgit.agent_runner import AgentError

    content_parts: list[str] = []
    thinking_parts: list[str] = []
    in_tok = 0
    out_tok = 0
    stopped = False
    timed_out = False

    try:
        with resp_cm as resp:
            for raw_line in _iter_json_lines(resp):
                if cancel_event is not None and cancel_event.is_set():
                    stopped = True
                    break
                if (clock() - started_at) >= max_wall:
                    timed_out = True
                    break
                try:
                    data = json.loads(raw_line)
                except ValueError:
                    continue
                if not isinstance(data, dict):
                    continue
                if stream_err := str(data.get("error") or "").strip():
                    raise AgentError(f"Ollama ({chosen}) error: {stream_err}")
                msg = data.get("message")
                if isinstance(msg, dict):
                    thought = str(msg.get("thinking") or "")
                    if thought:
                        thinking_parts.append(thought)
                        if on_event is not None:
                            on_event(AgentEvent(kind="thinking", text=thought))
                    chunk = str(msg.get("content") or data.get("response") or "")
                else:
                    chunk = str(data.get("response") or "")
                if chunk:
                    content_parts.append(chunk)
                    if on_event is not None:
                        on_event(AgentEvent(kind="text", text=chunk))
                if data.get("prompt_eval_count"):
                    in_tok = int(data["prompt_eval_count"])
                if data.get("eval_count"):
                    out_tok = int(data["eval_count"])
                if data.get("done"):
                    break
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
        if not content_parts:
            raise AgentError(f"Ollama request failed ({base_url}): {exc}") from exc
        timed_out = True

    return (
        "".join(content_parts).strip(),
        "".join(thinking_parts).strip(),
        in_tok,
        out_tok,
        stopped,
        timed_out,
    )


def run_ollama_turn(
    prompt: str,
    cwd: Path,
    *,
    model: str | None = None,
    mode: str = "agent",
    history: list[dict[str, str]] | None = None,
    timeout: int = DEFAULT_IDLE_TIMEOUT,
    max_wall: float = DEFAULT_MAX_WALL,
    system_prompt: str = "",
    configured_url: str = "",
    num_ctx: int = 0,
    on_tokens: Callable[[dict[str, int]], object] | None = None,
    on_event: Callable[[AgentEvent], object] | None = None,
    cancel_event: threading.Event | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """Send one streaming turn to Ollama ``/api/chat`` (with ``think: true`` and Stop support)."""
    from leafgit.agent_runner import AgentError

    chosen = (model or "").strip()
    base_url = ollama_host(configured_url)
    if not chosen:
        reachable, models = (
            list_local_models(configured_url=configured_url)
            if configured_url
            else list_local_models()
        )
        if not reachable:
            raise AgentError(
                f"Ollama is not reachable at {base_url}. Start it with `ollama serve`."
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
    if system_prompt.strip():
        system_lines.append(system_prompt.strip())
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

    req_payload: dict[str, Any] = {
        "model": chosen,
        "messages": messages,
        "stream": True,
        "think": True,
    }
    options: dict[str, Any] = {"options": {"num_ctx": num_ctx}} if num_ctx > 0 else {}
    req_payload.update(options)
    try:
        resp_cm = _open_chat_stream(base_url, chosen, req_payload, timeout=timeout)
    except AgentError as exc:
        # The model list may come from another candidate host than the default one.
        cause = exc.__cause__
        if not isinstance(cause, urllib.error.URLError) or isinstance(
            cause, urllib.error.HTTPError
        ):
            raise
        other = str(probe_hosts(configured_url=configured_url, retries=0)["active_host"])
        if not other or other == base_url:
            raise
        base_url = other
        resp_cm = _open_chat_stream(base_url, chosen, req_payload, timeout=timeout)
    started_at = clock()
    reply, thinking, in_tok, out_tok, stopped, timed_out = _consume_chat_stream(
        resp_cm,
        base_url=base_url,
        chosen=chosen,
        started_at=started_at,
        max_wall=max_wall,
        on_event=on_event,
        cancel_event=cancel_event,
        clock=clock,
    )

    # Reasoning or cold-loaded models may return empty `content` on `think: true`
    # (e.g., exhausting budget inside `thinking` or returning `done_reason: "load"`).
    # Retry once with `think: false`, and fall back to captured `thinking` if still empty.
    if not reply and not stopped and not timed_out:
        retry_payload: dict[str, Any] = {
            "model": chosen,
            "messages": messages,
            "stream": True,
            "think": False,
            **options,
        }
        try:
            retry_cm = _open_chat_stream(base_url, chosen, retry_payload, timeout=timeout)
            r_reply, r_thinking, r_in, r_out, stopped, timed_out = _consume_chat_stream(
                retry_cm,
                base_url=base_url,
                chosen=chosen,
                started_at=started_at,
                max_wall=max_wall,
                on_event=on_event,
                cancel_event=cancel_event,
                clock=clock,
            )
            reply = r_reply
            thinking = thinking or r_thinking
            in_tok += r_in
            out_tok += r_out
        except AgentError:
            if not thinking:
                raise

    from_thinking = False
    is_chat = mode not in ("text", "suggest")
    if is_chat and not reply and not stopped and not timed_out and thinking:
        from_thinking = True
        reply = thinking
        if on_event is not None:
            on_event(AgentEvent(kind="text", text=reply))

    if in_tok + out_tok > 0:
        tok_dict = {
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "context_tokens": in_tok + out_tok,
        }
        if on_tokens is not None:
            on_tokens(tok_dict)
        if on_event is not None:
            on_event(AgentEvent(kind="usage", text="", meta=tok_dict))

    if stopped:
        return f"{reply}\n\n_(stopped)_".strip() if reply else "_(stopped)_"
    if timed_out:
        return (
            f"{reply}\n\n_(stopped: exceeded max runtime)_".strip()
            if reply
            else "_(stopped: exceeded max runtime)_"
        )
    if not reply:
        raise AgentError(f"Ollama ({chosen}) returned an empty reply.")
    if mode == "agent" and not from_thinking:  # a draft inside reasoning is not an edit
        reply, _ = _apply_safe_edits(cwd, reply)
    return reply


_LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1", "host.containers.internal", "host.docker.internal")
_GIB = 1024**3
_OVERHEAD = _GIB // 2  # compute buffers next to the weights and the context


def _get_json(url: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=_TAG_TIMEOUT) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except _REQUEST_ERRORS:
        return {}
    return payload if isinstance(payload, dict) else {}


def _model_facts(base_url: str, model: str) -> dict[str, int]:
    """Weights size, trained context length and context bytes per token, as far as known."""
    facts: dict[str, int] = {}
    listed = _get_json(f"{base_url}/api/tags").get("models")
    for item in listed if isinstance(listed, list) else []:
        if isinstance(item, dict) and model in (item.get("name"), item.get("model")):
            facts["size"] = int(item.get("size") or 0)
    info = _get_json(f"{base_url}/api/show", {"model": model}).get("model_info")
    if not isinstance(info, dict):
        return facts
    arch = str(info.get("general.architecture") or "")

    def number(key: str) -> int:
        value = info.get(f"{arch}.{key}")
        return value if isinstance(value, int) else 0

    if number("context_length"):
        facts["max_ctx"] = number("context_length")
    heads = number("attention.head_count")
    head_kv = number("attention.head_count_kv") or heads
    per_head = number("embedding_length") // heads if heads else 0
    key = number("attention.key_length") or per_head
    value = number("attention.value_length") or per_head
    per_token = number("block_count") * head_kv * (key + value) * 2  # 16-bit cache
    if per_token:
        facts["bytes_per_token"] = per_token
    return facts


def _gb(num: int) -> str:
    return f"{num / _GIB:.1f} GB"


def context_report(
    *, configured_url: str = "", model: str = "", num_ctx: int = 0
) -> dict[str, Any]:
    """What ``num_ctx`` would cost in memory on this machine, and what to watch out for."""
    base_url = ollama_host(configured_url)
    local = urllib.parse.urlsplit(base_url).hostname in _LOCAL_HOSTS
    ram_total, ram_free = platforms.memory_bytes() if local else (None, None)
    vram_total, vram_free = platforms.gpu_memory_bytes() if local else (None, None)
    facts = _model_facts(base_url, model) if model else {}
    need = None
    if num_ctx and facts.get("size") and facts.get("bytes_per_token"):
        need = facts["size"] + num_ctx * facts["bytes_per_token"] + _OVERHEAD

    warnings: list[str] = []
    if not local:
        warnings.append(
            f"Ollama runs on another machine ({base_url}); its RAM and VRAM cannot be checked."
        )
    elif vram_total is None:
        warnings.append("No NVIDIA or AMD video memory was detected; the model may run on CPU.")
    if num_ctx > facts.get("max_ctx", num_ctx):
        warnings.append(f"{model} was trained for at most {facts['max_ctx']} tokens.")
    if need is not None:
        if vram_total is not None and need > vram_total:
            warnings.append(
                f"About {_gb(need)} is needed but the GPU has {_gb(vram_total)}: "
                "part of the model will run on CPU and answers will be much slower."
            )
        if ram_total is not None and need > ram_total + (vram_total or 0):
            warnings.append(
                f"About {_gb(need)} is needed, more than this machine has: "
                "Ollama may fail to load the model or freeze the system."
            )
        elif vram_total is None and ram_free is not None and need > ram_free:
            warnings.append(
                f"About {_gb(need)} is needed but only {_gb(ram_free)} of RAM is free now."
            )
    elif num_ctx:
        warnings.append(
            "The memory need of this model is unknown; a larger context uses more RAM and VRAM."
        )
    return {
        "model": model,
        "num_ctx": num_ctx,
        "max_ctx": facts.get("max_ctx"),
        "estimated_bytes": need,
        "ram_total": ram_total,
        "ram_available": ram_free,
        "vram_total": vram_total,
        "vram_free": vram_free,
        "warnings": warnings,
    }


def diagnose_ollama(*, configured_url: str = "", timeout: float = _TAG_TIMEOUT) -> dict[str, Any]:
    """Run a multi-host + CLI diagnostic probe for Settings and ``/api/agent/ollama/diagnose``."""
    return probe_hosts(
        configured_url=configured_url,
        timeout=timeout,
        retries=1,
        use_cli_fallback=True,
        include_user_local_cli=True,
    )
