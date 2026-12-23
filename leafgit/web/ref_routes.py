"""`/api/refs`: the PDFs of the references of the active paper, for the References tab.

Deleting a PDF, tying a NotebookLM source to an entry by hand, and accepting a sentence that its
paper does not support are the author's; MCP has no tool for any of them.
"""

from __future__ import annotations

import shutil
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from leafgit import ref_sync
from leafgit.bib_manager import (
    BibManager,
    _unique_cite_key,
    parse_bibtex,
    scholar_style_key,
)
from leafgit.claim_check import ClaimCheck
from leafgit.event_bus import EventBus, SyncEvent
from leafgit.notebooklm_bridge import NO_NOTEBOOK, NotebookLMBridge, NotebookLMError
from leafgit.ref_pdf import MAX_PDF_BYTES, missing_fields
from leafgit.refs import RefError, RefStore


class InboxRequest(BaseModel):
    name: str
    bib_file: str = "refs.bib"


class CommitRequest(BaseModel):
    temp_id: str
    citekey: str
    bibtex: str = ""  # empty: `citekey` is in the .bib already, which stays as it is
    bib_file: str = "refs.bib"
    replace: bool = False
    sync_notebooklm: bool = True


class ParseRequest(BaseModel):
    bibtex: str
    bib_file: str = "refs.bib"


class PullRequest(BaseModel):
    bib_file: str = "refs.bib"
    citekeys: list[str] | None = None


class SyncRequest(BaseModel):
    bib_file: str = "refs.bib"
    upload: bool = True


class LinkRequest(BaseModel):
    source_id: str
    citekey: str
    bib_file: str = "refs.bib"


class CheckRequest(BaseModel):
    bib_file: str = "refs.bib"


class AcceptRequest(BaseModel):
    id: str
    reason: str = ""  # empty: no longer accepted
    bib_file: str = "refs.bib"


