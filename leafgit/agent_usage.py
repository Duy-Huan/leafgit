"""Usage limits of each AI agent (Claude, Codex, agy) from their own CLI interfaces.

No tokens are read and no private web endpoints are called:
- Codex: `codex app-server` JSON-RPC (`account/rateLimits/read` and `account/rateLimits/updated`).
- Claude: `rate_limit_event` from LeafGit's `claude -p --output-format stream-json` turns and
  `rate_limits` from a session-only `--settings` `statusLine` command (never modifying the
  author's `~/.claude/settings.json`).
- agy: `agy usage --json`.

Anything an agent does not report is represented as `None` (shown as unknown, never as 0%).
"""

from __future__ import annotations

import contextlib
import json
import os
import select
import shutil
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

from leafgit import __version__
from leafgit.fsutil import atomic_write_text

PROVIDERS = ("claude", "codex", "agy")
DEFAULT_TTL = 30.0
_CODEX_TIMEOUT = 10.0
_AGY_TIMEOUT = 15.0

_WINDOW_LABELS = {
    "five_hour": "5-hour",
    "5h": "5-hour",
    "seven_day": "7-day",
    "weekly": "Weekly",
    "seven_day_sonnet": "7-day (Sonnet)",
    "seven_day_opus": "7-day (Opus)",
    "seven_day_oauth_apps": "7-day (OAuth)",
}

# Standalone stdlib-only script passed via `claude --settings` for LeafGit's own PTY sessions.
# It reads the statusLine JSON from stdin, merges `rate_limits` into the LeafGit status file,
# and exits silently without touching `~/.claude/settings.json`.
_CLAUDE_STATUSLINE_SCRIPT = """#!{python}
import contextlib, json, os, re, sys, tempfile, time
from pathlib import Path

OUT = Path({out_path!r})
CONTEXT = Path({context_dir!r})


def _num(val):
    return float(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else None


def _int(val):
    return int(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else None


def _write(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".usage-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp)


def _compacted(transcript):
    # Tokens after a /compact that no reply has followed yet: the status line has none then.
    with contextlib.suppress(OSError, ValueError, AttributeError):
        with open(transcript, "rb") as fh:
            fh.seek(max(0, os.path.getsize(transcript) - 524288))
            lines = fh.read().splitlines()
        for line in reversed(lines):
            if b'"compact_boundary"' in line:
                return _int(json.loads(line).get("compactMetadata", {{}}).get("postTokens"))
            if b'"type":"assistant"' in line:
                return None
    return None


def _context(data):
    # How full this session's context is, for the ring of its chat.
    uid = str(data.get("session_id") or "").replace("-", "")
    window = data.get("context_window")
    if not isinstance(window, dict) or not re.fullmatch("[0-9a-f]{{32}}", uid):
        return
    size = _int(window.get("context_window_size"))
    usage = window.get("current_usage")
    if isinstance(usage, dict):
        keys = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        used, estimated = sum(_int(usage.get(k)) or 0 for k in keys), False
    else:
        used, estimated = _compacted(str(data.get("transcript_path") or "")), True
    if used and size:
        _write(CONTEXT / (uid + ".json"), {{
            "context_tokens": used, "max_tokens": size, "estimated": estimated,
            "provider": "claude", "updated_at": int(time.time()),
        }})


def main():
    raw = sys.stdin.read()
    if not raw.strip():
        return
    try:
        data = json.loads(raw)
    except ValueError:
        return
    if not isinstance(data, dict):
        return
    _context(data)
    limits = data.get("rate_limits")
    if not isinstance(limits, dict) or not limits:
        return
    windows = {{}}
    if OUT.exists():
        try:
            prev = json.loads(OUT.read_text(encoding="utf-8"))
            for item in prev.get("windows") or []:
                if isinstance(item, dict) and item.get("id"):
                    windows[item["id"]] = item
        except (OSError, ValueError):
            pass
    labels = {{
        "five_hour": "5-hour",
        "seven_day": "7-day",
        "seven_day_sonnet": "7-day (Sonnet)",
        "seven_day_opus": "7-day (Opus)",
    }}
    changed = False
    for key, info in limits.items():
        if not isinstance(info, dict):
            continue
        used = _num(info.get("used_percentage"))
        resets = _int(info.get("resets_at"))
        if used is None and resets is None:
            continue
        windows[key] = {{
            "id": str(key),
            "label": labels.get(str(key), str(key).replace("_", " ")),
            "used_percent": round(max(0.0, min(100.0, used)), 1) if used is not None else None,
            "resets_at": resets,
            "disabled": False,
            "status": "",
        }}
        changed = True
    if not changed:
        return
    payload = {{
        "windows": list(windows.values()),
        "source": "claude statusline",
        "updated_at": int(time.time()),
    }}
    _write(OUT, payload)


if __name__ == "__main__":
    main()
"""


