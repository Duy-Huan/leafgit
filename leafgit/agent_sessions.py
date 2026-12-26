"""SQLite + per-repo .paper_materials JSONL store for AI Agent sessions and tool actions."""

from __future__ import annotations

import contextlib
import contextvars
import json
import os
import re
import socket
import sqlite3
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from leafgit.fsutil import atomic_write_text, one_writer
from leafgit.registry import get_default_config_dir

current_agent_source: contextvars.ContextVar[str] = contextvars.ContextVar(
    "leafgit_agent_source", default="stdio"
)


def get_device_id() -> str:
    """Return human-readable device identifier (e.g. 'home-pc' or 'laptop')."""
    env_name = os.environ.get("LEAFGIT_DEVICE_NAME", "").strip()
    raw = env_name or socket.gethostname() or "local"
    cleaned = "".join(c if c.isalnum() or c in "-_" else "-" for c in raw).strip("-")
    return cleaned[:32] or "local"


class AgentSession(BaseModel):
    """Structured record of an AI Agent working session on a paper."""

    id: int
    session_uid: str = ""
    device_id: str = ""
    project: str
    agent_name: str
    model_name: str | None = None
    session_title: str
    user_intent: str
    agent_response_summary: str
    commit_sha: str | None = None
    remote_url: str | None = None
    status: str = "completed"
    context_summary: str = ""
    pinned_files: list[str] = []
    open_tasks: list[str] = []
    compaction_count: int = 0
    created_at: str


def _filename_part(value: str) -> str:
    """Reduce an id from a git-synced record to characters that cannot leave the folder."""
    return "".join(c if c.isalnum() or c in "-_" else "-" for c in value)


def _row_to_session(row: sqlite3.Row) -> AgentSession:
    d = dict(row)
    pinned_raw = d.pop("pinned_files_json", "[]") or "[]"
    tasks_raw = d.pop("open_tasks_json", "[]") or "[]"
    d["pinned_files"] = json.loads(pinned_raw)
    d["open_tasks"] = json.loads(tasks_raw)
    d["context_summary"] = str(d.get("context_summary") or "")
    d["compaction_count"] = int(d.get("compaction_count") or 0)
    d.pop("native_sessions", None)  # ids of this machine's CLIs, read by native_session()
    return AgentSession(**d)


class AgentToolAction(BaseModel):
    """Single audited MCP tool invocation by an AI Agent."""

    id: int
    session_id: int | None = None
    project: str | None = None
    agent_source: str
    tool_name: str
    arguments_json: str
    result_summary: str
    success: bool
    duration_ms: int
    created_at: str


class AgentMessage(BaseModel):
    """Single multimodal chat turn (text + attached files/images) inside an AI session."""

    id: int
    session_id: int
    role: str
    content: str
    attachments: list[dict[str, Any]] = []
    created_at: str
    provider: str = ""
    model_name: str = ""


def _use_wal(conn: sqlite3.Connection, wait: float = 15.0) -> None:
    """Turn on write-ahead logging. While a new database is switched to it, SQLite says "locked"
    at once to the others without waiting, so ask again until it is done."""
    until = time.monotonic() + wait
    while True:
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError:
            if time.monotonic() > until:
                raise
            time.sleep(0.02)


