#!/usr/bin/env python3
"""LeafGit Pillar 8 — Stress, Concurrency, Chaos & Resource Soak QA (`S01`–`S07`).

Runs against a real `lgit` binary (installed `/usr/bin/lgit` locally or `lgit` in CI) in an
isolated temporary sandbox (`LEAFGIT_CONFIG_DIR` in `/tmp`) so user data is never touched.

Scenarios:
  S01  HTTP & SQLite Concurrency Storm (32 threads, 500 mixed read/write requests)
  S02  WebSocket Fan-Out Storm (20 concurrent /ws/events clients + 30 rapid broadcasts)
  S03  AI Chat Rapid Send / Stop / Zombie-Process Storm (10 runs + mid-flight SIGTERM/SIGKILL)
  S04  PTY & CLI Terminal Spawn/Worktree-Env/Kill Churn (10 PTYs + LEAFGIT_WORKTREE_ID check)
  S05  Large-Scale 200-File LaTeX Paper + Dual-PDF Revise + Advisor ZIP Stress
  S06  Project Lifecycle & Chaos Recovery (import, remove, re-attach, trash, missing-dir recovery)
  S07  Resource Soak Gate (RSS memory growth & open file descriptor leak check)
"""

from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


def _proc_rss_mib(pid: int) -> float:
    status_path = Path(f"/proc/{pid}/status")
    if not status_path.is_file():
        return 0.0
    for line in status_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("VmRSS:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return int(parts[1]) / 1024.0
    return 0.0


def _proc_fd_count(pid: int) -> int:
    fd_dir = Path(f"/proc/{pid}/fd")
    if not fd_dir.is_dir():
        return 0
    try:
        return len(os.listdir(fd_dir))
    except OSError:
        return 0


class StressRunner:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.results: list[dict[str, Any]] = []

    def record(self, code: str, title: str, passed: bool, detail: str) -> None:
        tag = "PASS" if passed else "FAIL"
        print(f"[{tag}] [{code}] {title} — {detail}", flush=True)
        self.results.append({"code": code, "title": title, "passed": passed, "detail": detail})

    def http(
        self,
        path: str,
        *,
        method: str = "GET",
        body: Any | None = None,
        timeout: float = 20.0,
    ) -> tuple[int, Any, float]:
        t0 = time.monotonic()
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Origin": self.base_url}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            f"{self.base_url}{path}", method=method, data=data, headers=headers
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                dt = (time.monotonic() - t0) * 1000.0
                ctype = resp.headers.get("Content-Type", "")
                if "application/json" in ctype:
                    return resp.status, json.loads(raw.decode("utf-8")), dt
                return resp.status, raw, dt
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            dt = (time.monotonic() - t0) * 1000.0
            try:
                parsed: Any = json.loads(raw.decode("utf-8"))
            except ValueError:
                parsed = raw.decode("utf-8", errors="replace")
            return exc.code, parsed, dt


def _install_fake_all_clis(bin_dir: Path, marker: str) -> None:
    """Install deterministic stubs for claude (slow stop test), agy, codex, and gemini."""
    claude = bin_dir / "claude"
    lines = [
        "#!/usr/bin/env python3",
        "import json, subprocess, sys, time",
        'if "-p" not in sys.argv:',
        '    print("2.1.0 (Claude Code)", flush=True); sys.exit(0)',
        f'child = subprocess.Popen(["sleep", "60"], env={{"LGIT_STRESS_MARKER": "{marker}"}})',
        "def emit(kind, key, val):",
        '    ev = {"type": "stream_event", "event": {"type": "content_block_delta",',
        '          "delta": {"type": kind, key: val}}}',
        "    print(json.dumps(ev), flush=True)",
        'emit("thinking_delta", "thinking", "Stress thinking step... ")',
        'emit("text_delta", "text", "Partial stress reply ")',
        "try:",
        "    for i in range(40):",
        "        time.sleep(0.25)",
        '        emit("thinking_delta", "thinking", f"tick-{i} ")',
        "finally:",
        "    child.terminate()",
    ]
    claude.write_text("\n".join(lines) + "\n", encoding="utf-8")
    claude.chmod(0o755)

    agy = bin_dir / "agy"
    agy_lines = [
        "#!/usr/bin/env python3",
        "import json, sys",
        'if "-p" not in sys.argv:',
        '    print("1.5.32", flush=True); sys.exit(0)',
        'model = sys.argv[sys.argv.index("--model") + 1] if "--model" in sys.argv else ""',
        'if model == "claude-sonnet-5-5-medium":',
        '    err = {"short_error": "RESOURCE_EXHAUSTED (code 429): Third-party quota reached."}',
        '    print(f"AGY_ERROR: {json.dumps(err)}", file=sys.stderr, flush=True)',
        "    sys.exit(3)",
        'cid = "stress-agy-conv-1"',
        'print(json.dumps({"event": "init", "conversation_id": cid}), flush=True)',
        'print(json.dumps({"event": "result", "result": {"conversation_id": cid,',
        '      "status": "SUCCESS", "response": f"agy-ok:{model}"}}), flush=True)',
    ]
    agy.write_text("\n".join(agy_lines) + "\n", encoding="utf-8")
    agy.chmod(0o755)

    codex = bin_dir / "codex"
    codex_lines = [
        "#!/usr/bin/env python3",
        "import json, sys",
        'if "exec" not in sys.argv:',
        '    print("0.172.0", flush=True); sys.exit(0)',
        'model = sys.argv[sys.argv.index("--model") + 1] if "--model" in sys.argv else ""',
        'print(json.dumps({"type": "thread.started", "thread_id": "stress-cx-1"}), flush=True)',
        'print(json.dumps({"type": "item.completed", "item": {"id": "m1",',
        '      "type": "agent_message", "text": f"codex-ok:{model}"}}), flush=True)',
    ]
    codex.write_text("\n".join(codex_lines) + "\n", encoding="utf-8")
    codex.chmod(0o755)

    gemini = bin_dir / "gemini"
    gem_lines = [
        "#!/usr/bin/env python3",
        "import json, sys",
        'if "-p" not in sys.argv:',
        '    print("0.30.0", flush=True); sys.exit(0)',
        'model = sys.argv[sys.argv.index("--model") + 1] if "--model" in sys.argv else ""',
        'print(json.dumps({"session_id": "stress-gm-1", "response": f"gemini-ok:{model}"}))',
    ]
    gemini.write_text("\n".join(gem_lines) + "\n", encoding="utf-8")
    gemini.chmod(0o755)


def _count_marker_processes(marker: str) -> int:
    count = 0
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            environ = (entry / "environ").read_bytes()
            if marker.encode("utf-8") in environ:
                stat = (entry / "stat").read_text(encoding="utf-8", errors="replace")
                if ") Z " not in stat:
                    count += 1
        except OSError:
            continue
    return count


async def _run_ws_fanout(ws_url: str, qa: StressRunner, n_clients: int = 20) -> dict[str, Any]:
    import websockets

    received = [0] * n_clients
    errors: list[str] = []
    ready = asyncio.Event()
    connected = 0

    async def client_task(idx: int) -> None:
        nonlocal connected
        try:
            async with websockets.connect(
                ws_url,
                additional_headers={"Origin": qa.base_url},
                open_timeout=10,
            ) as ws:
                connected += 1
                if connected >= n_clients:
                    ready.set()
                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline and received[idx] < 5:
                    try:
                        await asyncio.wait_for(ws.recv(), timeout=1.0)
                        received[idx] += 1
                    except TimeoutError:
                        continue
        except Exception as exc:
            errors.append(f"c{idx}:{exc}")

    tasks = [asyncio.create_task(client_task(i)) for i in range(n_clients)]
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(ready.wait(), timeout=10.0)

    def _burst() -> int:
        ok = 0
        for i in range(30):
            code, _, _ = qa.http(
                "/api/remote-sync/dispatch",
                method="POST",
                body={
                    "provider": "claude",
                    "prompt": f"ws-storm-{i}",
                    "run": False,
                    "session_uid": f"wsstorm{i:04d}",
                },
            )
            if code in (200, 201):
                ok += 1
        return ok

    sent = await asyncio.to_thread(_burst)
    await asyncio.gather(*tasks)
    return {
        "connected": connected,
        "sent": sent,
        "min_recv": min(received) if received else 0,
        "errors": errors[:5],
    }


async def _verify_pty_env_ws(ws_pty_url: str, origin: str, expected: str) -> str:
    import websockets

    chunks: list[str] = []
    async with websockets.connect(
        ws_pty_url, additional_headers={"Origin": origin}, open_timeout=10
    ) as ws:
        await ws.send(json.dumps({"type": "resize", "cols": 120, "rows": 32}))
        await asyncio.sleep(0.35)
        await ws.send("echo WT_ENV=$LEAFGIT_WORKTREE_ID\r")
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            try:
                msg = await asyncio.wait_for(ws.recv(), timeout=0.5)
                chunks.append(msg)
                if expected in "".join(chunks):
                    break
            except TimeoutError:
                continue
    return "".join(chunks)


def main() -> int:
    parser = argparse.ArgumentParser(description="LeafGit Pillar 8 Stress & Soak QA")
    parser.add_argument("--lgit-bin", default="", help="Path to lgit binary (default: auto)")
    parser.add_argument("--expected-version", default="", help="Expected LeafGit version")
    parser.add_argument("--port", type=int, default=18965, help="Local port for test server")
    parser.add_argument("--report-json", default="", help="Optional JSON report path")
    args = parser.parse_args()

    lgit_bin = args.lgit_bin or (
        "/usr/bin/lgit" if Path("/usr/bin/lgit").is_file() else (shutil.which("lgit") or "lgit")
    )
    tmp = Path(tempfile.mkdtemp(prefix="lgit-stress-qa-"))
    cfg = tmp / "cfg"
    papers = tmp / "papers"
    fake_bin = tmp / "fake_bin"
    papers.mkdir(parents=True)
    fake_bin.mkdir(parents=True)
    marker = f"lgit_stress_{os.getpid()}"
    _install_fake_all_clis(fake_bin, marker)

    env = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
        "BROWSER": "true",
        "LEAFGIT_CONFIG_DIR": str(cfg),
        "GIT_AUTHOR_NAME": "LeafGit Stress QA",
        "GIT_AUTHOR_EMAIL": "stress@leafgit.local",
        "GIT_COMMITTER_NAME": "LeafGit Stress QA",
        "GIT_COMMITTER_EMAIL": "stress@leafgit.local",
    }

    srv: subprocess.Popen[bytes] | None = None
    qa = StressRunner(f"http://127.0.0.1:{args.port}")
    try:
        subprocess.run(
            [
                lgit_bin,
                "new",
                "stress-paper",
                "--template",
                "article",
                "--parent",
                str(papers),
                "--no-memory",
            ],
            env=env,
            check=True,
            capture_output=True,
        )
        srv = subprocess.Popen(
            [lgit_bin, "ui", "--host", "127.0.0.1", "--port", str(args.port)],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        # Wait for server readiness
        version = ""
        for _ in range(80):
            try:
                code, info, _ = qa.http("/api/system/info", timeout=3.0)
                if code == 200 and isinstance(info, dict):
                    version = str(info.get("leafgit") or "")
                    break
            except Exception:
                time.sleep(0.25)
        if not version:
            raise RuntimeError("LeafGit server failed to start for stress QA")
        if args.expected_version and version != args.expected_version:
            raise RuntimeError(f"Expected version {args.expected_version}, got {version}")

        # Warm up and capture baseline RSS & FD count
        qa.http("/api/projects")
        qa.http("/api/files")
        base_rss = _proc_rss_mib(srv.pid)
        base_fds = _proc_fd_count(srv.pid)

        # ── S01: HTTP & SQLite Concurrency Storm (32 threads, 500 requests) ──
        _, seed_sess, _ = qa.http(
            "/api/agent/sessions",
            method="POST",
            body={
                "agent_name": "claude",
                "session_title": "S01 Seed",
                "user_intent": "",
                "agent_response_summary": "",
            },
        )
        seed_sid = seed_sess["id"]
        latencies: list[float] = []
        s01_errors: list[str] = []

        def _s01_op(idx: int) -> None:
            mod = idx % 8
            try:
                if mod == 0:
                    code, data, dt = qa.http("/api/system/info")
                elif mod == 1:
                    code, data, dt = qa.http("/api/projects")
                elif mod == 2:
                    code, data, dt = qa.http("/api/files")
                elif mod == 3:
                    code, data, dt = qa.http("/api/worktrees")
                elif mod == 4:
                    code, data, dt = qa.http("/api/submissions")
                elif mod == 5:
                    code, data, dt = qa.http("/api/agent/sessions")
                elif mod == 6:
                    code, data, dt = qa.http(
                        f"/api/agent/sessions/{seed_sid}/messages",
                        method="POST",
                        body={"role": "user", "content": f"storm-msg-{idx}"},
                    )
                else:
                    code, data, dt = qa.http(
                        "/api/agent/sessions",
                        method="POST",
                        body={
                            "agent_name": "claude",
                            "session_title": f"Storm {idx}",
                            "user_intent": "",
                            "agent_response_summary": "",
                        },
                    )
                latencies.append(dt)
                if code >= 500 or "database is locked" in str(data).lower():
                    s01_errors.append(f"op{idx}:http={code}:{str(data)[:80]}")
            except Exception as exc:
                s01_errors.append(f"op{idx}:exc={exc}")

        with concurrent.futures.ThreadPoolExecutor(max_workers=32) as pool:
            list(pool.map(_s01_op, range(500)))
        latencies.sort()
        p95 = latencies[int(len(latencies) * 0.95)] if latencies else 9999.0
        qa.record(
            "S01",
            "HTTP & SQLite Concurrency Storm (32 threads, 500 mixed R/W)",
            len(s01_errors) == 0 and len(latencies) == 500 and p95 < 1500.0,
            f"ok={len(latencies)}/500, errors={len(s01_errors)}, p95={p95:.1f}ms {s01_errors[:3]}",
        )

        # ── S02: WebSocket Fan-Out Storm (20 concurrent clients, 30 bursts) ──
        ws_res = asyncio.run(_run_ws_fanout(f"ws://127.0.0.1:{args.port}/ws/events", qa, 20))
        qa.record(
            "S02",
            "WebSocket Fan-Out Storm (20 concurrent /ws/events clients)",
            ws_res["connected"] == 20
            and ws_res["sent"] == 30
            and ws_res["min_recv"] >= 5
            and not ws_res["errors"],
            f"connected={ws_res['connected']}/20, sent={ws_res['sent']}, "
            f"min_recv={ws_res['min_recv']}, errs={ws_res['errors']}",
        )

        # ── S03: AI Chat Rapid Send / Stop / Zombie-Process Storm (10 runs) ──
        stopped_ok = 0
        for i in range(10):
            _, s_obj, _ = qa.http(
                "/api/agent/sessions",
                method="POST",
                body={
                    "agent_name": "claude",
                    "session_title": f"StopStorm {i}",
                    "user_intent": "",
                    "agent_response_summary": "",
                },
            )
            sid = s_obj["id"]
            qa.http(
                f"/api/agent/sessions/{sid}/messages",
                method="POST",
                body={"role": "user", "content": f"think {i}"},
            )
            qa.http(
                "/api/remote-sync/dispatch",
                method="POST",
                body={
                    "provider": "claude",
                    "session_uid": s_obj["session_uid"],
                    "prompt": f"think {i}",
                    "run": True,
                    "session_id": sid,
                    "worktree_id": "main",
                },
            )
            # Wait briefly for process start, then fire Stop
            for _ in range(40):
                _, st_res, _ = qa.http(f"/api/agent/sessions/{sid}/stop", method="POST")
                if isinstance(st_res, dict) and st_res.get("stopped"):
                    break
                time.sleep(0.05)
            # Wait for assistant _(stopped)_ reply to persist
            for _ in range(80):
                _, detail, _ = qa.http(f"/api/agent/sessions/{sid}")
                msgs = detail.get("messages", []) if isinstance(detail, dict) else []
                if len(msgs) >= 2 and msgs[-1]["role"] == "assistant":
                    if "_(stopped)_" in msgs[-1]["content"]:
                        stopped_ok += 1
                    break
                time.sleep(0.05)
        time.sleep(0.5)
        leaked_procs = _count_marker_processes(marker)
        qa.record(
            "S03",
            "AI Chat Rapid Send/Stop/Interrupt Storm (10 runs, 0 zombie grandchildren)",
            stopped_ok == 10 and leaked_procs == 0,
            f"stopped_ok={stopped_ok}/10, leaked_grandchildren={leaked_procs}",
        )

        # ── S04: PTY & CLI Terminal Spawn / LEAFGIT_WORKTREE_ID / Kill Churn ──
        _, wt_create, _ = qa.http(
            "/api/worktrees", method="POST", body={"name": "stress-wt", "base_branch": "main"}
        )
        stress_wid = wt_create["worktree"]["worktree_id"]
        pty_ok = 0
        wt_env_verified = False
        for i in range(10):
            tid = f"stress_pty_{i}"
            code, launched, _ = qa.http(
                "/api/chat-terminal/launch",
                method="POST",
                body={"provider": "sh", "worktree_id": stress_wid, "session_id": tid},
            )
            if code == 200 and launched.get("worktree_id") == stress_wid:
                if i == 0:
                    pty_out = asyncio.run(
                        _verify_pty_env_ws(
                            f"ws://127.0.0.1:{args.port}/ws/pty?cmd=sh&session_id={tid}&worktree_id={stress_wid}",
                            qa.base_url,
                            f"WT_ENV={stress_wid}",
                        )
                    )
                    wt_env_verified = f"WT_ENV={stress_wid}" in pty_out
                d_code, _, _ = qa.http(f"/api/pty/sessions/{tid}", method="DELETE")
                if d_code == 200:
                    pty_ok += 1
        _, rem_ptys, _ = qa.http("/api/pty/sessions")
        leftover_ptys = [
            s
            for s in (rem_ptys.get("sessions", []) if isinstance(rem_ptys, dict) else [])
            if str(s.get("session_id", "")).startswith("stress_pty_")
        ]
        qa.record(
            "S04",
            "PTY & CLI Terminal Spawn/Worktree-Env/Kill Churn (10 cycles)",
            pty_ok == 10 and wt_env_verified and len(leftover_ptys) == 0,
            f"cycles={pty_ok}/10, wt_env_ok={wt_env_verified}, leftover={len(leftover_ptys)}",
        )

        # ── S05: Large-Scale 200-File LaTeX Paper + Dual-PDF Revise + Advisor ZIP ──
        qa.http("/api/worktrees/main/activate", method="POST")
        paper_dir = papers / "stress-paper"
        sec_dir = paper_dir / "sections"
        fig_dir = paper_dir / "figures"
        sec_dir.mkdir(exist_ok=True)
        fig_dir.mkdir(exist_ok=True)
        for i in range(150):
            (sec_dir / f"sec_{i:03d}.tex").write_text(
                f"\\subsection{{Section {i}}}\nStress content for section {i} \\cite{{ref{i}}}.\n",
                encoding="utf-8",
            )
        for i in range(20):
            (fig_dir / f"fig_{i:02d}.txt").write_text(f"placeholder {i}\n", encoding="utf-8")
        bib_entries = [
            f"@article{{ref{i}, author={{A{i}}}, title={{P{i}}}, journal={{J}}, year={{2026}}}}"
            for i in range(200)
        ]
        (paper_dir / "refs.bib").write_text("\n".join(bib_entries) + "\n", encoding="utf-8")
        inputs = "\n".join(f"\\input{{sections/sec_{i:03d}}}" for i in range(15))
        (paper_dir / "main.tex").write_text(
            "\\documentclass{article}\n\\begin{document}\n\\section{Stress Thesis}\n"
            f"{inputs}\n\\end{{document}}\n",
            encoding="utf-8",
        )
        f_code, f_data, f_ms = qa.http("/api/files")
        n_files = len(f_data.get("files", [])) if isinstance(f_data, dict) else 0
        c_code, c_data, _ = qa.http("/api/compile", method="POST", body={}, timeout=60.0)
        sub_code, _, _ = qa.http(
            "/api/submissions/submit",
            method="POST",
            body={"venue": "StressConf", "round": 1, "version_label": "v1.0", "auto_commit": True},
        )
        (paper_dir / "main.tex").write_text(
            "\\documentclass{article}\n\\begin{document}\n\\section{Stress Thesis Revised}\n"
            f"{inputs}\nAdded revision paragraph.\n\\end{{document}}\n",
            encoding="utf-8",
        )
        rev_code, _, _ = qa.http(
            "/api/submissions/revise-mode", method="PATCH", body={"enabled": True}
        )
        rc_code, _, _ = qa.http(
            "/api/compile", method="POST", body={"mode": "revise"}, timeout=60.0
        )
        pdf_code, pdf_bytes, _ = qa.http("/api/pdf?mode=revise")
        adv_code, _, _ = qa.http("/api/reviews/advisor-pack", method="POST", body={})
        zip_code, zip_bytes, _ = qa.http("/api/reviews/advisor-pack-zip")
        qa.record(
            "S05",
            "Large-Scale 200-File LaTeX Paper + Dual-PDF Revise + Advisor ZIP",
            f_code == 200
            and n_files >= 170
            and f_ms < 2000.0
            and c_code == 200
            and sub_code in (200, 201)
            and rev_code == 200
            and rc_code == 200
            and pdf_code == 200
            and isinstance(pdf_bytes, bytes)
            and pdf_bytes.startswith(b"%PDF-")
            and adv_code == 200
            and zip_code == 200
            and isinstance(zip_bytes, bytes)
            and zip_bytes.startswith(b"PK"),
            f"files={n_files}({f_ms:.0f}ms), compile={c_code}, revise={rc_code}, "
            f"pdf={len(pdf_bytes) if isinstance(pdf_bytes, bytes) else 0}B, zip={zip_code}",
        )

        # ── S06: Project Lifecycle & Chaos Recovery ──
        plain = tmp / "chaos-plain"
        plain.mkdir()
        (plain / "main.tex").write_text(
            "\\documentclass{article}\n\\begin{document}Chaos\\end{document}\n", encoding="utf-8"
        )
        i1, _, _ = qa.http(
            "/api/projects/import/local",
            method="POST",
            body={"path": str(plain), "project_name": "chaos-p", "init_git_if_missing": True},
        )
        rm1, _, _ = qa.http("/api/projects/chaos-p", method="DELETE")
        kept = (plain / "main.tex").is_file()
        i2, re_data, _ = qa.http(
            "/api/projects/import/local",
            method="POST",
            body={"path": str(plain), "project_name": "chaos-p"},
        )
        (plain / "dirty.tex").write_text("uncommitted\n", encoding="utf-8")
        dc_code, dc_data, _ = qa.http("/api/projects/chaos-p/delete-check")
        tr_code, _, _ = qa.http("/api/projects/chaos-p?mode=trash", method="DELETE")
        # Also test missing-dir recovery: create & import a folder, then delete it externally
        vanished = tmp / "vanished-paper"
        vanished.mkdir()
        (vanished / "main.tex").write_text("\\documentclass{article}\n", encoding="utf-8")
        qa.http(
            "/api/projects/import/local",
            method="POST",
            body={
                "path": str(vanished),
                "project_name": "vanished-p",
                "init_git_if_missing": True,
            },
        )
        shutil.rmtree(vanished)
        # Switch back to stress-paper and verify server stays 100% healthy
        qa.http("/api/projects/stress-paper/activate", method="POST")
        p_code, _, _ = qa.http("/api/projects")
        s_code, _, _ = qa.http("/api/system/info")
        dirty_cnt = dc_data.get("dirty_files_count") if isinstance(dc_data, dict) else -1
        qa.record(
            "S06",
            "Project Lifecycle & Chaos Recovery (import/remove/re-attach/trash/vanished-dir)",
            i1 == 201
            and rm1 == 200
            and kept
            and i2 == 201
            and bool(isinstance(re_data, dict) and re_data.get("reattached"))
            and dc_code == 200
            and isinstance(dc_data, dict)
            and dc_data.get("dirty_files_count", 0) >= 1
            and tr_code == 200
            and not plain.exists()
            and p_code == 200
            and s_code == 200,
            f"imp={i1}, rm={rm1}, kept={kept}, re={i2}, dirty={dirty_cnt}, "
            f"trash={tr_code}, recovery={p_code}/{s_code}",
        )

        # ── S08: Multi-Turn Model-Switch, Exit-3 Recovery & CLI Smoke Stress ──
        _, mt_sess, _ = qa.http(
            "/api/agent/sessions",
            method="POST",
            body={
                "agent_name": "agy",
                "model_name": "claude-sonnet-5-5-medium",
                "session_title": "S08 Multi-Turn Switch",
                "user_intent": "",
                "agent_response_summary": "",
            },
        )
        mt_sid = mt_sess["id"]
        mt_uid = mt_sess["session_uid"]

        def _mt_turn(prov: str, model: str, want_len: int) -> dict[str, Any]:
            qa.http(
                "/api/remote-sync/dispatch",
                method="POST",
                body={
                    "provider": prov,
                    "session_uid": mt_uid,
                    "model_name": model,
                    "prompt": f"turn-{want_len}",
                    "run": True,
                    "session_id": mt_sid,
                    "effort": "medium",
                    "permission": "full",
                    "worktree_id": "main",
                },
            )
            detail: dict[str, Any] = {}
            for _ in range(80):
                _, detail, _ = qa.http(f"/api/agent/sessions/{mt_sid}")
                if isinstance(detail, dict) and len(detail.get("messages", [])) >= want_len:
                    break
                time.sleep(0.05)
            return detail

        d1 = _mt_turn("agy", "claude-sonnet-5-5-medium", 1)
        p_code, _, _ = qa.http(
            f"/api/agent/sessions/{mt_sid}/model",
            method="PATCH",
            body={"agent_name": "agy", "model_name": "gemini-4-neon-medium"},
        )
        d2 = _mt_turn("agy", "gemini-4-neon-medium", 2)
        d3 = _mt_turn("agy", "gemini-4-neon-medium", 3)
        d4 = _mt_turn("codex", "gpt-5.4", 4)
        d5 = _mt_turn("gemini", "gemini-2.5-pro", 5)
        cli_ver = subprocess.run(
            [lgit_bin, "--version"], env=env, capture_output=True, text=True, check=False
        )
        cli_ps = subprocess.run(
            [lgit_bin, "ps"], env=env, capture_output=True, text=True, check=False
        )
        cli_status = subprocess.run(
            [lgit_bin, "status"], env=env, capture_output=True, text=True, check=False
        )
        cli_share = subprocess.run(
            [lgit_bin, "serve", "share"], env=env, capture_output=True, text=True, check=False
        )
        t1_msg = str(d1["messages"][-1]["content"])
        t1_quota_err = "⚠️" in t1_msg and (
            "Quota limit reached" in t1_msg or "Third-party quota reached" in t1_msg
        )
        t_code, t_data, _ = qa.http(
            f"/api/agent/sessions/{mt_sid}/title",
            method="PATCH",
            body={"session_title": "S08 Renamed Session"},
        )
        s08_ok = (
            t1_quota_err
            and p_code == 200
            and t_code == 200
            and isinstance(t_data, dict)
            and t_data.get("session_title") == "S08 Renamed Session"
            and d2["session"]["model_name"] == "gemini-4-neon-medium"
            and d2["messages"][-1]["content"] == "agy-ok:gemini-4-neon-medium"
            and d3["messages"][-1]["content"] == "agy-ok:gemini-4-neon-medium"
            and d4["session"]["agent_name"] == "codex"
            and d4["messages"][-1]["content"] == "codex-ok:gpt-5.4"
            and d5["session"]["agent_name"] == "gemini"
            and d5["messages"][-1]["content"] == "gemini-ok:gemini-2.5-pro"
            and cli_ver.returncode == 0
            and cli_ps.returncode == 0
            and cli_status.returncode == 0
            and cli_share.returncode == 0
        )
        qa.record(
            "S08",
            "Multi-Turn Model-Switch, Post-Quota Recovery (agy/codex/gemini), Rename & CLI Stress",
            s08_ok,
            f"t1_quota={t1_quota_err}, patch={p_code}, rename={t_code}, "
            f"t2={d2['messages'][-1]['content']}, t3={d3['messages'][-1]['content']}, "
            f"t4={d4['messages'][-1]['content']}, t5={d5['messages'][-1]['content']}, "
            f"cli_rc={cli_ver.returncode}/{cli_ps.returncode}/{cli_status.returncode}/{cli_share.returncode}",
        )

        # ── S07: Resource Soak Gate (RSS Memory & Open FDs) ──
        time.sleep(2.0)
        end_rss = _proc_rss_mib(srv.pid)
        end_fds = _proc_fd_count(srv.pid)
        rss_delta = end_rss - base_rss
        fd_delta = end_fds - base_fds
        h_code, _, h_ms = qa.http("/api/projects")
        qa.record(
            "S07",
            "Resource Soak Gate (Memory RSS growth < 150 MiB, FD delta <= 25)",
            h_code == 200 and h_ms < 200.0 and rss_delta < 150.0 and fd_delta <= 25,
            f"rss={base_rss:.1f}->{end_rss:.1f} MiB (delta={rss_delta:+.1f}), "
            f"fds={base_fds}->{end_fds} (delta={fd_delta:+d}), health={h_ms:.1f}ms",
        )
    finally:
        if srv is not None and srv.poll() is None:
            try:
                os.killpg(srv.pid, signal.SIGTERM)
                srv.wait(timeout=5)
            except Exception:
                pass
        shutil.rmtree(tmp, ignore_errors=True)

    passed = sum(1 for r in qa.results if r["passed"])
    total = len(qa.results)
    verdict = "CERTIFIED" if passed == total and total == 8 else "BLOCKED"
    print(
        f"\n=== STRESS QA SUMMARY: {passed} PASSED, {total - passed} FAILED ({total}) "
        f"| VERDICT: {verdict} ==="
    )
    if args.report_json:
        out_p = Path(args.report_json)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(
            json.dumps(
                {"passed": passed, "total": total, "verdict": verdict, "results": qa.results},
                indent=2,
            ),
            encoding="utf-8",
        )
    return 0 if verdict == "CERTIFIED" else 1


if __name__ == "__main__":
    sys.exit(main())