def _env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k != "LEAFGIT_AUTH_TOKEN"}


def _as_float(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def _as_int(value: Any) -> int | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    return None


def _clamp_percent(value: float) -> float:
    return round(max(0.0, min(100.0, value)), 1)


def _iso_to_epoch(value: Any) -> int | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return int(datetime.fromisoformat(text).timestamp())
    except ValueError:
        return None


def _window_label(key: str, fallback: str = "") -> str:
    if key in _WINDOW_LABELS:
        return _WINDOW_LABELS[key]
    return fallback or key.replace("_", " ")


def _duration_label(mins: int | None, fallback: str) -> str:
    if mins is None or mins <= 0:
        return fallback
    if mins == 300:
        return "5-hour"
    if mins == 10080:
        return "7-day"
    if mins % 1440 == 0:
        days = mins // 1440
        return f"{days}-day"
    if mins % 60 == 0:
        hours = mins // 60
        return f"{hours}-hour"
    return f"{mins}m"


def _unknown_snapshot(provider: str, note: str, *, status: str = "unknown") -> dict[str, Any]:
    return {
        "provider": provider,
        "status": status,
        "windows": [],
        "source": "",
        "note": note,
        "updated_at": None,
    }


def _kill_process(proc: subprocess.Popen[str]) -> None:
    with contextlib.suppress(OSError):
        os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        proc.communicate(timeout=1)


# ---------------------------------------------------------------------------
# Codex (`codex app-server`: account/rateLimits/read & account/rateLimits/updated)
# ---------------------------------------------------------------------------


def _codex_snapshot_windows(
    snapshot: dict[str, Any], prefix: str = "", id_prefix: str = ""
) -> list[dict[str, Any]]:
    windows: list[dict[str, Any]] = []
    for slot, default_label in (("primary", "Primary"), ("secondary", "Secondary")):
        win = snapshot.get(slot)
        if not isinstance(win, dict):
            continue
        used = _as_float(win.get("usedPercent"))
        resets = _as_int(win.get("resetsAt"))
        mins = _as_int(win.get("windowDurationMins"))
        label = _duration_label(mins, default_label)
        if prefix:
            label = f"{prefix} · {label}"
        windows.append(
            {
                "id": f"{id_prefix}{slot}",
                "label": label,
                "used_percent": _clamp_percent(used) if used is not None else None,
                "resets_at": resets,
                "disabled": False,
                "status": str(snapshot.get("rateLimitReachedType") or ""),
            }
        )
    return windows


def parse_codex_rate_limits(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract normalized limit windows from Codex `account/rateLimits/read` or `updated`."""
    by_id = payload.get("rateLimitsByLimitId")
    if isinstance(by_id, dict) and by_id:
        multi = len(by_id) > 1
        windows: list[dict[str, Any]] = []
        for limit_id, snap in by_id.items():
            if not isinstance(snap, dict):
                continue
            name = str(snap.get("limitName") or snap.get("limitId") or limit_id) if multi else ""
            id_prefix = f"{limit_id}:" if multi else ""
            windows.extend(_codex_snapshot_windows(snap, prefix=name, id_prefix=id_prefix))
        if windows:
            return windows
    snap = payload.get("rateLimits")
    if isinstance(snap, dict):
        return _codex_snapshot_windows(snap)
    return []


def merge_codex_windows(
    existing: list[dict[str, Any]], incoming: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Merge a sparse `account/rateLimits/updated` notification into known Codex windows."""
    merged: dict[str, dict[str, Any]] = {w["id"]: dict(w) for w in existing if w.get("id")}
    for win in incoming:
        wid = win.get("id")
        if not wid:
            continue
        prev = merged.get(wid)
        if prev is None:
            merged[wid] = dict(win)
        else:
            merged[wid] = {
                **prev,
                "label": win.get("label") or prev.get("label", ""),
                "used_percent": (
                    win["used_percent"]
                    if win.get("used_percent") is not None
                    else prev.get("used_percent")
                ),
                "resets_at": (
                    win["resets_at"] if win.get("resets_at") is not None else prev.get("resets_at")
                ),
                "status": win.get("status") or prev.get("status", ""),
            }
    return list(merged.values())


def _read_jsonrpc_until(
    proc: subprocess.Popen[str],
    target_id: int,
    deadline: float,
    notifications: list[dict[str, Any]],
) -> dict[str, Any] | None:
    assert proc.stdout is not None
    fd = proc.stdout.fileno()
    buf = ""
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        ready, _, _ = select.select([fd], [], [], min(remaining, 0.25))
        if not ready:
            continue
        chunk = os.read(fd, 65536)
        if not chunk:
            return None
        buf += chunk.decode("utf-8", errors="replace")
        while "\n" in buf:
            line, buf = buf.split("\n", 1)
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            if msg.get("method") == "account/rateLimits/updated":
                params = msg.get("params")
                if isinstance(params, dict):
                    notifications.append(params)
            if msg.get("id") == target_id:
                return msg


def read_codex_usage(timeout: float = _CODEX_TIMEOUT) -> dict[str, Any]:
    """Query Codex rate limits via `codex app-server` JSON-RPC."""
    if shutil.which("codex") is None:
        return _unknown_snapshot("codex", "codex is not installed.", status="unavailable")
    try:
        proc = subprocess.Popen(
            ["codex", "app-server"],
            env=_env(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            start_new_session=True,
        )
    except OSError as exc:
        return _unknown_snapshot("codex", f"Could not start codex app-server: {exc}")

    deadline = time.monotonic() + timeout
    notifications: list[dict[str, Any]] = []
    try:
        assert proc.stdin is not None
        init_req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"clientInfo": {"name": "leafgit", "version": __version__}},
        }
        proc.stdin.write(json.dumps(init_req) + "\n")
        proc.stdin.flush()
        init_resp = _read_jsonrpc_until(proc, 1, deadline, notifications)
        if init_resp is None or "error" in init_resp:
            err = (init_resp or {}).get("error") or {}
            msg = str(err.get("message") or "codex app-server did not initialize.")
            return _unknown_snapshot("codex", msg)

        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "initialized"}) + "\n")
        read_req = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "account/rateLimits/read",
            "params": {"excludeResetCreditDetails": True},
        }
        proc.stdin.write(json.dumps(read_req) + "\n")
        proc.stdin.flush()
        resp = _read_jsonrpc_until(proc, 2, deadline, notifications)
        if resp is None:
            return _unknown_snapshot("codex", "codex app-server timed out reading rate limits.")
        if "error" in resp:
            err = resp.get("error") or {}
            msg = str(err.get("message") or "Codex could not read rate limits.")
            return _unknown_snapshot("codex", msg)

        result = resp.get("result")
        windows = parse_codex_rate_limits(result) if isinstance(result, dict) else []
        for note in notifications:
            windows = merge_codex_windows(windows, parse_codex_rate_limits(note))
        if not windows:
            return _unknown_snapshot("codex", "Codex reported no rate-limit windows.")
        has_missing = any(w["used_percent"] is None for w in windows)
        return {
            "provider": "codex",
            "status": "partial" if has_missing else "ok",
            "windows": windows,
            "source": "codex app-server",
            "note": "",
            "updated_at": int(time.time()),
        }
    except OSError as exc:
        return _unknown_snapshot("codex", f"codex app-server communication failed: {exc}")
    finally:
        _kill_process(proc)


