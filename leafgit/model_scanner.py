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
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from leafgit.model_pool import OFFLINE_FALLBACK_MODELS, _classify_tier
from leafgit.ollama_client import list_local_models

SCAN_PROVIDERS: tuple[str, ...] = ("claude", "codex", "agy", "gemini", "ollama")
DEFAULT_SCAN_TTL = 300.0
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


class ModelScanner:
    """Scans installed agent CLIs, auth readiness, and 429 cooldowns with TTL caching."""

    def __init__(self, *, ttl: float = DEFAULT_SCAN_TTL) -> None:
        self.ttl = ttl
        self._lock = threading.Lock()
        self._cached_at: float = 0.0
        self._cache: dict[str, dict[str, Any]] = {}
        self._cooldowns: dict[str, tuple[float, str]] = {}

    def record_rate_limit(
        self,
        provider: str,
        *,
        cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS,
        reason: str = "Rate limit (HTTP 429)",
    ) -> None:
        until = time.time() + max(1.0, cooldown_seconds)
        with self._lock:
            self._cooldowns[provider] = (until, reason)
            self._cached_at = 0.0  # invalidate cache so Picker reflects 429 immediately

    def clear_rate_limit(self, provider: str) -> None:
        with self._lock:
            self._cooldowns.pop(provider, None)
            self._cached_at = 0.0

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
            cli_found = shutil.which("ollama") is not None
            reachable, local_models = list_local_models()
            if reachable and local_models:
                status = "available"
            elif reachable:
                status = "no_models"
            elif cli_found:
                status = "offline"
            else:
                status = "missing_cli"
            return {
                "provider": "ollama",
                "installed": cli_found or reachable,
                "auth_ok": reachable,
                "status": status,
                "cooldown_until": None,
                "cooldown_reason": "",
                "supports_effort": False,
                "effort_levels": [],
                "models": local_models,
                "model_source": "ollama_local" if reachable else "offline",
            }
        bin_path = shutil.which(provider)
        installed = bin_path is not None
        auth_ok = _auth_present(provider) if installed else False
        until, reason = self.cooldown_info(provider)
        if not installed:
            status = "missing_cli"
        elif until is not None:
            status = "rate_limited"
        elif not auth_ok:
            status = "not_logged_in"
        else:
            status = "available"
        models, model_source = _models_for(provider, bin_path if installed else None)
        live_efforts = next(
            (m.get("effort_levels") for m in models if m.get("effort_levels")), None
        )
        efforts = list(live_efforts) if live_efforts else list(EFFORT_CONFIG.get(provider, ()))
        return {
            "provider": provider,
            "installed": installed,
            "auth_ok": auth_ok,
            "status": status,
            "cooldown_until": int(until) if until is not None else None,
            "cooldown_reason": reason,
            "supports_effort": bool(efforts),
            "effort_levels": efforts,
            "models": models,
            "model_source": model_source,
        }

    def scan(self, *, refresh: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            if not refresh and self._cache and (now - self._cached_at) < self.ttl:
                return {
                    "providers": {k: dict(v) for k, v in self._cache.items()},
                    "cached": True,
                    "scanned_at": int(time.time()),
                }
            prev_cache = {k: dict(v) for k, v in self._cache.items()}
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
            self._cached_at = time.monotonic()
        return {
            "providers": fresh,
            "cached": False,
            "scanned_at": int(time.time()),
        }
