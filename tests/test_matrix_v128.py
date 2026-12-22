"""1.28 features as combination matrices: Ollama context length and agy's JSON envelope."""

from __future__ import annotations

import io
import itertools
import json
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from leafgit import ollama_client, platforms
from leafgit.agent_stream import (
    MAX_NUM_CTX,
    MIN_NUM_CTX,
    _agy_envelope,
    load_ai_settings,
    save_ai_settings,
)

GIB = 1024**3
LOCAL = "http://127.0.0.1:11434"
REMOTE = "http://10.9.8.7:11434"
# qwen2.5:0.5b as Ollama describes it: 24 blocks, 2 KV heads of 64 -> 12288 bytes a token
SHOW = {
    "general.architecture": "qwen2",
    "qwen2.context_length": 32768,
    "qwen2.block_count": 24,
    "qwen2.attention.head_count": 14,
    "qwen2.attention.head_count_kv": 2,
    "qwen2.embedding_length": 896,
}
PER_TOKEN = 24 * 2 * (64 + 64) * 2
SIZE = 397 * 1024**2
MODELS = {"full": (SIZE, SHOW), "size-only": (SIZE, None), "unknown": (None, None)}
HOSTS = ("local", "remote")
VRAMS = {"none": (None, None), "4GB": (4 * GIB, 3 * GIB), "24GB": (24 * GIB, 20 * GIB)}
RAMS = {"16GB": (16 * GIB, 10 * GIB), "4GB": (4 * GIB, 1 * GIB)}
CTXS = (0, 2048, 32768, 200_000, 1_000_000)


def _expected(host: str, model: str, vram: str, ram: str, ctx: int) -> set[str]:
    """The warnings the spec asks for, by kind."""
    size, show = MODELS[model]
    local = host == "local"
    vram_total = VRAMS[vram][0] if local else None
    ram_total, ram_free = RAMS[ram] if local else (None, None)
    kinds: set[str] = set()
    if not local:
        kinds.add("remote")
    elif vram_total is None:
        kinds.add("cpu")
    if show and ctx > show["qwen2.context_length"]:
        kinds.add("trained")
    if ctx and size and show:
        need = size + ctx * PER_TOKEN + GIB // 2
        if vram_total is not None and need > vram_total:
            kinds.add("gpu-small")
        if ram_total is not None and need > ram_total + (vram_total or 0):
            kinds.add("too-big")
        elif vram_total is None and ram_free is not None and need > ram_free:
            kinds.add("ram-free")
    elif ctx:
        kinds.add("unknown")
    return kinds


SIGNS = {
    "remote": "another machine",
    "cpu": "may run on CPU",
    "trained": "trained for at most",
    "gpu-small": "the GPU has",
    "too-big": "more than this machine has",
    "ram-free": "of RAM is free now",
    "unknown": "memory need of this model is unknown",
}