# ---------------------------------------------------------------------------
# agy (`agy usage --json`)
# ---------------------------------------------------------------------------


def parse_agy_usage(stdout: str) -> list[dict[str, Any]]:
    """Parse `agy usage --json` (or fallback tab-separated `response`) into limit windows."""
    try:
        payload = json.loads(stdout)
    except ValueError:
        return _parse_agy_text(stdout)
    if not isinstance(payload, dict):
        return []
    command = payload.get("command")
    data = command.get("data") if isinstance(command, dict) else None
    groups = data.get("groups") if isinstance(data, dict) else None
    if isinstance(groups, list):
        windows: list[dict[str, Any]] = []
        multi = len(groups) > 1
        for group in groups:
            if not isinstance(group, dict):
                continue
            gname = str(group.get("name") or "").strip()
            for bucket in group.get("buckets") or []:
                if not isinstance(bucket, dict):
                    continue
                bid = str(bucket.get("id") or bucket.get("window") or "").strip()
                wkey = str(bucket.get("window") or "").strip()
                wlabel = _window_label(wkey, str(bucket.get("name") or wkey))
                label = f"{gname} · {wlabel}" if (multi and gname) else wlabel
                disabled = bool(bucket.get("disabled"))
                rem = _as_float(bucket.get("remaining_fraction"))
                used: float | None = None
                if not disabled and rem is not None:
                    used = _clamp_percent((1.0 - rem) * 100.0)
                windows.append(
                    {
                        "id": bid or f"{gname}:{wkey}",
                        "label": label,
                        "used_percent": used,
                        "resets_at": _iso_to_epoch(bucket.get("reset_time")),
                        "disabled": disabled,
                        "status": "disabled" if disabled else "",
                    }
                )
        if windows:
            return windows
    resp = payload.get("response")
    if isinstance(resp, str) and resp.strip():
        return _parse_agy_text(resp)
    return []


