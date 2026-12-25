"""Random syncs under trouble: odd names, Windows line ends, renames, an author who goes on
writing, and a process that dies at any step. Nothing from either side may disappear.

Builds on the model of `test_sync_sequences.py`: every edit writes a token that nothing else holds.
Longer: STRESS_ROUNDS=60 (seeds).
"""

from __future__ import annotations

import os
import pickle
import subprocess
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest
import test_sync_sequences
from test_sync_sequences import FakeOverleaf, Sequence, _insert, _tokens, _tree, _write

from leafgit.event_bus import EventBus
from leafgit.overleaf_wrapper import OverleafClient, OverleafError
from leafgit.sync_engine import SyncEngine

SEEDS = int(os.environ.get("STRESS_ROUNDS", "8"))
NAMES = [
    "main.tex",
    "refs.bib",
    "sections/a.tex",
    "sections/kết quả.tex",
    unicodedata.normalize("NFD", "sections/đề cương.tex"),
    "sections/it's [b] #1 100%.tex",
    "images/fig.png",
    "images/hình một.png",
]


class Overleaf(FakeOverleaf):
    """Calls `step` before and after everything, and keeps its files on disk for a fork."""

    step: Callable[[], None] = staticmethod(lambda: None)
    store: Path

    def around(self, call: Callable[..., Any], *args: Any, **more: Any) -> Any:
        self.step()
        done = call(*args, **more)
        self.store.write_bytes(pickle.dumps(self.files))
        self.step()
        return done

    def pull(self, *args: Any, **more: Any) -> list[str]:
        return cast(list[str], self.around(super().pull, *args, **more))

    def push(self, *args: Any, **more: Any) -> list[str]:
        return cast(list[str], self.around(super().push, *args, **more))

    def _run(self, args: list[str]) -> str:
        return cast(str, self.around(super()._run, args))


class Trouble(Sequence):
    def __init__(self, repo: Path, config_dir: Path, seed: int) -> None:
        super().__init__(repo, config_dir, seed)
        self.config_dir = config_dir
        self.server = Overleaf(self.remote.files)
        self.server.store = config_dir / "overleaf.pickle"
        self.remote = self.server
        self.start()

    def start(self) -> None:
        client, bus = cast(OverleafClient, self.server), EventBus(config_dir=self.config_dir)
        self.engine = SyncEngine(self.repo, "ol_123", "p", client, bus)

    def rename(self, side: str) -> None:
        mine = _tree(self.repo) if side == "local" else self.remote.files
        old = [r for r in NAMES if r in mine]
        new = [
            r for r in NAMES if r not in mine and Path(r).suffix in {Path(o).suffix for o in old}
        ]
        if not old or not new:
            return
        to = self.rng.choice(new)
        rel = self.rng.choice([r for r in old if Path(r).suffix == Path(to).suffix])
        if side == "local":
            _write(self.repo / to, mine[rel])
            (self.repo / rel).unlink()
        else:
            self.remote.files[to] = self.remote.files.pop(rel)

    def windows(self) -> None:
        """An editor on Windows writes one file anew."""
        tree = _tree(self.repo)
        rel = self.rng.choice([r for r in NAMES if r in tree and not r.endswith(".png")] or ["-"])
        if rel in tree:
            data = tree[rel].replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            _write(self.repo / rel, data)

    def snapshot(self) -> tuple[dict[str, bytes], dict[str, bytes]]:
        """Both sides by their text: which line ends a file has here is no content."""
        local, remote = super().snapshot()
        text = (".tex", ".bib")
        for side in (local, remote):
            side |= {r: d.replace(b"\r\n", b"\n") for r, d in side.items() if r.endswith(text)}
        return local, remote

    def save_meanwhile(self) -> None:
        """The author (or an agent) saves a file while the sync runs, once, at some step."""
        at, count = self.rng.randrange(1, 9), 0

        def step() -> None:
            nonlocal count
            count += 1
            if count == at:
                tree = _tree(self.repo)
                rel, token = self.rng.choice([r for r in NAMES if r in tree]), self.token()
                _write(self.repo / rel, _insert(tree[rel], token, self.rng))
                self.protected.add(token.encode())

        self.server.step = step
        try:
            self.engine.sync_bidirectional(push_github=False)
        finally:
            self.server.step = lambda: None
        self.check(f"after a sync with a save at step {at}")

    def break_down(self) -> None:
        """Overleaf stops answering at some step."""
        at, count = self.rng.randrange(1, 7), 0

        def step() -> None:
            nonlocal count
            count += 1
            if count >= at:
                raise OverleafError("no answer")

        self.server.step = step
        try:
            self.engine.sync_bidirectional(push_github=False)
        except OverleafError:
            pass
        finally:
            self.server.step = lambda: None
        self.check(f"after Overleaf broke down at step {at}")

    def die(self) -> None:
        """The process is killed between two steps; what it did so far stays."""
        at, count = self.rng.randrange(1, 45), 0
        self.server.store.write_bytes(pickle.dumps(self.server.files))
        child = os.fork()
        if child == 0:

            def step() -> None:
                nonlocal count
                count += 1
                if count == at:
                    os._exit(9)

            git = self.engine.git.run_raw

            def counted(*args: Any, **more: Any) -> Any:
                step()
                return git(*args, **more)

            self.engine.git.run_raw = counted  # type: ignore[method-assign]
            self.server.step = step
            try:
                self.engine.sync_bidirectional(push_github=False)
            finally:
                os._exit(0)
        os.waitpid(child, 0)
        self.server.files = pickle.loads(self.server.store.read_bytes())
        self.start()
        self.check(f"after it died at step {at}")
        branch = subprocess.run(
            ["git", "branch", "--show-current"], cwd=self.repo, capture_output=True, text=True
        )
        assert branch.stdout.strip() == "main", f"seed {self.seed}: left on {branch.stdout}"


@pytest.mark.parametrize("seed", range(100, 100 + SEEDS))
def test_no_trouble_during_a_sync_loses_anything(
    sample_git_repo: Path, config_dir: Path, seed: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(test_sync_sequences, "TRACKED", NAMES)
    run = Trouble(sample_git_repo, config_dir, seed)
    both = [run.edit, run.edit, run.add, run.add, run.delete, run.rename]
    alone = [run.edit_local_only, run.windows, run.push, run.save_meanwhile, run.break_down]
    for _ in range(22):
        if run.rng.random() < 0.6:
            run.rng.choice(both)(run.rng.choice(["local", "remote"]))
        else:
            run.rng.choice([*alone, run.sync, run.die, run.die, run.pull])()
    run.sync()


def test_what_was_saved_during_the_download_is_the_authors(
    sample_git_repo: Path, config_dir: Path
) -> None:
    """It once went onto the tracking branch, and came back as a conflict with Overleaf."""
    run = Trouble(sample_git_repo, config_dir, 0)
    main = sample_git_repo / "main.tex"
    main.write_text("saved before\n", encoding="utf-8")
    run.server.step = lambda: main.write_text("saved meanwhile\n", encoding="utf-8") and None
    assert run.engine.sync_bidirectional(push_github=False).status == "synced"
    assert main.read_text("utf-8") == "saved meanwhile\n"
    assert run.server.files["main.tex"] == b"saved meanwhile\n"
    assert _tokens(main.read_bytes()) == set()