@pytest.mark.parametrize(
    ("host", "model", "vram", "ram", "ctx"),
    list(itertools.product(HOSTS, MODELS, VRAMS, RAMS, CTXS)),
)
def test_context_report_matrix(
    monkeypatch: pytest.MonkeyPatch, host: str, model: str, vram: str, ram: str, ctx: int
) -> None:
    size, show = MODELS[model]

    def fake_get(url: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        if url.endswith("/api/tags"):
            return {"models": [{"name": "qwen2.5:0.5b", "size": size}]} if size else {"models": []}
        return {"model_info": show} if show else {}

    monkeypatch.setattr(ollama_client, "_get_json", fake_get)
    monkeypatch.setattr(platforms, "memory_bytes", lambda: RAMS[ram])
    monkeypatch.setattr(platforms, "gpu_memory_bytes", lambda: VRAMS[vram])
    report = ollama_client.context_report(
        configured_url=LOCAL if host == "local" else REMOTE, model="qwen2.5:0.5b", num_ctx=ctx
    )
    got = {kind for kind, sign in SIGNS.items() if any(sign in w for w in report["warnings"])}
    assert got == _expected(host, model, vram, ram, ctx), report["warnings"]
    assert len(report["warnings"]) == len(got)  # one sentence per problem, none unexplained
    if host == "remote":
        assert report["ram_total"] is None and report["vram_total"] is None
    else:
        assert (report["ram_total"], report["ram_available"]) == RAMS[ram]
        assert (report["vram_total"], report["vram_free"]) == VRAMS[vram]
    if ctx and size and show:
        assert report["estimated_bytes"] == SIZE + ctx * PER_TOKEN + GIB // 2
    else:
        assert report["estimated_bytes"] is None


def _stream(*lines: dict[str, Any]) -> io.BytesIO:
    return io.BytesIO("".join(json.dumps(x) + "\n" for x in lines).encode())


ANSWER = {"message": {"role": "assistant", "content": "ok"}, "done": True}
THINK_ONLY = {"message": {"role": "assistant", "content": "", "thinking": "hmm"}, "done": True}
BEHAVIOURS = ("answers", "rejects-think", "empty-on-think")


@pytest.mark.parametrize(
    ("ctx", "behaviour", "mode"),
    list(itertools.product((0, 1024, 8192, 131072), BEHAVIOURS, ("agent", "ask", "text"))),
)
def test_context_length_reaches_ollama(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ctx: int, behaviour: str, mode: str
) -> None:
    sent: list[dict[str, Any]] = []

    def fake_post(base_url: str, payload: dict[str, Any], *, timeout: float) -> Any:
        sent.append(payload)
        if behaviour == "rejects-think" and payload.get("think") is True:
            raise urllib.error.HTTPError(
                f"{base_url}/api/chat",
                400,
                "Bad Request",
                Message(),
                io.BytesIO(b'{"error":"model does not support think"}'),
            )
        if behaviour == "empty-on-think" and payload.get("think") is True:
            return _stream(THINK_ONLY)
        return _stream(ANSWER)

    monkeypatch.setattr(ollama_client, "_post_chat", fake_post)
    reply = ollama_client.run_ollama_turn(
        "hi", tmp_path, model="m:1", mode=mode, configured_url=LOCAL, num_ctx=ctx
    )
    assert reply == "ok"
    assert len(sent) == 2 if behaviour != "answers" else len(sent) == 1
    for payload in sent:  # every attempt, the retry included, asks for the same context
        if ctx:
            assert payload["options"] == {"num_ctx": ctx}
        else:
            assert "options" not in payload


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        (0, 0),
        (-5, 0),
        (1, MIN_NUM_CTX),
        (MIN_NUM_CTX - 1, MIN_NUM_CTX),
        (MIN_NUM_CTX, MIN_NUM_CTX),
        (8192, 8192),
        (MAX_NUM_CTX, MAX_NUM_CTX),
        (MAX_NUM_CTX + 1, MAX_NUM_CTX),
        ("4096", 4096),
        ("abc", 0),
        (None, 0),
        (3.7, 3),
    ],
)
def test_context_setting_is_clamped(tmp_path: Path, given: Any, stored: int) -> None:
    save_ai_settings(tmp_path, ollama_num_ctx=given)
    want = MIN_NUM_CTX if stored and stored < MIN_NUM_CTX else stored
    assert load_ai_settings(tmp_path)["ollama_num_ctx"] == want


ENVELOPES: list[tuple[str, str, tuple[str, str]]] = [
    ("plain text", "Hello there", ("Hello there", "")),
    ("json array", "[1, 2]", ("[1, 2]", "")),
    ("json without keys", '{"foo": 1}', ('{"foo": 1}', "")),
    ("response", '{"response": " Hi "}', ("Hi", "")),
    (
        "escaped tag",
        '{"response": "\\u003cleafgit_edit\\u003ex\\u003c/leafgit_edit\\u003e"}',
        ("<leafgit_edit>x</leafgit_edit>", ""),
    ),
    ("error only", '{"response": "", "error": "quota reached"}', ("", "quota reached")),
    ("response and error", '{"response": "partial", "error": "cut"}', ("partial", "cut")),
    (
        "denied, nothing else",
        '{"response": "", "denied_actions": ["write"]}',
        ("", "agy blocked tool permission in headless mode."),
    ),
    ("denied with reply", '{"response": "done", "denied_actions": ["write"]}', ("done", "")),
    ("denied with error", '{"error": "x", "denied_actions": ["w"]}', ("", "x")),
    ("null response", '{"response": null, "error": null}', ("", "")),
    ("unicode", '{"response": "Ti\\u1ebfng Vi\\u1ec7t"}', ("Tiếng Việt", "")),
]


@pytest.mark.parametrize(("case", "stdout", "want"), ENVELOPES, ids=[c for c, _s, _w in ENVELOPES])
def test_agy_envelope_matrix(case: str, stdout: str, want: tuple[str, str]) -> None:
    assert _agy_envelope(stdout) == want