def _parse_agy_text(text: str) -> list[dict[str, Any]]:
    windows: list[dict[str, Any]] = []
    for index, raw_line in enumerate(text.splitlines()):
        parts = [p.strip() for p in raw_line.split("\t")]
        if len(parts) < 3:
            continue
        group, name, val = parts[0], parts[1], parts[2]
        reset = parts[3] if len(parts) > 3 else ""
        disabled = val.lower() == "disabled"
        used: float | None = None
        if not disabled and val.endswith("%"):
            with contextlib.suppress(ValueError):
                used = _clamp_percent(100.0 - float(val[:-1]))
        windows.append(
            {
                "id": f"agy-{index}",
                "label": f"{group} · {name}" if group else name,
                "used_percent": used,
                "resets_at": _iso_to_epoch(reset),
                "disabled": disabled,
                "status": "disabled" if disabled else "",
            }
        )
    return windows


def read_agy_usage(timeout: float = _AGY_TIMEOUT) -> dict[str, Any]:
    """Query agy quota usage via `agy usage --json`."""
    if shutil.which("agy") is None:
        return _unknown_snapshot("agy", "agy is not installed.", status="unavailable")
    try:
        proc = subprocess.Popen(
            ["agy", "usage", "--json"],
            env=_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            start_new_session=True,
        )
    except OSError as exc:
        return _unknown_snapshot("agy", f"Could not start agy: {exc}")
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_process(proc)
        return _unknown_snapshot("agy", "agy usage timed out.")
    if proc.returncode != 0:
        detail = (err or out).strip()[-300:] or f"exit {proc.returncode}"
        return _unknown_snapshot("agy", f"agy usage failed: {detail}")
    windows = parse_agy_usage(out.strip())
    if not windows:
        return _unknown_snapshot("agy", "agy reported no usage windows.")
    has_missing = any(not w["disabled"] and w["used_percent"] is None for w in windows)
    return {
        "provider": "agy",
        "status": "partial" if has_missing else "ok",
        "windows": windows,
        "source": "agy usage",
        "note": "",
        "updated_at": int(time.time()),
    }


# ---------------------------------------------------------------------------
# Claude (`rate_limit_event` from chat stream + session-only `statusLine`)
# ---------------------------------------------------------------------------


def _utilization_to_percent(value: Any) -> float | None:
    num = _as_float(value)
    if num is None:
        return None
    if 0.0 <= num <= 1.0:
        return _clamp_percent(num * 100.0)
    return _clamp_percent(num)


