"""`/api/presentation`: optional Paper-to-Beamer Slides & Academic Poster routes."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel

from leafgit.event_bus import EventBus, SyncEvent
from leafgit.presentation import (
    BEAMER_THEMES,
    generate_presentation,
    presentation_pdf_path,
)


class GeneratePresentationRequest(BaseModel):
    kind: Literal["slides", "poster"] = "slides"
    theme: str = "Madrid"
    aspect: Literal["169", "43"] = "169"
    compile_pdf: bool = True


def presentation_router(
    active_project: Callable[[], Any],
    bus: EventBus,
) -> APIRouter:
    router = APIRouter(prefix="/api/presentation")

    @router.post("/generate")
    def generate_api(req: GeneratePresentationRequest) -> dict[str, Any]:
        proj = active_project()
        res = generate_presentation(
            proj.path,
            proj.main_tex,
            kind=req.kind,
            theme=req.theme,
            aspect=req.aspect,
            compile_pdf=req.compile_pdf,
        )
        bus.publish_sync(
            SyncEvent(
                event_type="presentation_generated",
                project=proj.name,
                message=f"Generated {req.kind}: {res['tex_path']}",
                payload=res,
            )
        )
        return {"project": proj.name, "themes": list(BEAMER_THEMES), **res}

    @router.get("/pdf")
    def get_presentation_pdf(
        kind: Literal["slides", "poster"] = Query("slides"),
    ) -> Response:
        proj = active_project()
        pdf_path = presentation_pdf_path(proj.path, kind)
        if not pdf_path.is_file():
            raise HTTPException(
                status_code=404,
                detail=f"Compiled {kind} PDF not found. Generate it first.",
            )
        fname = f"{proj.name}_{kind}.pdf"
        return Response(
            content=pdf_path.read_bytes(),
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'inline; filename="{fname}"',
                "Cache-Control": "no-store",
            },
        )

    return router