class AgentSessionStore:
    """SQLite (WAL) store for AI Agent chat sessions and tool action timelines."""

    def __init__(self, config_dir: Path | None = None) -> None:
        self.config_dir = config_dir if config_dir is not None else get_default_config_dir()
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.config_dir / "agent_sessions.db"
        self._init_db()

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Yield a connection that commits or rolls back, and is always closed."""
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        try:
            conn.row_factory = sqlite3.Row
            _use_wal(conn)
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS agent_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_uid TEXT NOT NULL DEFAULT '',
                    device_id TEXT NOT NULL DEFAULT '',
                    project TEXT NOT NULL,
                    agent_name TEXT NOT NULL,
                    model_name TEXT,
                    session_title TEXT NOT NULL,
                    user_intent TEXT NOT NULL,
                    agent_response_summary TEXT NOT NULL,
                    commit_sha TEXT,
                    remote_url TEXT,
                    status TEXT NOT NULL DEFAULT 'completed',
                    context_summary TEXT NOT NULL DEFAULT '',
                    pinned_files_json TEXT NOT NULL DEFAULT '[]',
                    open_tasks_json TEXT NOT NULL DEFAULT '[]',
                    compaction_count INTEGER NOT NULL DEFAULT 0,
                    native_sessions TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS agent_tool_actions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id INTEGER,
                    project TEXT,
                    agent_source TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    arguments_json TEXT NOT NULL,
                    result_summary TEXT NOT NULL,
                    success INTEGER NOT NULL,
                    duration_ms INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(session_id) REFERENCES agent_sessions(id)
                );
                CREATE TABLE IF NOT EXISTS agent_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    attachments_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    provider TEXT NOT NULL DEFAULT '',
                    model_name TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY(session_id) REFERENCES agent_sessions(id)
                );
                """
            )
            msg_cols = {
                r["name"] for r in conn.execute("PRAGMA table_info(agent_messages)").fetchall()
            }
            for col_name, col_def in (
                ("provider", "TEXT NOT NULL DEFAULT ''"),
                ("model_name", "TEXT NOT NULL DEFAULT ''"),
            ):
                if col_name not in msg_cols:
                    conn.execute(f"ALTER TABLE agent_messages ADD COLUMN {col_name} {col_def}")
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(agent_sessions)").fetchall()}
            for col_name, col_def in (
                ("model_name", "TEXT"),
                ("session_uid", "TEXT NOT NULL DEFAULT ''"),
                ("device_id", "TEXT NOT NULL DEFAULT ''"),
                ("context_summary", "TEXT NOT NULL DEFAULT ''"),
                ("pinned_files_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("open_tasks_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("compaction_count", "INTEGER NOT NULL DEFAULT 0"),
                ("native_sessions", "TEXT NOT NULL DEFAULT '{}'"),
            ):
                if col_name not in cols:  # pragma: no cover
                    conn.execute(f"ALTER TABLE agent_sessions ADD COLUMN {col_name} {col_def}")

    def record_tool_action(
        self,
        project: str | None,
        agent_source: str,
        tool_name: str,
        arguments: dict[str, Any],
        result_summary: str,
        success: bool = True,
        duration_ms: int = 0,
        session_id: int | None = None,
    ) -> AgentToolAction:
        """Persist a single MCP tool execution with agent attribution."""
        now = datetime.now(UTC).isoformat()
        args_json = json.dumps(arguments, default=str)[:2000]
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO agent_tool_actions
                (session_id, project, agent_source, tool_name, arguments_json,
                 result_summary, success, duration_ms, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    project,
                    agent_source,
                    tool_name,
                    args_json,
                    result_summary[:1000],
                    1 if success else 0,
                    duration_ms,
                    now,
                ),
            )
            action_id = int(cur.lastrowid or 0)
        return AgentToolAction(
            id=action_id,
            session_id=session_id,
            project=project,
            agent_source=agent_source,
            tool_name=tool_name,
            arguments_json=args_json,
            result_summary=result_summary[:1000],
            success=success,
            duration_ms=duration_ms,
            created_at=now,
        )

    def log_session(
        self,
        project: str,
        agent_name: str,
        session_title: str,
        user_intent: str,
        agent_response_summary: str,
        commit_sha: str | None = None,
        remote_url: str | None = None,
        status: str = "completed",
        repo_path: Path | None = None,
        model_name: str | None = None,
        device_id: str | None = None,
        session_uid: str | None = None,
    ) -> AgentSession:
        """Record an AI session summary, link recent unlinked actions, and mirror to repo."""
        now = datetime.now(UTC).isoformat()
        uid = session_uid or uuid.uuid4().hex
        dev = device_id or get_device_id()
        remote_url = web_url(remote_url) if remote_url else None
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO agent_sessions
                (session_uid, device_id, project, agent_name, model_name, session_title,
                 user_intent, agent_response_summary, commit_sha, remote_url, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uid,
                    dev,
                    project,
                    agent_name,
                    model_name,
                    session_title,
                    user_intent,
                    agent_response_summary,
                    commit_sha,
                    remote_url,
                    status,
                    now,
                ),
            )
            session_id = int(cur.lastrowid or 0)
            conn.execute(
                """
                UPDATE agent_tool_actions
                SET session_id = ?
                WHERE session_id IS NULL
                  AND agent_source = ?
                  AND (project = ? OR project IS NULL)
                """,
                (session_id, agent_name, project),
            )

        session = AgentSession(
            id=session_id,
            session_uid=uid,
            device_id=dev,
            project=project,
            agent_name=agent_name,
            model_name=model_name,
            session_title=session_title,
            user_intent=user_intent,
            agent_response_summary=agent_response_summary,
            commit_sha=commit_sha,
            remote_url=remote_url,
            status=status,
            created_at=now,
        )

        if repo_path is not None:
            sessions_dir = repo_path.resolve() / ".paper_materials" / "agent_sessions"
            sessions_dir.mkdir(parents=True, exist_ok=True)
            with (sessions_dir / "sessions.jsonl").open("a", encoding="utf-8") as fp:
                fp.write(session.model_dump_json() + "\n")
            self.export_session_record(session_id, repo_path)
            if remote_url:
                save_active_remote(
                    repo_path=repo_path,
                    provider=agent_name,
                    url=remote_url,
                    device_id=dev,
                    model_name=model_name,
                    session_uid=uid,
                )

        return session

    def export_session_record(self, session_id: int, repo_path: Path) -> Path | None:
        """Write a zero-conflict per-session JSON snapshot into .paper_materials/agent_sessions/."""
        detail = self.get_session_detail(session_id)
        if detail is None:
            return None
        sess = detail["session"]
        uid = str(sess.get("session_uid") or f"id{session_id}")
        dev = str(sess.get("device_id") or "local")
        ts = str(sess.get("created_at") or "").replace(":", "").replace("-", "")[:15] or "00000000"
        records_dir = repo_path.resolve() / ".paper_materials" / "agent_sessions" / "records"
        records_dir.mkdir(parents=True, exist_ok=True)
        name = "_".join(_filename_part(p) for p in (ts, dev, uid[:8]))
        target = records_dir / f"{name}.json"
        atomic_write_text(target, json.dumps(detail, indent=2, ensure_ascii=False) + "\n")
        return target

    def hydrate_from_repo(self, repo_path: Path, project: str) -> dict[str, int]:
        """Import/upsert per-session records from .paper_materials/agent_sessions/ into SQLite."""
        records_dir = repo_path.resolve() / ".paper_materials" / "agent_sessions" / "records"
        imported = 0
        updated = 0
        if not records_dir.is_dir():
            return {"imported": 0, "updated": 0}

        for rec_file in sorted(records_dir.glob("*.json")):
            try:
                payload = json.loads(rec_file.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                continue
            if not isinstance(payload, dict):
                continue
            sess = payload.get("session")
            if not isinstance(sess, dict):
                continue
            uid = str(sess.get("session_uid") or rec_file.stem)
            messages = payload.get("messages") or []
            with self._connect() as conn:
                existing = conn.execute(
                    "SELECT id FROM agent_sessions WHERE session_uid = ?", (uid,)
                ).fetchone()
                if existing is None:
                    cur = conn.execute(
                        """
                        INSERT INTO agent_sessions
                        (session_uid, device_id, project, agent_name, model_name, session_title,
                         user_intent, agent_response_summary, commit_sha, remote_url,
                         status, context_summary, pinned_files_json, open_tasks_json,
                         compaction_count, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            uid,
                            str(sess.get("device_id") or "remote"),
                            project,
                            str(sess.get("agent_name") or "claude"),
                            sess.get("model_name"),
                            str(sess.get("session_title") or "Synced Session"),
                            str(sess.get("user_intent") or ""),
                            str(sess.get("agent_response_summary") or ""),
                            sess.get("commit_sha"),
                            _synced_url(sess.get("remote_url")),
                            str(sess.get("status") or "completed"),
                            str(sess.get("context_summary") or ""),
                            json.dumps(sess.get("pinned_files") or []),
                            json.dumps(sess.get("open_tasks") or []),
                            int(sess.get("compaction_count") or 0),
                            str(sess.get("created_at") or datetime.now(UTC).isoformat()),
                        ),
                    )
                    sid = int(cur.lastrowid or 0)
                    imported += 1
                else:
                    sid = int(existing["id"])
                    conn.execute(
                        """
                        UPDATE agent_sessions
                        SET remote_url = COALESCE(?, remote_url),
                            commit_sha = COALESCE(?, commit_sha),
                            model_name = COALESCE(?, model_name),
                            context_summary = CASE WHEN ? != '' THEN ? ELSE context_summary END,
                            pinned_files_json = ?,
                            open_tasks_json = ?,
                            compaction_count = MAX(compaction_count, ?)
                        WHERE id = ?
                        """,
                        (
                            _synced_url(sess.get("remote_url")),
                            sess.get("commit_sha"),
                            sess.get("model_name"),
                            str(sess.get("context_summary") or ""),
                            str(sess.get("context_summary") or ""),
                            json.dumps(sess.get("pinned_files") or []),
                            json.dumps(sess.get("open_tasks") or []),
                            int(sess.get("compaction_count") or 0),
                            sid,
                        ),
                    )
                    updated += 1

                existing_msg_keys = {
                    (str(r["role"]), str(r["created_at"]), str(r["content"]))
                    for r in conn.execute(
                        "SELECT role, created_at, content FROM agent_messages WHERE session_id = ?",
                        (sid,),
                    ).fetchall()
                }
                for m in messages:
                    m_role = str(m.get("role") or "user")
                    m_ts = str(m.get("created_at") or "")
                    m_content = str(m.get("content") or "")
                    if (m_role, m_ts, m_content) not in existing_msg_keys:
                        conn.execute(
                            """
                            INSERT INTO agent_messages
                            (session_id, role, content, attachments_json, created_at)
                            VALUES (?, ?, ?, ?, ?)
                            """,
                            (
                                sid,
                                m_role,
                                m_content,
                                json.dumps(m.get("attachments") or [], default=str),
                                m_ts or datetime.now(UTC).isoformat(),
                            ),
                        )
        return {"imported": imported, "updated": updated}

    def list_sessions(
        self,
        project: str | None = None,
        agent_name: str | None = None,
        date: str | None = None,
        has_commit: bool | None = None,
        limit: int = 50,
    ) -> list[AgentSession]:
        """Query recorded AI sessions with optional project, agent, date, and commit filters."""
        clauses: list[str] = []
        params: list[Any] = []
        if project:
            clauses.append("project = ?")
            params.append(project)
        if agent_name:
            clauses.append("agent_name = ?")
            params.append(agent_name)
        if date:
            clauses.append("created_at LIKE ?")
            params.append(f"{date}%")
        if has_commit is True:
            clauses.append("commit_sha IS NOT NULL AND commit_sha != ''")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM agent_sessions {where} ORDER BY id DESC LIMIT ?",
                params,
            ).fetchall()
        return [_row_to_session(r) for r in rows]

    def add_message(
        self,
        session_id: int,
        role: str,
        content: str,
        attachments: list[dict[str, Any]] | None = None,
        repo_path: Path | None = None,
        *,
        provider: str = "",
        model_name: str = "",
    ) -> AgentMessage:
        """Append a multimodal message (text + file/image attachments) to a session."""
        now = datetime.now(UTC).isoformat()
        att_list = attachments or []
        att_json = json.dumps(att_list, default=str)
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO agent_messages
                    (session_id, role, content, attachments_json, created_at, provider, model_name)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (session_id, role, content, att_json, now, provider, model_name),
            )
            msg_id = int(cur.lastrowid or 0)
        msg = AgentMessage(
            id=msg_id,
            session_id=session_id,
            role=role,
            content=content,
            attachments=att_list,
            created_at=now,
            provider=provider,
            model_name=model_name,
        )
        if repo_path is not None:
            self.export_session_record(session_id, repo_path)
        return msg

    def last_assistant_model(self, session_id: int) -> tuple[str, str]:
        """Return `(provider, model_name)` of the most recent assistant message in a session."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT provider, model_name FROM agent_messages
                WHERE session_id = ? AND role = 'assistant'
                ORDER BY id DESC LIMIT 1
                """,
                (session_id,),
            ).fetchone()
        if not row:
            return "", ""
        provider = str(row["provider"] or "")
        # Antigravity is stored as "agy" or "antigravity"; one provider is not a hand-off.
        return ("agy" if provider == "antigravity" else provider), str(row["model_name"] or "")

    def native_session(self, session_id: int, provider: str) -> str:
        """The session id of one CLI (claude, codex, agy) that this chat continues, or ''."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT native_sessions FROM agent_sessions WHERE id = ?", (session_id,)
            ).fetchone()
        return str(json.loads(row["native_sessions"]).get(provider, "")) if row else ""

    def set_native_session(self, session_id: int, provider: str, native_id: str) -> None:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")  # read and write as one step
            row = conn.execute(
                "SELECT native_sessions FROM agent_sessions WHERE id = ?", (session_id,)
            ).fetchone()
            if row is None:
                return
            ids = {**json.loads(row["native_sessions"]), provider: native_id}
            conn.execute(
                "UPDATE agent_sessions SET native_sessions = ? WHERE id = ?",
                (json.dumps(ids), session_id),
            )

    def update_session_model(
        self,
        session_id: int,
        agent_name: str,
        model_name: str | None,
        repo_path: Path | None = None,
    ) -> None:
        """Persist the active provider and model on a session after a mid-chat switch."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE agent_sessions SET agent_name = ?, model_name = ? WHERE id = ?",
                (agent_name, model_name or None, session_id),
            )
        if repo_path is not None:
            self.export_session_record(session_id, repo_path)

    def update_session_title(
        self,
        session_id: int,
        session_title: str,
        repo_path: Path | None = None,
    ) -> AgentSession | None:
        """Rename a chat session and refresh its portable repo record."""
        cleaned = " ".join(session_title.strip().split())[:160]
        if not cleaned:
            raise ValueError("Session title must not be empty.")
        with self._connect() as conn:
            conn.execute(
                "UPDATE agent_sessions SET session_title = ? WHERE id = ?",
                (cleaned, session_id),
            )
            row = conn.execute(
                "SELECT * FROM agent_sessions WHERE id = ?", (session_id,)
            ).fetchone()
        if row is None:
            return None
        session = _row_to_session(row)
        if repo_path is not None:
            self.export_session_record(session_id, repo_path)
        return session

    def update_remote_url(
        self, session_id: int, remote_url: str, repo_path: Path | None = None
    ) -> AgentSession | None:
        """Link or update a Claude Web / Antigravity Web remote-control URL on a session."""
        remote_url = web_url(remote_url) if remote_url else ""
        with self._connect() as conn:
            conn.execute(
                "UPDATE agent_sessions SET remote_url = ? WHERE id = ?",
                (remote_url, session_id),
            )
            row = conn.execute(
                "SELECT * FROM agent_sessions WHERE id = ?", (session_id,)
            ).fetchone()
        if row is None:
            return None
        session = _row_to_session(row)
        if repo_path is not None:
            self.export_session_record(session_id, repo_path)
            save_active_remote(
                repo_path=repo_path,
                provider=session.agent_name,
                url=remote_url,
                device_id=session.device_id or get_device_id(),
                model_name=session.model_name,
                session_uid=session.session_uid,
            )
        return session

    def update_pins(
        self,
        session_id: int,
        pinned_files: list[str],
        repo_path: Path | None = None,
    ) -> AgentSession | None:
        """Update pinned context files (e.g. main.tex, skills/ieee_conference.md) on a session."""
        cleaned = list(dict.fromkeys(f.strip() for f in pinned_files if f.strip()))
        outside = [f for f in cleaned if f.startswith("/") or ".." in f.split("/")]
        if outside:
            raise ValueError(f"Pinned files must be paths inside the paper: {outside}")
        with self._connect() as conn:
            conn.execute(
                "UPDATE agent_sessions SET pinned_files_json = ? WHERE id = ?",
                (json.dumps(cleaned), session_id),
            )
            row = conn.execute(
                "SELECT * FROM agent_sessions WHERE id = ?", (session_id,)
            ).fetchone()
        if row is None:
            return None
        session = _row_to_session(row)
        if repo_path is not None:
            self.export_session_record(session_id, repo_path)
        return session

    def compact_session(
        self,
        session_id: int,
        summary: str | None = None,
        key_decisions: list[str] | None = None,
        open_tasks: list[str] | None = None,
        pinned_files: list[str] | None = None,
        repo_path: Path | None = None,
    ) -> dict[str, Any] | None:
        """Claude-style /compact: store Living Context Summary and insert a compaction divider."""
        detail = self.get_session_detail(session_id)
        if detail is None:
            return None
        s = detail["session"]
        prev_msgs = [m for m in detail["messages"] if m["role"] != "compaction"]
        if summary and summary.strip():
            final_summary = summary.strip()
        else:
            # Auto-synthesize concise summary from session intent + recent turns
            parts = [p for p in [s.get("user_intent"), s.get("agent_response_summary")] if p]
            for m in prev_msgs[-5:]:
                parts.append(f"{m['role']}: {m['content'][:140]}")
            final_summary = "\n".join(f"- {p}" for p in parts) or "Session compacted."

        if key_decisions:
            final_summary += "\n\nKey Decisions:\n" + "\n".join(f"- {d}" for d in key_decisions)

        new_count = int(s.get("compaction_count") or 0) + 1
        tasks_to_save = open_tasks if open_tasks is not None else (s.get("open_tasks") or [])
        pins_to_save = pinned_files if pinned_files is not None else (s.get("pinned_files") or [])

        with self._connect() as conn:
            conn.execute(
                """
                UPDATE agent_sessions
                SET context_summary = ?,
                    open_tasks_json = ?,
                    pinned_files_json = ?,
                    compaction_count = ?
                WHERE id = ?
                """,
                (
                    final_summary,
                    json.dumps(tasks_to_save),
                    json.dumps(pins_to_save),
                    new_count,
                    session_id,
                ),
            )
        self.add_message(
            session_id=session_id,
            role="compaction",
            content=final_summary,
            attachments=[],
            repo_path=repo_path,
        )
        return self.get_session_context(session_id)

    def get_session_context(self, session_id: int) -> dict[str, Any] | None:
        """Return Claude-style living session context: summary, pins, active turns & token meter."""
        detail = self.get_session_detail(session_id)
        if detail is None:
            return None
        s = detail["session"]
        all_msgs = detail["messages"]
        # Only messages after the latest compaction divider count toward active context window
        last_compact_idx = -1
        for idx, m in enumerate(all_msgs):
            if m["role"] == "compaction":
                last_compact_idx = idx
        active_msgs = all_msgs[last_compact_idx + 1 :] if last_compact_idx >= 0 else all_msgs

        # Estimate tokens (~4 chars per token)
        char_count = len(s.get("context_summary") or "") + len(s.get("user_intent") or "")
        for m in active_msgs:
            char_count += len(m.get("content") or "")
        estimated_tokens = max(250, char_count // 4)

        modified_files: list[str] = []
        for a in detail["actions"]:
            try:
                args = json.loads(a.get("arguments_json") or "{}")
            except json.JSONDecodeError:
                args = {}
            for key in ("rel_path", "figure_name", "path"):
                val = args.get(key)
                if isinstance(val, str) and val not in modified_files:
                    modified_files.append(val)

        return {
            "session": s,
            "context_summary": s.get("context_summary") or "",
            "pinned_files": s.get("pinned_files") or [],
            "open_tasks": s.get("open_tasks") or [],
            "modified_files": modified_files,
            "compaction_count": int(s.get("compaction_count") or 0),
            "estimated_tokens": estimated_tokens,
            "context_limit": 200000,
            "active_messages": active_msgs,
            "total_messages": len(all_msgs),
        }

    def build_handoff_context(self, session_id: int) -> str | None:
        """Build a concise cross-device handoff prompt to resume a session on another machine."""
        ctx = self.get_session_context(session_id)
        if ctx is None:
            return None
        s = ctx["session"]
        msgs = ctx["active_messages"][-6:]
        lines = [
            f"# LeafGit Session Handoff — {s['session_title']}",
            f"- Project: `{s['project']}` | Agent: `{s['agent_name']}`"
            + (f" ({s['model_name']})" if s.get("model_name") else ""),
            f"- Origin Device: `{s.get('device_id') or 'local'}` | UID: `{s.get('session_uid')}`",
        ]
        if s.get("commit_sha"):
            lines.append(f"- Last Commit: `{s['commit_sha']}`")
        if s.get("remote_url"):
            lines.append(f"- Remote Control URL: {s['remote_url']}")
        if ctx["context_summary"]:
            lines.append(f"\n## Living Context Summary\n{ctx['context_summary']}")
        if ctx["pinned_files"]:
            lines.append("\n## Pinned Files\n" + ", ".join(f"`{f}`" for f in ctx["pinned_files"]))
        if s.get("user_intent"):
            lines.append(f"\n## Initial Goal\n{s['user_intent']}")
        if s.get("agent_response_summary"):
            lines.append(f"\n## Progress Summary\n{s['agent_response_summary']}")
        if msgs:
            lines.append("\n## Recent Conversation Turns")
            for m in msgs:
                att_str = " ".join(
                    f"@{a['rel_path']}" for a in (m.get("attachments") or []) if a.get("rel_path")
                )
                suffix = f" [Attachments: {att_str}]" if att_str else ""
                lines.append(f"- **{m['role']}**: {m['content']}{suffix}")
        lines.append("\nPlease continue seamlessly from this state without repeating prior work.")
        return "\n".join(lines)

    def get_session_detail(self, session_id: int) -> dict[str, Any] | None:
        """Return a session, its multimodal messages, and all linked MCP tool actions."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM agent_sessions WHERE id = ?", (session_id,)
            ).fetchone()
            if row is None:
                return None
            action_rows = conn.execute(
                "SELECT * FROM agent_tool_actions WHERE session_id = ? ORDER BY id ASC",
                (session_id,),
            ).fetchall()
            msg_rows = conn.execute(
                "SELECT * FROM agent_messages WHERE session_id = ? ORDER BY id ASC",
                (session_id,),
            ).fetchall()
        session = _row_to_session(row)
        actions = [
            AgentToolAction(**{**dict(a), "success": bool(a["success"])}).model_dump()
            for a in action_rows
        ]
        messages = [
            AgentMessage(
                id=int(m["id"]),
                session_id=int(m["session_id"]),
                role=str(m["role"]),
                content=str(m["content"]),
                attachments=json.loads(m["attachments_json"] or "[]"),
                created_at=str(m["created_at"]),
                provider=str(m["provider"] or ""),
                model_name=str(m["model_name"] or ""),
            ).model_dump()
            for m in msg_rows
        ]
        return {"session": session.model_dump(), "actions": actions, "messages": messages}

    def list_actions(
        self,
        project: str | None = None,
        agent_source: str | None = None,
        limit: int = 50,
    ) -> list[AgentToolAction]:
        """List recent MCP tool executions across agents."""
        clauses: list[str] = []
        params: list[Any] = []
        if project:
            clauses.append("project = ?")
            params.append(project)
        if agent_source:
            clauses.append("agent_source = ?")
            params.append(agent_source)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM agent_tool_actions {where} ORDER BY id DESC LIMIT ?",
                params,
            ).fetchall()
        return [AgentToolAction(**{**dict(r), "success": bool(r["success"])}) for r in rows]