def refs_router(
    active_project: Callable[[], Any],
    workspace_root: Callable[[Any], Path],
    bus: EventBus,
) -> APIRouter:
    router = APIRouter(prefix="/api/refs")

    def _bib(proj: Any, bib_file: str) -> Path:
        root = workspace_root(proj).resolve()
        path = (root / bib_file).resolve()
        if not path.is_relative_to(root) or path.suffix != ".bib":
            raise HTTPException(status_code=400, detail=f"'{bib_file}' is not a .bib of the paper.")
        return path

    def _guard(action: Callable[[], Any]) -> Any:
        """Run an action on the store; its errors are messages for the user."""
        try:
            return action()
        except (RefError, NotebookLMError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def _tell(proj: Any, message: str, payload: dict[str, Any]) -> None:
        bus.publish_sync(
            SyncEvent(
                event_type="refs_updated", project=proj.name, message=message, payload=payload
            )
        )

    def _start_sync(proj: Any, bib_path: Path, **options: bool) -> ref_sync.Job | None:
        return ref_sync.start_sync(
            proj.path,
            bib_path,
            tell=lambda job: _tell(proj, "NotebookLM sources", {"job": job.model_dump()}),
            **options,
        )

    @router.get("")
    def list_refs(bib_file: str = Query("refs.bib")) -> dict[str, Any]:
        """Every entry of the .bib with its PDF and NotebookLM source."""
        proj = active_project()
        jobs = {kind: ref_sync.JOBS.get(proj.path, kind) for kind in ("pull", "sync", "check")}
        return {
            "project": proj.name,
            **_guard(lambda: ref_sync.overview(proj.path, _bib(proj, bib_file))),
            "bib_file": bib_file,
            "waiting_files": [path.name for path in RefStore(proj.path).waiting()],
            "jobs": {kind: job.model_dump() if job else None for kind, job in jobs.items()},
        }

    @router.post("/draft")
    def draft(bib_file: str = Query("refs.bib"), file: UploadFile = File(...)) -> Any:  # noqa: B008
        """Recognise an uploaded PDF. Nothing is written before `commit`."""
        proj = active_project()
        bib_path = _bib(proj, bib_file)

        def _draft() -> Any:
            if (file.size or 0) > MAX_PDF_BYTES:
                raise RefError(f"The file is larger than {MAX_PDF_BYTES // 1024**2} MB.")
            store = RefStore(proj.path)
            store.ensure()
            upload = store.tmp / f"upload-{uuid.uuid4().hex}"
            try:
                with upload.open("wb") as fp:
                    shutil.copyfileobj(file.file, fp)
                return store.draft(upload, bib_path, name=Path(file.filename or "paper.pdf").name)
            finally:
                upload.unlink(missing_ok=True)

        return _guard(_draft)

    @router.post("/draft-waiting")
    def draft_waiting(req: InboxRequest) -> Any:
        """Recognise a PDF the author copied into `.ref/inbox/`."""
        proj = active_project()
        store = RefStore(proj.path)
        bib_path = _bib(proj, req.bib_file)
        path = next((p for p in store.waiting() if p.name == req.name), None)
        if path is None:
            raise HTTPException(status_code=404, detail=f"{req.name} is not in .ref/inbox/.")
        return _guard(lambda: store.draft(path, bib_path, from_folder=True))

    @router.post("/commit", status_code=201)
    def commit(req: CommitRequest) -> dict[str, Any]:
        """File a drafted PDF, and write its entry when `bibtex` is given."""
        proj = active_project()
        bib_path = _bib(proj, req.bib_file)
        item = _guard(
            lambda: RefStore(proj.path).commit(
                req.temp_id, bib_path, req.citekey, req.bibtex, replace=req.replace
            )
        )
        if req.bibtex.strip():
            bus.publish_sync(
                SyncEvent(
                    event_type="bib_updated",
                    project=proj.name,
                    message=f"Added reference '{item.citekey}' to {req.bib_file}",
                    payload={"cite_key": item.citekey, "bib_file": req.bib_file},
                )
            )
        _tell(proj, f"Filed the PDF of '{item.citekey}'", {"citekey": item.citekey})
        syncing = _start_sync(proj, bib_path) if req.sync_notebooklm else None
        return {**item.model_dump(), "syncing": syncing is not None}

    @router.post("/parse")
    def parse(req: ParseRequest) -> dict[str, Any]:
        """Check BibTeX typed in the import window: its fields, and whether its key is taken."""
        entries = BibManager().list_entries(_bib(active_project(), req.bib_file))
        found = parse_bibtex(req.bibtex)
        if len(found) != 1:
            raise HTTPException(status_code=400, detail="Write exactly one BibTeX entry.")
        entry, keys = found[0], {e.cite_key for e in entries}
        known = entry.author.strip() and entry.year.strip()
        return {
            "citekey": entry.cite_key,
            "suggested_citekey": _unique_cite_key(scholar_style_key(entry), keys) if known else "",
            "entry_type": entry.entry_type,
            "fields": entry.fields,
            "missing_fields": missing_fields(entry),
            "key_taken": entry.cite_key in keys,
        }

    @router.delete("/draft/{temp_id}")
    def discard(temp_id: str) -> dict[str, str]:
        RefStore(active_project().path).discard(temp_id)
        return {"discarded": temp_id}

    @router.post("/pull")
    def pull(req: PullRequest) -> dict[str, Any]:
        """Fetch the open copies of the papers that have no PDF on this computer."""
        proj = active_project()
        bib_path = _bib(proj, req.bib_file)
        wanted = ref_sync.missing(RefStore(proj.path), BibManager().list_entries(bib_path))
        count = sum(req.citekeys is None or e.cite_key in req.citekeys for e in wanted)
        job = ref_sync.JOBS.start(
            proj.path,
            "pull",
            lambda stop: ref_sync.pull(proj.path, bib_path, keys=req.citekeys, stop=stop),
            total=count,
            tell=lambda job: _tell(proj, "Reference PDFs", {"job": job.model_dump()}),
        )
        return job.model_dump()

    # -- what the text claims of the papers --------------------------------------------------------

    def _claims(proj: Any, bib_file: str) -> tuple[ClaimCheck, dict[str, Any]]:
        check = ClaimCheck(proj.path, _bib(proj, bib_file), proj.main_tex)
        report = _guard(lambda: check.report(check.claims()))
        return check, {
            "ok": report.ok,
            "accepted": report.accepted,
            "pending": report.count("new"),
            "findings": [
                {**finding.model_dump(exclude={"checked_at"}), "blocks": finding.blocks}
                for finding in report.findings
                if finding.verdict != "new"
            ],
        }

    @router.get("/claims")
    def claims(bib_file: str = Query("refs.bib")) -> dict[str, Any]:
        """The citing sentences that their papers do not support, as far as they were checked."""
        return _claims(active_project(), bib_file)[1]

    @router.post("/claims/check")
    def check_claims(req: CheckRequest) -> dict[str, Any]:
        """Ask NotebookLM about the sentences that are new or changed."""
        proj = active_project()
        check, state = _claims(proj, req.bib_file)
        if not NotebookLMBridge(proj.path).status()["bound"]:
            raise HTTPException(status_code=400, detail=NO_NOTEBOOK)
        sentences = check.claims()
        job = ref_sync.JOBS.start(
            proj.path,
            "check",
            lambda stop: check.checking(sentences, stop),
            total=state["pending"],
            tell=lambda job: _tell(proj, "Citations checked", {"job": job.model_dump()}),
        )
        return job.model_dump()

    @router.post("/claims/accept")
    def accept_claim(req: AcceptRequest) -> dict[str, Any]:
        """The author keeps a sentence, or takes that back. MCP has no tool for it."""
        proj = active_project()
        check, _ = _claims(proj, req.bib_file)
        kept = _guard(lambda: check.accept(req.id, req.reason))
        _tell(proj, "Citation accepted", {"id": req.id})
        return {"id": req.id, **kept.model_dump()}

    @router.post("/stop/{kind}")
    def stop(kind: Literal["pull", "sync", "check"]) -> dict[str, str]:
        ref_sync.JOBS.stop(active_project().path, kind)
        return {"stopping": kind}

    @router.post("/sync")
    def sync(req: SyncRequest) -> dict[str, Any]:
        """Match the notebook's sources with the .bib; with `upload`, send the missing PDFs."""
        proj = active_project()
        job = _start_sync(proj, _bib(proj, req.bib_file), upload=req.upload, retry=req.upload)
        if job is None:
            raise HTTPException(status_code=400, detail="This paper has no NotebookLM notebook.")
        return job.model_dump()

    @router.post("/link")
    def link_source(req: LinkRequest) -> dict[str, str]:
        """The author says which entry a source of the notebook is."""
        proj = active_project()
        entries = BibManager().list_entries(_bib(proj, req.bib_file))
        entry = next((e for e in entries if e.cite_key == req.citekey), None)
        if entry is None:
            raise HTTPException(status_code=404, detail=f"'{req.citekey}' is not in the .bib.")

        def _link(sources: list[dict[str, str]]) -> bool:
            for source in sources:
                if source.get("remote_id") == req.source_id:
                    source.update(cite_key=entry.cite_key, doi=entry.doi.strip())
                    return True
            raise RefError("That source is no longer in the notebook.")

        _guard(lambda: NotebookLMBridge(proj.path).change_sources(_link))
        return {"source_id": req.source_id, "citekey": req.citekey}

    def _entry_pdf(citekey: str) -> tuple[RefStore, Path]:
        store = RefStore(active_project().path)
        item = store.items().get(citekey)
        path = store.path_of(item) if item else None
        if path is None:
            raise HTTPException(status_code=404, detail=f"'{citekey}' has no PDF here.")
        return store, path

    @router.get("/pdf")
    def read_pdf(citekey: str = Query(...)) -> FileResponse:
        _, path = _entry_pdf(citekey)
        return FileResponse(
            path,
            media_type="application/pdf",
            content_disposition_type="inline",
            filename=path.name,
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    @router.delete("/pdf")
    def delete_pdf(citekey: str = Query(...)) -> dict[str, str]:
        store, _ = _entry_pdf(citekey)
        store.remove(citekey)
        return {"deleted": citekey}

    return router
