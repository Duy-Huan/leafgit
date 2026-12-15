"""Optional Image-to-LaTeX OCR (equations & booktabs tables) via configured AI CLI providers."""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Literal

from leafgit.agent_runner import AgentError, run_agent
from leafgit.materials import MATERIALS_DIR_NAME

ALLOWED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
MAX_OCR_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB
_FENCE_RE = re.compile(r"```(?:latex|tex)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)


def _extract_latex_block(reply: str) -> str:
    """Strip markdown fences and conversational fluff from an OCR model reply."""
    text = reply.strip()
    m = _FENCE_RE.search(text)
    if m:
        return m.group(1).strip()
    return text


def ocr_image_to_latex(
    project_dir: Path,
    image_bytes: bytes,
    filename: str = "snippet.png",
    *,
    kind: Literal["auto", "equation", "table"] = "auto",
    provider: str = "claude",
) -> dict[str, str]:
    """Convert an equation or table screenshot into clean LaTeX using an installed AI CLI."""
    if not image_bytes:
        raise ValueError("Image file is empty.")
    if len(image_bytes) > MAX_OCR_IMAGE_BYTES:
        raise ValueError("Image exceeds the 10 MB limit.")
    ext = Path(filename).suffix.lower() or ".png"
    if ext not in ALLOWED_IMAGE_EXTS:
        raise ValueError(f"Unsupported image format '{ext}'. Use PNG, JPG, or WEBP.")

    root = project_dir.resolve()
    tmp_dir = root / MATERIALS_DIR_NAME / "ocr_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    img_path = tmp_dir / f"ocr_{uuid.uuid4().hex[:10]}{ext}"
    img_path.write_bytes(image_bytes)

    kind_hint = {
        "equation": (
            "Convert the equation in the image into a clean LaTeX "
            "\\begin{equation}...\\end{equation} (or align) environment."
        ),
        "table": (
            "Convert the table in the image into a publication-ready LaTeX "
            "booktabs \\begin{table}...\\end{table} environment."
        ),
        "auto": (
            "Detect whether the image shows a mathematical equation or a table, "
            "and output clean LaTeX (equation/align or booktabs table)."
        ),
    }[kind]
    prompt = (
        f"Inspect the image at `{img_path.relative_to(root).as_posix()}`.\n"
        f"{kind_hint}\n"
        "Return ONLY the LaTeX code inside a single ```latex ... ``` block."
    )
    try:
        reply = run_agent(provider, prompt, root, mode="ask")
    except AgentError as exc:
        raise RuntimeError(str(exc)) from exc
    finally:
        img_path.unlink(missing_ok=True)

    latex = _extract_latex_block(reply)
    if not latex:
        raise RuntimeError("AI provider returned an empty LaTeX transcription.")
    return {"latex": latex, "provider": provider, "kind": kind}