def parse_claude_rate_limit_event(event: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract normalized windows from a Claude `rate_limit_event` stream-json object."""
    if event.get("type") != "rate_limit_event":
        return []
    info = event.get("rate_limit_info")
    if not isinstance(info, dict):
        return []
    windows: list[dict[str, Any]] = []
    seen: set[str] = set()
    unified = info.get("unifiedWindows")
    if isinstance(unified, dict):
        for key, item in unified.items():
            if not isinstance(item, dict):
                continue
            used = _utilization_to_percent(item.get("utilization"))
            resets = _as_int(item.get("resetsAt"))
            if used is None and resets is None:
                continue
            wid = str(key)
            seen.add(wid)
            windows.append(
                {
                    "id": wid,
                    "label": _window_label(wid),
                    "used_percent": used,
                    "resets_at": resets,
                    "disabled": False,
                    "status": str(info.get("status") or ""),
                }
            )
    rl_type = str(info.get("rateLimitType") or "").strip()
    if rl_type and rl_type not in seen:
        used = _utilization_to_percent(info.get("utilization"))
        resets = _as_int(info.get("resetsAt"))
        if used is not None or resets is not None:
            windows.append(
                {
                    "id": rl_type,
                    "label": _window_label(rl_type),
                    "used_percent": used,
                    "resets_at": resets,
                    "disabled": False,
                    "status": str(info.get("status") or ""),
                }
            )
    return windows


def parse_claude_statusline_payload(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract normalized windows from Claude's `statusLine` stdin JSON (`rate_limits`)."""
    limits = payload.get("rate_limits")
    if not isinstance(limits, dict):
        return []
    windows: list[dict[str, Any]] = []
    for key, item in limits.items():
        if not isinstance(item, dict):
            continue
        used = _as_float(item.get("used_percentage"))
        resets = _as_int(item.get("resets_at"))
        if used is None and resets is None:
            continue
        wid = str(key)
        windows.append(
            {
                "id": wid,
                "label": _window_label(wid),
                "used_percent": _clamp_percent(used) if used is not None else None,
                "resets_at": resets,
                "disabled": False,
                "status": "",
            }
        )
    return windows


def claude_usage_path(config_dir: Path) -> Path:
    return config_dir / "status" / "agent_usage_claude.json"


def claude_statusline_settings(config_dir: Path, deny: list[str] | None = None) -> str:
    """Write LeafGit's session-only statusLine helper and return a `--settings` JSON string.

    `deny`: `permissions.deny` rules (`Edit(<abs path>)` of the files the author locked).
    Never reads or modifies the author's `~/.claude/settings.json`.
    """
    status_dir = config_dir / "status"
    status_dir.mkdir(parents=True, exist_ok=True)
    script_path = status_dir / "claude_statusline.py"
    out_path = claude_usage_path(config_dir)
    content = _CLAUDE_STATUSLINE_SCRIPT.format(
        python=sys.executable,
        out_path=str(out_path),
        context_dir=str(status_dir / "context"),
    )
    atomic_write_text(script_path, content)
    script_path.chmod(0o700)
    settings: dict[str, Any] = {"statusLine": {"type": "command", "command": str(script_path)}}
    if deny:
        settings["permissions"] = {"deny": deny}
    return json.dumps(settings)


def record_claude_usage(
    config_dir: Path, windows: list[dict[str, Any]], *, source: str = "claude stream"
) -> dict[str, Any]:
    """Merge observed Claude rate-limit windows into LeafGit's local status file."""
    path = claude_usage_path(config_dir)
    existing: dict[str, dict[str, Any]] = {}
    if path.exists():
        with contextlib.suppress(OSError, ValueError):
            prev = json.loads(path.read_text(encoding="utf-8"))
            for item in prev.get("windows") or []:
                if isinstance(item, dict) and item.get("id"):
                    existing[str(item["id"])] = item
    for win in windows:
        wid = str(win.get("id") or "")
        if not wid:
            continue
        prev_win = existing.get(wid, {})
        existing[wid] = {
            "id": wid,
            "label": win.get("label") or prev_win.get("label") or _window_label(wid),
            "used_percent": (
                win["used_percent"]
                if win.get("used_percent") is not None
                else prev_win.get("used_percent")
            ),
            "resets_at": (
                win["resets_at"] if win.get("resets_at") is not None else prev_win.get("resets_at")
            ),
            "disabled": bool(win.get("disabled", False)),
            "status": str(win.get("status") or prev_win.get("status") or ""),
        }
    merged = list(existing.values())
    now = int(time.time())
    payload = {"windows": merged, "source": source, "updated_at": now}
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(payload, indent=2))
    return read_claude_usage(config_dir)