def web_url(url: str) -> str:
    """`url` stripped, if it is a web address; anything else (javascript:, file:) is refused."""
    clean = url.strip()
    if not re.match(r"https?://[^\s]+$", clean, re.IGNORECASE):
        raise ValueError(f"Not an http(s) URL: {url!r}")
    return clean


def _synced_url(url: object) -> str | None:
    """A URL read from the repository, or None when it is not a web address."""
    try:
        return web_url(str(url)) if url else None
    except ValueError:
        return None


@one_writer(lambda repo_path, *_a, **_k: repo_path)
def save_active_remote(
    repo_path: Path,
    provider: str,
    url: str,
    device_id: str | None = None,
    model_name: str | None = None,
    session_uid: str | None = None,
) -> dict[str, Any]:
    """Persist latest live /remote-control URL into .paper_materials/agent_sessions/."""
    url = web_url(url)
    sessions_dir = repo_path.resolve() / ".paper_materials" / "agent_sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    path = sessions_dir / "active_remotes.json"
    remotes = load_active_remotes(repo_path)
    entry = {
        "provider": provider,
        "url": url,
        "device_id": device_id or get_device_id(),
        "model_name": model_name,
        "session_uid": session_uid,
        "updated_at": datetime.now(UTC).isoformat(),
    }
    remotes[provider] = entry
    atomic_write_text(path, json.dumps(remotes, indent=2) + "\n")
    return entry


def load_active_remotes(repo_path: Path) -> dict[str, dict[str, Any]]:
    """Load active /remote-control URLs published by Home PC or other devices."""
    path = repo_path.resolve() / ".paper_materials" / "agent_sessions" / "active_remotes.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {}
        # The file comes with the repository: keep only entries that are safe to render.
        return {
            name: entry
            for name, entry in data.items()
            if isinstance(entry, dict) and _synced_url(entry.get("url"))
        }
    except (json.JSONDecodeError, OSError):
        return {}
