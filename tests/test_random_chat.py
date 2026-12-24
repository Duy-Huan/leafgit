"""Random use of the message queue in several chats: every message runs once or still waits.

Longer: STRESS_ROUNDS=40 (seeds).
"""

from __future__ import annotations

import os
import random
import threading
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit import agent_runner
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app

SEEDS = int(os.environ.get("STRESS_ROUNDS", "3"))


class Agents:
    """Every turn takes a moment, and one more to end after Stop."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.busy: Counter[str] = Counter()
        self.lock = threading.Lock()

    def __call__(self, provider: str, prompt: str, cwd: Path, **more: Any) -> str:
        chat = str(more.get("session_uid"))
        with self.lock:
            self.asked.append(prompt)
            self.busy[chat] += 1
            assert self.busy[chat] == 1, "two turns of one chat at once"
        try:
            for _ in range(8):
                if more["cancel_event"].is_set():
                    time.sleep(0.03)
                    return "partial\n\n_(stopped)_"
                time.sleep(0.005)
            return "done"
        finally:
            with self.lock:
                self.busy[chat] -= 1


def wait(cond: Callable[[], bool], what: str) -> None:
    end = time.monotonic() + 30
    while not cond():
        assert time.monotonic() < end, f"timed out: {what}"
        time.sleep(0.02)


@pytest.mark.parametrize("seed", range(SEEDS))
def test_every_message_runs_once_or_still_waits(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    import leafgit.web.chat_terminal_routes as terminal

    agents = Agents()
    monkeypatch.setattr(agent_runner, "run_agent", agents)
    monkeypatch.setattr(terminal, "holds_session", lambda *_a, **_k: "")
    ProjectRegistry(config_dir).add_project("paper", sample_git_repo, "local_only")
    accepted: list[str] = []
    chats: list[tuple[int, str]] = []

    def use(api: TestClient, who: int) -> None:
        """One tab: what it sends, it sends to any chat; the others do the same meanwhile."""
        rng = random.Random(f"{seed}-{who}-{len(accepted)}")
        for n in range(12):
            sid, provider = rng.choice(chats)
            queue = f"/api/agent/sessions/{sid}/queue"
            match rng.choice(["queue", "queue", "queue", "steer", "stop", "move", "wait"]):
                case "queue":
                    text = f"m{who}-{n}-{rng.random()}"
                    answer = api.post(queue, json={"prompt": text, "provider": provider})
                    assert answer.status_code == 201, answer.text
                    accepted.append(text)
                case "stop":
                    api.post(f"/api/agent/sessions/{sid}/stop")
                case "wait":
                    time.sleep(0.05)
                case what:
                    waiting = api.get(queue).json()["queue"]
                    if waiting:
                        url = f"{queue}/{rng.choice(waiting)['id']}"
                        if what == "steer":
                            assert api.post(f"{url}/steer").status_code in (200, 404)
                        else:
                            moved = api.patch(url, json={"position": 0})
                            assert moved.status_code in (200, 404)

    for part in range(2):  # the second part on a server that was started again
        with TestClient(create_app(config_dir=config_dir)) as api:
            for provider in ("codex", "agy") if not part else ():
                body = {"agent_name": provider, "session_title": "Q", "user_intent": ""}
                body["agent_response_summary"] = ""
                chats.append((api.post("/api/agent/sessions", json=body).json()["id"], provider))
            with ThreadPoolExecutor(3) as tabs:
                list(tabs.map(lambda who, api=api: use(api, who), range(part * 3, part * 3 + 3)))
            for sid, _ in chats:
                queue = f"/api/agent/sessions/{sid}/queue"
                wait(lambda queue=queue: not api.get(queue).json()["running"], "the last turn")
            left = [
                item["prompt"]
                for sid, _ in chats
                for item in api.get(f"/api/agent/sessions/{sid}/queue").json()["queue"]
            ]
            assert Counter(agents.asked) + Counter(left) == Counter(accepted)
