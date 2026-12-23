"""M3 of qa/MINOR.md: text that must never reach the author. Stdlib only.

Used by the `minor` matrix surface (sandbox) and by `minor_real.py` (the author's machine).
"""

from __future__ import annotations

import re

RAW = [
    (re.compile(r"Traceback \(most recent call last\)"), "a Python traceback"),
    (re.compile(r"(?m)(^|\s)fatal: "), "Git's raw 'fatal:' error"),
    (re.compile(r"\[object Object\]"), "[object Object]"),
    (re.compile(r"(?<![\w.$'\"-])undefined(?![\w.'\"-])"), "'undefined'"),
    (re.compile(r"(?<![\w.$-])NaN(?![\w.-])"), "'NaN'"),
    (re.compile(r"\{\s*\"detail\"\s*:"), "a raw JSON error"),
    (re.compile(r"&(lt|gt|amp|quot|#39);"), "escaped HTML shown as text"),
    (re.compile(r"\[Errno \d+\]"), "a raw OS error"),
]
# Intended text that matches a pattern: (pattern name, substring of the line).
RAW_EXPECTED: list[tuple[str, str]] = []


def raw_findings(text: str) -> list[str]:
    found = []
    for line in text.splitlines():
        for pattern, what in RAW:
            if pattern.search(line) and not any(
                what == name and part in line for name, part in RAW_EXPECTED
            ):
                found.append(f"{what}: {line.strip()[:160]}")
    return found


def answer_text(body: str) -> str:
    """What a page shows of an API answer: the `detail` of an error, else the whole body.

    A JSON body is how an answer travels, so `{"detail": ...}` itself is not a finding there.
    """
    import json

    try:
        data = json.loads(body)
    except ValueError:
        return body
    if isinstance(data, dict) and isinstance(data.get("detail"), str):
        return data["detail"]
    return json.dumps(data, ensure_ascii=False, indent=1)