def read_claude_usage(config_dir: Path) -> dict[str, Any]:
    """Return the last Claude rate-limit snapshot observed in LeafGit's own sessions."""
    if shutil.which("claude") is None:
        return _unknown_snapshot("claude", "claude is not installed.", status="unavailable")
    path = claude_usage_path(config_dir)
    if path.exists():
        with contextlib.suppress(OSError, ValueError):
            data = json.loads(path.read_text(encoding="utf-8"))
            windows = data.get("windows") if isinstance(data, dict) else None
            if isinstance(windows, list) and windows:
                incomplete = any(w.get("used_percent") is None for w in windows) or len(windows) < 2
                return {
                    "provider": "claude",
                    "status": "partial" if incomplete else "ok",
                    "windows": windows,
                    "source": str(data.get("source") or "claude stream"),
                    "note": (
                        "Observed from LeafGit's own Claude sessions; some windows may be absent."
                        if incomplete
                        else ""
                    ),
                    "updated_at": _as_int(data.get("updated_at")),
                }
    return _unknown_snapshot(
        "claude",
        "Unknown until a Claude turn runs in LeafGit (numbers may be incomplete).",
    )


# ---------------------------------------------------------------------------
# Unified tracker with short TTL cache
# ---------------------------------------------------------------------------


class AgentUsageTracker:
    """Caches and refreshes usage limits across Claude, Codex, and agy."""

    def __init__(self, config_dir: Path, *, ttl: float = DEFAULT_TTL) -> None:
        self.config_dir = config_dir
        self.ttl = ttl
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}

    def record_claude(
        self, windows: list[dict[str, Any]], *, source: str = "claude stream"
    ) -> dict[str, Any]:
        snap = record_claude_usage(self.config_dir, windows, source=source)
        with self._lock:
            self._cache["claude"] = (time.monotonic(), snap)
        return snap

    def _fetch_one(self, provider: str) -> dict[str, Any]:
        if provider == "claude":
            return read_claude_usage(self.config_dir)
        if provider == "codex":
            return read_codex_usage()
        return read_agy_usage()

    def get(self, provider: str, *, refresh: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if not refresh and provider != "claude":
            with self._lock:
                cached = self._cache.get(provider)
                if cached is not None and (now - cached[0]) < self.ttl:
                    return cached[1]
        snap = self._fetch_one(provider)
        with self._lock:
            self._cache[provider] = (time.monotonic(), snap)
        return snap

    def peek_for_scanner(self, provider: str) -> dict[str, Any] | None:
        """Fast usage snapshot for proactive ModelScanner quota tagging."""
        if provider == "claude":
            return read_claude_usage(self.config_dir)
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(provider)
            if cached is not None and (now - cached[0]) < self.ttl:
                return cached[1]
        if provider != "agy":
            return None
        snap = read_agy_usage(timeout=4.0)
        with self._lock:
            self._cache[provider] = (time.monotonic(), snap)
        return snap

    def snapshot(
        self, *, providers: tuple[str, ...] = PROVIDERS, refresh: bool = False
    ) -> dict[str, Any]:
        wanted = [p for p in providers if p in PROVIDERS]
        results: dict[str, dict[str, Any]] = {}
        to_fetch: list[str] = []
        now = time.monotonic()
        with self._lock:
            for provider in wanted:
                cached = self._cache.get(provider)
                if not refresh and provider != "claude" and cached and (now - cached[0]) < self.ttl:
                    results[provider] = cached[1]
                else:
                    to_fetch.append(provider)
        if to_fetch:
            with ThreadPoolExecutor(max_workers=len(to_fetch)) as pool:
                futs = {p: pool.submit(self._fetch_one, p) for p in to_fetch}
                for provider, fut in futs.items():
                    snap = fut.result()
                    results[provider] = snap
                    with self._lock:
                        self._cache[provider] = (time.monotonic(), snap)
        ordered = {p: results[p] for p in wanted if p in results}
        return {"agents": ordered, "checked_at": int(time.time())}
