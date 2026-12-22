"""Real-time CLI & model scanner for Claude, Codex, Agy, and Gemini with 429 cooldown tracking.

Checks binary presence (`shutil.which`), local config/auth presence (never reading tokens),
and local 429 rate-limit cooldown state, with a configurable TTL cache.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from leafgit.model_pool import OFFLINE_FALLBACK_MODELS, _classify_tier
from leafgit.ollama_client import probe_hosts

SCAN_PROVIDERS: tuple[str, ...] = ("claude", "codex", "agy", "gemini", "ollama")
DEFAULT_SCAN_TTL = 300.0
# Local models come and go with `ollama pull` / `ollama rm` / `ollama serve`, so that one
# provider is looked at again within seconds (a plain HTTP call), not with the 5-minute cache.
OLLAMA_RESCAN_TTL = 10.0
OLLAMA_OFFLINE_RESCAN_TTL = 30.0
DEFAULT_COOLDOWN_SECONDS = 300.0

GEMINI_FALLBACK_MODELS: list[dict[str, str]] = [
    {
        "id": "gemini-2.5-pro",
        "label": "Gemini 2.5 Pro",
        "provider": "gemini",
        "cli": "gemini",
        "tier": "Deep Reasoning",
        "best_for": "Long-context LaTeX synthesis, proofs & full-paper review",
    },
    {
        "id": "gemini-2.5-flash",
        "label": "Gemini 2.5 Flash",
        "provider": "gemini",
        "cli": "gemini",
        "tier": "Fast",
        "best_for": "Quick edits, BibTeX cleanup & formatting",
    },
]

EFFORT_CONFIG: dict[str, tuple[str, ...]] = {
    "claude": ("low", "medium", "high", "xhigh", "max"),
    "codex": ("low", "medium", "high", "xhigh", "max"),
    "agy": ("low", "medium", "high", "xhigh", "max"),
    "gemini": (),  # Gemini CLI has no native --effort flag
    "ollama": (),  # Local Ollama models use default inference settings
}

_GEMINI_MODEL_RE = re.compile(r"^([a-zA-Z0-9._-]+)\s+\(([^)]+)\)\s*$")
LIVE_DISCOVERY_TIMEOUT = 10.0

# Approximate context window sizes (tokens) for Context Window % ring.
MODEL_CONTEXT_WINDOWS: dict[str, int] = {
    "claude": 200_000,
    "codex": 200_000,
    "agy": 1_000_000,
    "gemini": 1_000_000,
    "ollama": 32_768,
}


def context_window_for(provider: str, model: str | None = None) -> int:
    """Return estimated max context window in tokens for a provider/model."""
    low = (model or "").lower()
    if "1m" in low or "gemini" in low or "antigravity" in low:
        return 1_000_000
    if provider == "ollama" and any(k in low for k in ("llama3", "qwen", "gemma", "deepseek")):
        return 131_072
    return MODEL_CONTEXT_WINDOWS.get(provider, 200_000)


def _auth_present(provider: str) -> bool:
    """Check whether local CLI auth/config exists (never reading secret token values)."""
    home = Path.home()
    if provider == "claude":
        cfg = Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude")
        return bool(os.environ.get("ANTHROPIC_API_KEY")) or cfg.exists()
    if provider == "codex":
        cfg = Path(os.environ.get("CODEX_HOME") or home / ".codex")
        return bool(os.environ.get("OPENAI_API_KEY")) or cfg.exists()
    if provider == "agy":
        return (home / ".gemini").exists() or (home / ".config" / "antigravity").exists()
    return bool(os.environ.get("GEMINI_API_KEY")) or (home / ".gemini").exists()


def _run_cli(cmd: list[str], *, timeout: float = LIVE_DISCOVERY_TIMEOUT) -> str:
    """Run a CLI subcommand and return stdout on exit 0, or empty string on error."""
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout if proc.returncode == 0 else ""


_PROBE_LOCK = threading.Lock()
_PROBE_CACHE: dict[str, tuple[float, bool, str]] = {}


def probe_cli_binary(bin_path: str, *, ttl: float = DEFAULT_SCAN_TTL) -> tuple[bool, str]:
    """Verify a CLI binary is actually runnable via ``--version`` / ``--help`` (cached)."""
    now = time.monotonic()
    with _PROBE_LOCK:
        cached = _PROBE_CACHE.get(bin_path)
        if cached is not None and (now - cached[0]) < ttl:
            return cached[1], cached[2]
    runnable = False
    version = ""
    for flag in ("--version", "--help"):
        try:
            proc = subprocess.run(
                [bin_path, flag],
                capture_output=True,
                text=True,
                timeout=5.0,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            break
        if proc.returncode == 0:
            runnable = True
            first = next(
                (ln.strip() for ln in (proc.stdout or proc.stderr).splitlines() if ln.strip()), ""
            )
            version = first[:120]
            break
    with _PROBE_LOCK:
        _PROBE_CACHE[bin_path] = (now, runnable, version)
    return runnable, version


def _discover_agy_models(bin_path: str) -> list[dict[str, Any]]:
    """Query `agy models` (TSV `<id>\\t<label>`) for live Antigravity models."""
    out = _run_cli([bin_path, "models"])
    models: list[dict[str, Any]] = []
    for raw in out.splitlines():
        if "\t" not in raw:
            continue
        mid, label = raw.split("\t", 1)
        mid, label = mid.strip(), label.strip()
        if not mid:
            continue
        tier, best_for = _classify_tier(mid, "agy")
        models.append(
            {
                "id": mid,
                "label": label or mid,
                "provider": "agy",
                "cli": "agy",
                "tier": tier,
                "best_for": best_for,
                "source": "agy_cli",
            }
        )
    return models


def _discover_gemini_models(bin_path: str) -> list[dict[str, Any]]:
    """Query `gemini --list-models` for live Gemini CLI models."""
    out = _run_cli([bin_path, "--list-models"])
    models: list[dict[str, Any]] = []
    for raw in out.splitlines():
        m = _GEMINI_MODEL_RE.match(raw)
        if m:
            mid, label = m.group(1).strip(), m.group(2).strip()
            tier, best_for = _classify_tier(mid, "gemini")
            models.append(
                {
                    "id": mid,
                    "label": label or mid,
                    "provider": "gemini",
                    "cli": "gemini",
                    "tier": "Auto" if mid == "auto" else tier,
                    "best_for": best_for,
                    "source": "gemini_cli",
                }
            )
        elif models and raw.strip().startswith("Description:"):
            models[-1]["best_for"] = raw.split(":", 1)[1].strip()
    return models


def _discover_codex_models(bin_path: str) -> list[dict[str, Any]]:
    """Query `codex debug models` JSON catalog for live Codex models and effort levels."""
    out = _run_cli([bin_path, "debug", "models"])
    if not out.strip():
        return []
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return []
    raw_items = data.get("models") if isinstance(data, dict) else None
    if not isinstance(raw_items, list):
        return []
    listed = [m for m in raw_items if isinstance(m, dict) and m.get("visibility") == "list"]
    items = listed or [m for m in raw_items if isinstance(m, dict)]
    items.sort(key=lambda m: int(m.get("priority", 999)))
    models: list[dict[str, Any]] = []
    for item in items:
        mid = str(item.get("slug") or item.get("id") or "").strip()
        if not mid:
            continue
        label = str(item.get("display_name") or mid).strip()
        desc = str(item.get("description") or "").strip()
        tier, auto_best = _classify_tier(mid, "codex")
        efforts = [
            str(r["effort"])
            for r in (item.get("supported_reasoning_levels") or [])
            if isinstance(r, dict) and r.get("effort")
        ]
        models.append(
            {
                "id": mid,
                "label": label,
                "provider": "codex",
                "cli": "codex",
                "tier": tier,
                "best_for": desc or auto_best,
                "effort_levels": efforts,
                "source": "codex_cli",
            }
        )
    return models


def _discover_claude_models() -> list[dict[str, Any]]:
    """Read Claude Code's live local model catalog cache (`cache/model-catalog/*-cc.json`)."""
    cfg_dir = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    cat_dir = cfg_dir / "cache" / "model-catalog"
    if not cat_dir.is_dir():
        return []
    candidates = [p for p in cat_dir.glob("*-cc.json") if not p.name.endswith(".badges.json")]
    if not candidates:
        return []
    newest = max(candidates, key=lambda p: p.stat().st_mtime)
    try:
        data = json.loads(newest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    raw_models = (
        data.get("catalog", {}).get("config", {}).get("models", [])
        if isinstance(data, dict)
        else []
    )
    if not isinstance(raw_models, list):
        return []
    ordered = sorted(
        (m for m in raw_models if isinstance(m, dict) and m.get("id")),
        key=lambda m: 0 if m.get("section") == "main" else 1,
    )
    models: list[dict[str, Any]] = []
    for item in ordered:
        mid = str(item["id"]).strip()
        label = str(item.get("name") or mid).strip()
        desc = str(item.get("description") or "").strip()
        tier, auto_best = _classify_tier(mid, "claude")
        raw_rt = item.get("runtime")
        runtime: dict[str, Any] = raw_rt if isinstance(raw_rt, dict) else {}
        efforts = [str(e) for e in (runtime.get("effort_levels") or []) if e]
        models.append(
            {
                "id": mid,
                "label": label,
                "provider": "claude",
                "cli": "claude",
                "tier": tier,
                "best_for": desc or auto_best,
                "effort_levels": efforts,
                "source": "claude_catalog",
            }
        )
    return models


def _models_for(provider: str, bin_path: str | None = None) -> tuple[list[dict[str, Any]], str]:
    """Return live-discovered models for `provider`, falling back only when unavailable."""
    live: list[dict[str, Any]] = []
    if provider == "claude":
        live = _discover_claude_models()
    elif bin_path:
        discoverer = {
            "agy": _discover_agy_models,
            "codex": _discover_codex_models,
            "gemini": _discover_gemini_models,
        }.get(provider)
        live = discoverer(bin_path) if discoverer is not None else []
    if live:
        return live, str(live[0].get("source", "live"))
    if provider == "gemini":
        return [dict(m) for m in GEMINI_FALLBACK_MODELS], "fallback"
    return [dict(m) for m in OFFLINE_FALLBACK_MODELS.get(provider, [])], "fallback"


def _format_reset_hint(resets_at: int | None) -> str:
    if not resets_at:
        return ""
    rem = int(resets_at - time.time())
    if rem <= 60:
        return "resets soon"
    mins = rem // 60
    if mins < 60:
        return f"resets in {mins}m"
    hours = mins // 60
    rem_mins = mins % 60
    if hours < 24:
        return f"resets in {hours}h {rem_mins}m" if rem_mins else f"resets in {hours}h"
    days = hours // 24
    rem_hours = hours % 24
    return f"resets in {days}d {rem_hours}h" if rem_hours else f"resets in {days}d"


def _quota_limits_from_usage(
    provider: str,
    usage: dict[str, Any] | None,
    models: list[dict[str, Any]],
) -> tuple[dict[str, tuple[int | None, str]], tuple[int | None, str] | None]:
    """Derive proactive per-model or provider quota cooldowns from a usage snapshot."""
    if not isinstance(usage, dict):
        return {}, None
    windows = usage.get("windows")
    if not isinstance(windows, list):
        return {}, None
    model_limits: dict[str, tuple[int | None, str]] = {}
    provider_limit: tuple[int | None, str] | None = None
    for win in windows:
        if not isinstance(win, dict) or win.get("disabled"):
            continue
        used = win.get("used_percent")
        if not isinstance(used, (int, float)) or isinstance(used, bool) or float(used) < 100.0:
            continue
        wid = str(win.get("id") or "").lower()
        wlabel = str(win.get("label") or wid or "Quota").strip()
        raw_reset = win.get("resets_at")
        resets_at = int(raw_reset) if isinstance(raw_reset, (int, float)) else None
        hint = _format_reset_hint(resets_at)
        reason = f"{wlabel}: 100% used ({hint})" if hint else f"{wlabel}: 100% used"
        low = f"{wid} {wlabel.lower()}"
        if provider == "agy":
            is_third_party = any(k in low for k in ("3p", "claude", "gpt", "third-party"))
            is_gemini = "gemini" in low
            for m in models:
                mid = str(m.get("id") or "")
                is_gem_model = mid.lower().startswith("gemini")
                if (is_third_party and not is_gem_model) or (is_gemini and is_gem_model):
                    model_limits[mid] = (resets_at, reason)
        elif "sonnet" in low or "opus" in low:
            needle = "sonnet" if "sonnet" in low else "opus"
            for m in models:
                mid = str(m.get("id") or "")
                if needle in mid.lower():
                    model_limits[mid] = (resets_at, reason)
        else:
            provider_limit = (resets_at, reason)
    return model_limits, provider_limit


class ModelScanner:
    """Scans installed agent CLIs, auth readiness, and 429 cooldowns with TTL caching."""

    def __init__(
        self,
        *,
        ttl: float = DEFAULT_SCAN_TTL,
        ollama_url_getter: Callable[[], str] | None = None,
        usage_getter: Callable[[str], dict[str, Any] | None] | None = None,
    ) -> None:
        self.ttl = ttl
        self._ollama_url_getter = ollama_url_getter
        self._usage_getter = usage_getter
        self._lock = threading.Lock()
        self._cached_at: float = 0.0
        self._ollama_at: float = 0.0
        self._cache: dict[str, dict[str, Any]] = {}
        self._scan_lock = threading.Lock()  # one full scan at a time
        self._background: threading.Thread | None = None
        self._cooldowns: dict[str, tuple[float, str]] = {}
        self._model_cooldowns: dict[tuple[str, str], tuple[float, str]] = {}

    def record_rate_limit(
        self,
        provider: str,
        *,
        model: str = "",
        cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS,
        reason: str = "Rate limit (HTTP 429)",
    ) -> None:
        until = time.time() + max(1.0, cooldown_seconds)
        mod = model.strip()
        scoped_model = bool(
            mod
            and (
                provider == "agy"
                or "third-party" in reason.lower()
                or "switch to" in reason.lower()
            )
        )
        with self._lock:
            if scoped_model:
                self._model_cooldowns[(provider, mod)] = (until, reason)
            else:
                self._cooldowns[provider] = (until, reason)
            self._cached_at = 0.0  # invalidate cache so Picker reflects 429 immediately

    def clear_rate_limit(self, provider: str, *, model: str = "") -> None:
        mod = model.strip()
        with self._lock:
            self._cooldowns.pop(provider, None)
            if mod:
                self._model_cooldowns.pop((provider, mod), None)
            self._cached_at = 0.0

    def model_cooldown_info(self, provider: str, model: str) -> tuple[float | None, str]:
        now = time.time()
        key = (provider, model)
        with self._lock:
            entry = self._model_cooldowns.get(key)
            if entry is None:
                return None, ""
            if entry[0] <= now:
                self._model_cooldowns.pop(key, None)
                return None, ""
            return entry[0], entry[1]

    def cooldown_info(self, provider: str) -> tuple[float | None, str]:
        now = time.time()
        with self._lock:
            entry = self._cooldowns.get(provider)
            if entry is None:
                return None, ""
            if entry[0] <= now:
                self._cooldowns.pop(provider, None)
                return None, ""
            return entry[0], entry[1]

    def scan_provider(self, provider: str) -> dict[str, Any]:
        if provider == "ollama":
            configured_url = self._ollama_url_getter() if self._ollama_url_getter else ""
            cli_path = shutil.which("ollama") or ""
            diag = probe_hosts(
                configured_url=configured_url,
                timeout=2.5,
                retries=0,
                cli_path=cli_path,
                use_cli_fallback=bool(cli_path),
            )
            reachable = bool(diag["reachable"])
            local_models = list(diag["models"])
            return {
                "provider": "ollama",
                "installed": bool(cli_path) or reachable,
                "auth_ok": reachable,
                "status": str(diag["status"]),
                "cooldown_until": None,
                "cooldown_reason": "",
                "supports_effort": False,
                "effort_levels": [],
                "models": local_models,
                "model_source": "ollama_local" if reachable else "offline",
                "diagnostics": {
                    "active_host": diag["active_host"],
                    "reason": diag["reason"],
                    "attempts": diag["attempts"],
                    "cli_path": diag["cli_path"],
                    "cli_fallback_used": diag["cli_fallback_used"],
                },
            }
        bin_path = shutil.which(provider)
        installed = bin_path is not None
        models, model_source = _models_for(provider, bin_path if installed else None)
        runnable, cli_version = (
            probe_cli_binary(bin_path, ttl=self.ttl) if bin_path is not None else (False, "")
        )
        if installed and not runnable and model_source != "fallback":
            runnable = True
        auth_ok = _auth_present(provider) if installed else False
        until, reason = self.cooldown_info(provider)
        usage_model_limits: dict[str, tuple[int | None, str]] = {}
        usage_provider_limit: tuple[int | None, str] | None = None
        if self._usage_getter is not None and installed and provider in ("agy", "claude", "codex"):
            usage_model_limits, usage_provider_limit = _quota_limits_from_usage(
                provider, self._usage_getter(provider), models
            )
        if until is None and usage_provider_limit is not None:
            until, reason = usage_provider_limit
        if not installed:
            status = "missing_cli"
        elif not runnable:
            status = "broken_cli"
        elif until is not None or reason:
            status = "rate_limited"
        elif not auth_ok:
            status = "not_logged_in"
        else:
            status = "available"
        live_efforts = next(
            (m.get("effort_levels") for m in models if m.get("effort_levels")), None
        )
        efforts = list(live_efforts) if live_efforts else list(EFFORT_CONFIG.get(provider, ()))
        annotated_models: list[dict[str, Any]] = []
        for m in models:
            mid = str(m.get("id") or "")
            m_until, m_reason = self.model_cooldown_info(provider, mid)
            if m_until is None and mid in usage_model_limits:
                m_until, m_reason = usage_model_limits[mid]
            if m_until is not None or m_reason:
                annotated_models.append(
                    {
                        **m,
                        "status": "rate_limited",
                        "cooldown_until": int(m_until) if m_until is not None else None,
                        "cooldown_reason": m_reason,
                    }
                )
            else:
                annotated_models.append(dict(m))
        return {
            "provider": provider,
            "installed": installed,
            "runnable": runnable,
            "cli_version": cli_version,
            "auth_ok": auth_ok,
            "status": status,
            "cooldown_until": int(until) if until is not None else None,
            "cooldown_reason": reason,
            "supports_effort": bool(efforts),
            "effort_levels": efforts,
            "models": annotated_models,
            "model_source": model_source,
        }

    def _ollama_stale(self, now: float) -> bool:
        """Has the cached Ollama entry outlived its short TTL (longer while the daemon is off)?"""
        entry = self._cache.get("ollama")
        if entry is None:
            return False
        ttl = OLLAMA_RESCAN_TTL if entry.get("models") else OLLAMA_OFFLINE_RESCAN_TTL
        return (now - self._ollama_at) >= ttl

    def scan(self, *, refresh: bool = False, wait: bool = True) -> dict[str, Any]:
        """Every provider's state. ``wait=False`` never blocks on the (slow) CLI probes.

        With ``wait=False`` an answer older than the TTL is returned as it is (``stale``) while a
        fresh scan runs in the background, and the very first call, before anything is known,
        answers ``loading`` with no providers instead of holding the page for 10-15 s.
        """
        now = time.monotonic()
        with self._lock:
            known = {k: dict(v) for k, v in self._cache.items()}
            fresh = bool(known) and (now - self._cached_at) < self.ttl
            stale_ollama = fresh and self._ollama_stale(now)
        if not refresh and fresh:
            if stale_ollama:  # only the local models are looked at again
                entry = self.scan_provider("ollama")
                with self._lock:
                    self._cache["ollama"] = entry
                    self._ollama_at = time.monotonic()
                known["ollama"] = dict(entry)
            return {"providers": known, "cached": True, "scanned_at": int(time.time())}
        if not wait and not refresh:
            self.start_background_scan()
            if known:
                return {
                    "providers": known,
                    "cached": True,
                    "stale": True,
                    "scanned_at": int(time.time()),
                }
            return {
                "providers": {},
                "cached": False,
                "loading": True,
                "scanned_at": int(time.time()),
            }
        return self._scan_all(started=now, force=refresh)

    def start_background_scan(self) -> bool:
        """Begin a full scan in a thread unless one is running; True when one was started."""
        with self._lock:
            if self._background is not None and self._background.is_alive():
                return False
            self._background = threading.Thread(
                target=self._scan_all, kwargs={"started": time.monotonic()}, daemon=True
            )
            self._background.start()
        return True

    def _scan_all(self, *, started: float, force: bool = False) -> dict[str, Any]:
        """One full scan at a time: a caller that waited for another one's result takes it."""
        with self._scan_lock:
            with self._lock:
                done_meanwhile = self._cached_at >= started and bool(self._cache)
                prev_cache = {k: dict(v) for k, v in self._cache.items()}
                if done_meanwhile and not force:
                    return {
                        "providers": prev_cache,
                        "cached": True,
                        "scanned_at": int(time.time()),
                    }
            with ThreadPoolExecutor(max_workers=len(SCAN_PROVIDERS)) as pool:
                futs = {p: pool.submit(self.scan_provider, p) for p in SCAN_PROVIDERS}
                fresh = {p: futs[p].result() for p in SCAN_PROVIDERS}
            for p, entry in fresh.items():
                prev = prev_cache.get(p)
                if (
                    entry.get("model_source") == "fallback"
                    and entry.get("installed")
                    and prev is not None
                    and prev.get("model_source") not in (None, "fallback", "offline")
                    and prev.get("models")
                ):
                    entry["models"] = list(prev["models"])
                    entry["model_source"] = prev["model_source"]
                    entry["effort_levels"] = list(prev.get("effort_levels") or [])
                    entry["supports_effort"] = bool(prev.get("supports_effort"))
            with self._lock:
                self._cache = fresh
                self._cached_at = self._ollama_at = time.monotonic()
            return {
                "providers": fresh,
                "cached": False,
                "scanned_at": int(time.time()),
            }
