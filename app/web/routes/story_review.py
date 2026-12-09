"""Gate 2 hand edits (guide 12.5 extended): the three story-review sections are edited in place, then approved or regenerated
(the decision itself goes through POST /productions/{id}/gate/2). These routes only read and write Postgres."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse

from app import db, story_edit
from app.web.deps import require_decider

router = APIRouter()


def _fail(exc: story_edit.EditError) -> JSONResponse:
    """The body the inline forms understand: field messages by name, everything else under `_`."""
    fields = dict(exc.fields)
    if exc.errors:
        fields["_"] = exc.errors
    return JSONResponse({"fields": fields, "errors": True}, status_code=400 if exc.status in (400, 409) else exc.status)


@router.post("/productions/{series_id}/story/summary/save")
async def save_summary(request: Request, series_id: uuid.UUID, ctx: dict = Depends(require_decider)):
    form = await request.form()
    data = {k: form.get(k) for k in ("title", "logline", "tone", "central_conflict", "series_summary", "world_rules", "episode_count", "runtime_min_seconds", "runtime_max_seconds")}
    try:
        with db.transaction() as conn:
            story_edit.save_summary(conn, series_id, ctx["user"]["id"], data)
    except story_edit.EditError as exc:
        return _fail(exc)
    return RedirectResponse(f"/productions/{series_id}/review/story/summary?saved=1", status_code=303)


@router.post("/productions/{series_id}/story/cast/save")
async def save_cast(request: Request, series_id: uuid.UUID, ctx: dict = Depends(require_decider)):
    try:
        with db.transaction() as conn:
            counts = story_edit.save_cast(conn, series_id, ctx["user"]["id"], await request.json())
    except story_edit.EditError as exc:
        return _fail(exc)
    return JSONResponse({"ok": True, **counts})


@router.post("/productions/{series_id}/story/script/{number}/beat")
async def save_beat(request: Request, series_id: uuid.UUID, number: int, ctx: dict = Depends(require_decider)):
    try:
        with db.transaction() as conn:
            out = story_edit.save_beat(conn, series_id, ctx["user"]["id"], number, await request.json())
    except story_edit.EditError as exc:
        return _fail(exc)
    return JSONResponse({"ok": True, **out})


@router.post("/productions/{series_id}/story/script/{number}/script")
async def save_script(request: Request, series_id: uuid.UUID, number: int, ctx: dict = Depends(require_decider)):
    try:
        with db.transaction() as conn:
            out = story_edit.save_script(conn, series_id, ctx["user"]["id"], number, await request.json())
    except story_edit.EditError as exc:
        return _fail(exc)
    return JSONResponse({"ok": True, **out})


@router.post("/productions/{series_id}/title")
def rename(series_id: uuid.UUID, title: str = Form(""), ctx: dict = Depends(require_decider)):
    """Rename the drama at any time (cosmetic)."""
    try:
        with db.transaction() as conn:
            story_edit.title_only(conn, series_id, ctx["user"]["id"], title)
    except story_edit.EditError as exc:
        return _fail(exc)
    return RedirectResponse(f"/productions/{series_id}", status_code=303)
