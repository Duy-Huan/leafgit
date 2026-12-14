"""Real-time CLI & model scanner for Claude, Codex, Agy, and Gemini with 429 cooldown tracking.

Checks binary presence (`shutil.which`), local config/auth presence (never reading tokens),
and local 429 rate-limit cooldown state, with a configurable TTL cache.
"""

from __future__ import annotations

import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from leafgit.model_pool import OFFLINE_FALLBACK_MODELS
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
    "claude": ("low", "medium", "high", "max"),
    "codex": ("low", "medium", "high", "max"),
    "agy": ("low", "medium", "high", "max"),
    "gemini": (),  # Gemini CLI has no native --effort flag
    "ollama": (),  # Local Ollama models use default inference settings
}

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


def _models_for(provider: str) -> list[dict[str, str]]:
    if provider == "gemini":
        return [dict(m) for m in GEMINI_FALLBACK_MODELS]
    return [dict(m) for m in OFFLINE_FALLBACK_MODELS.get(provider, [])]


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
            }
        installed = shutil.which(provider) is not None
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
        efforts = list(EFFORT_CONFIG.get(provider, ()))
        return {
            "provider": provider,
            "installed": installed,
            "auth_ok": auth_ok,
            "status": status,
            "cooldown_until": int(until) if until is not None else None,
            "cooldown_reason": reason,
            "supports_effort": bool(efforts),
            "effort_levels": efforts,
            "models": _models_for(provider),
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
        fresh = {p: self.scan_provider(p) for p in SCAN_PROVIDERS}
        with self._lock:
            self._cache = fresh
            self._cached_at = time.monotonic()
        return {
            "providers": fresh,
            "cached": False,
            "scanned_at": int(time.time()),
        }
