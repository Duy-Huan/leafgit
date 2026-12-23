"""Unified GitHub & Overleaf credentials manager with 0600 local storage and zero-friction sync."""

from __future__ import annotations

import json
import os
import subprocess
import urllib.request
from pathlib import Path
from typing import Any

from leafgit.fsutil import atomic_write_text, os_error_text
from leafgit.overleaf_wrapper import OverleafAuthError, OverleafClient
from leafgit.registry import get_default_config_dir


def _reject_control_chars(value: str, field: str) -> None:
    if any(ch in value for ch in ("\r", "\n", "\x00")):
        raise ValueError(f"Invalid control character in {field}.")


def _mask_secret(secret: str | None) -> str | None:
    if secret is None or not secret.strip():
        return None
    s = secret.strip()
    if len(s) <= 8:
        return "****"
    return f"{s[:4]}****{s[-4:]}"


class AuthManager:
    """Manages the GitHub sign-in (`gh`) and Overleaf (cookie) credentials."""

    def __init__(
        self,
        config_dir: Path | None = None,
        home_dir: Path | None = None,
        git_credentials_path: Path | None = None,
    ) -> None:
        self.config_dir = (config_dir or get_default_config_dir()).expanduser().resolve()
        self.home_dir = (home_dir or Path.home()).expanduser().resolve()
        self._git_creds_override = (
            git_credentials_path.expanduser().resolve()
            if git_credentials_path is not None
            else None
        )
        self.creds_path = self.config_dir / "credentials.json"

    def _load(self) -> dict[str, Any]:
        if not self.creds_path.is_file():
            return {}
        try:
            data = json.loads(self.creds_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (json.JSONDecodeError, OSError, UnicodeDecodeError):
            return {}

    def _save(self, data: dict[str, Any]) -> None:
        atomic_write_text(self.creds_path, json.dumps(data, indent=2) + "\n", mode=0o600)

    def _git_credentials_path(self) -> Path:
        """The container points this at a volume so the PAT survives re-creation."""
        if self._git_creds_override is not None:
            return self._git_creds_override
        override = os.environ.get("LEAFGIT_GIT_CREDENTIALS", "").strip()
        return Path(override) if override else self.home_dir / ".git-credentials"

    def _set_git_config(self, key: str, value: str) -> None:
        env = {**os.environ, "HOME": str(self.home_dir)}
        try:
            subprocess.run(
                ["git", "config", "--global", "--", key, value],
                capture_output=True,
                timeout=10,
                env=env,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return

    def _gh(self, *args: str, timeout: int = 30) -> str | None:
        """Output of a `gh` command, or None when gh is missing, signed out or failing."""
        try:
            proc = subprocess.run(
                ["gh", *args], capture_output=True, text=True, timeout=timeout, check=False
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        return proc.stdout.strip() if proc.returncode == 0 else None

    def _detect_gh_cli_user(self) -> str | None:
        return self._gh("api", "user", "--jq", ".login", timeout=4) or None

    def _git_config_value(self, key: str) -> str:
        env = {**os.environ, "HOME": str(self.home_dir)}
        try:
            proc = subprocess.run(
                ["git", "config", "--global", "--get", key],
                capture_output=True,
                text=True,
                timeout=10,
                env=env,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return ""
        return proc.stdout.strip()

    def adopt_gh_login(self) -> str:
        """Make Git use the `gh` session, fill in a missing commit identity; return the user."""
        raw = self._gh("api", "user")
        try:
            info = json.loads(raw or "")
            login, number = str(info["login"]), int(info["id"])
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError("GitHub did not say who is signed in.") from exc
        if self._gh("auth", "setup-git", "--hostname", "github.com") is None:
            raise ValueError("`gh auth setup-git` failed; Git cannot use the sign-in.")
        if not self._git_config_value("user.name"):
            self._set_git_config("user.name", str(info.get("name") or login))
        if not self._git_config_value("user.email"):
            self._set_git_config("user.email", f"{number}+{login}@users.noreply.github.com")
        self._forget_token()  # a token saved by an older version is no longer needed
        return login

    def _forget_token(self) -> None:
        data = self._load()
        if data.pop("github", None) is not None:
            self._save(data)
        git_creds = self._git_credentials_path()
        if git_creds.is_file():
            kept = [
                ln
                for ln in git_creds.read_text(encoding="utf-8", errors="replace").splitlines()
                if "@github.com" not in ln and ln.strip()
            ]
            atomic_write_text(git_creds, ("\n".join(kept) + "\n") if kept else "", mode=0o600)

    def clear_github_auth(self) -> dict[str, Any]:
        """Sign out of `gh` and remove a token saved by an older version."""
        self._gh("auth", "logout", "--hostname", "github.com")
        self._forget_token()
        return {"connected": False}

    def save_overleaf_auth(
        self, cookie: str, client: OverleafClient | None = None
    ) -> dict[str, Any]:
        """Save Overleaf session cookie via OverleafClient and record masked status."""
        clean_cookie = cookie.strip()
        if not clean_cookie:
            raise ValueError("Overleaf cookie cannot be empty.")
        _reject_control_chars(clean_cookie, "Overleaf cookie")
        ol_client = client or OverleafClient()
        try:
            ol_client.login_cookie(clean_cookie)
        except OverleafAuthError as exc:
            raise OverleafAuthError(
                "Overleaf rejected this cookie. Copy the current overleaf_session2 value, "
                "or use Sign in with Firefox."
            ) from exc
        masked = _mask_secret(clean_cookie)
        data = self._load()
        data["overleaf"] = {"cookie_masked": masked, "connected": True}
        self._save(data)
        return {"connected": True, "cookie_masked": masked}

    def clear_overleaf_auth(self) -> dict[str, Any]:
        """Remove stored Overleaf connection status from LeafGit credentials."""
        data = self._load()
        data.pop("overleaf", None)
        self._save(data)
        return {"connected": False}

    def _stored_token(self) -> tuple[str, str]:
        """(token, user) saved by a version that still asked for one."""
        raw = self._load().get("github")
        cfg: dict[str, Any] = raw if isinstance(raw, dict) else {}
        return str(cfg.get("token") or "").strip(), str(cfg.get("username") or "")

    def verify_github(self) -> dict[str, Any]:
        """Verify GitHub authentication via `gh`, or a token saved by an older version."""
        if gh_user := self._detect_gh_cli_user():
            return {"ok": True, "source": "gh_cli", "username": gh_user}
        token, username = self._stored_token()
        if not token:
            return {"ok": False, "source": "none", "error": "Not signed in: run `gh auth login`."}
        req = urllib.request.Request(
            "https://api.github.com/user",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "User-Agent": "LeafGit",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                info = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            return {"ok": False, "source": "pat", "error": os_error_text(exc)}
        login = info.get("login") if isinstance(info, dict) else None
        return {"ok": True, "source": "pat", "username": str(login or username)}

    def verify_overleaf(self, client: OverleafClient | None = None) -> dict[str, Any]:
        """Verify Overleaf session by listing accessible projects."""
        ol_client = client or OverleafClient()
        try:
            projects = ol_client.list_projects()
            return {"ok": True, "project_count": len(projects)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def verify_connections(self) -> dict[str, Any]:
        """Verify both GitHub and Overleaf connections in a single call."""
        return {
            "github": self.verify_github(),
            "overleaf": self.verify_overleaf(),
        }

    def get_status(self) -> dict[str, Any]:
        """Return safe masked connection status for GitHub, Overleaf and NotebookLM."""
        raw_ol = self._load().get("overleaf")
        ol_cfg: dict[str, Any] = raw_ol if isinstance(raw_ol, dict) else {}
        token, username = self._stored_token()
        source, user = "pat" if token else "none", username if token else ""
        if cli_user := self._detect_gh_cli_user():
            source, user = "gh_cli", cli_user
        return {
            "github": {
                "connected": source != "none",
                "username": user,
                "email": self._git_config_value("user.email"),
                "source": source,
            },
            "overleaf": {
                "connected": bool(ol_cfg.get("connected")),
                "cookie_masked": ol_cfg.get("cookie_masked"),
                "source": "cookie" if ol_cfg.get("connected") else "none",
            },
            "notebooklm": self._notebooklm_status(),
        }

    def _notebooklm_status(self) -> dict[str, Any]:
        """Signed in when notebooklm-py has a stored session (it may have expired)."""
        home = Path(os.environ.get("NOTEBOOKLM_HOME") or self.home_dir / ".notebooklm")
        stored = (home / "storage_state.json").is_file() or any(
            home.glob("profiles/*/storage_state.json")
        )
        return {"connected": stored, "source": "cookie" if stored else "none"}
