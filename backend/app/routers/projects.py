from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from .. import db, timeline as tl, worker
from ..deps import check_id, current_user, get_asset, get_project
from ..services import subtitles
from ..storage import storage
from .media import asset_public

router = APIRouter(prefix="/api/projects", tags=["projects"])


def project_public(p: dict[str, Any], extra: dict[str, Any] | None = None) -> dict[str, Any]:
    out = {"id": p["id"], "name": p["name"], "description": p["description"], "status": p["status"], "style_id": p["style_id"],
           "settings": tl.project_settings(p), "timeline_rev": p["timeline_rev"], "created_at": p["created_at"],
           "updated_at": p["updated_at"]}
    if extra:
        out.update(extra)
    return out


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=1000)
    template_id: str | None = Field(default=None, max_length=64)
    style_id: str | None = Field(default=None, max_length=40)
    width: int | None = Field(default=None, ge=240, le=7680)
    height: int | None = Field(default=None, ge=240, le=7680)
    fps: int | None = None


class ProjectPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    width: int | None = Field(default=None, ge=240, le=7680)
    height: int | None = Field(default=None, ge=240, le=7680)
    fps: int | None = None


def _validate_fps(fps: int | None) -> None:
    if fps is not None and fps not in (24, 25, 30, 50, 60):
        raise HTTPException(422, "FPS 24, 25, 30, 50 yoki 60 bo'lishi kerak.")


@router.get("")
def list_projects(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    rows = db.q(
        "SELECT p.*, (SELECT COUNT(*) FROM project_assets pa WHERE pa.project_id = p.id) AS asset_count, "
        "(SELECT COUNT(*) FROM timeline_clips c WHERE c.project_id = p.id) AS clip_count, "
        "(SELECT status FROM render_jobs r WHERE r.project_id = p.id ORDER BY created_at DESC LIMIT 1) AS last_render_status, "
        "(SELECT progress FROM render_jobs r WHERE r.project_id = p.id ORDER BY created_at DESC LIMIT 1) AS last_render_progress "
        "FROM projects p WHERE p.user_id = ? ORDER BY p.updated_at DESC", (user["id"],))
    return {"projects": [project_public(dict(r), {"asset_count": r["asset_count"], "clip_count": r["clip_count"],
                                                 "last_render_status": r["last_render_status"],
                                                 "last_render_progress": r["last_render_progress"]}) for r in rows]}


@router.post("")
def create_project(body: ProjectIn, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    _validate_fps(body.fps)
    settings: dict[str, Any] = {}
    style_id = body.style_id
    if body.template_id:
        t = db.q1("SELECT * FROM templates WHERE id = ? AND enabled = 1", (body.template_id,))
        if t is None:
            raise HTTPException(404, "Shablon topilmadi.")
        settings.update(db.jload(t["settings"], {}))
        style_id = style_id or t["style_id"]
    if body.width and body.height:
        settings.update(width=body.width, height=body.height)
    if body.fps:
        settings["fps"] = body.fps
    pid = db.new_id()
    ts = db.now_iso()
    db.x("INSERT INTO projects(id, user_id, name, description, status, style_id, settings, timeline_rev, created_at, updated_at) "
         "VALUES (?,?,?,?, 'draft', ?, ?, 0, ?, ?)", (pid, user["id"], body.name.strip(), body.description.strip(), style_id, db.jdump(settings), ts, ts))
    return {"ok": True, "project": project_public(dict(db.q1("SELECT * FROM projects WHERE id = ?", (pid,))))}


@router.get("/{project_id}")
def get_project_full(project_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    p = get_project(project_id, user)
    assets = [dict(r) for r in db.q(
        "SELECT a.* FROM media_assets a JOIN project_assets pa ON pa.asset_id = a.id WHERE pa.project_id = ? ORDER BY pa.added_at", (p["id"],))]
    an = worker.load_analyses([a["id"] for a in assets])
    clips = tl.load_clips(p["id"])
    return {"project": project_public(p), "assets": [asset_public(a, an[a["id"]]) for a in assets], "clips": clips,
            "duration": round(tl.timeline_duration(clips), 3)}


@router.patch("/{project_id}")
def patch_project(project_id: str, body: ProjectPatch, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    p = get_project(project_id, user)
    _validate_fps(body.fps)
    s = tl.project_settings(p)
    stored = db.jload(p["settings"], {}) or {}
    for k in ("width", "height", "fps"):
        v = getattr(body, k)
        if v:
            stored[k] = v
    name = body.name.strip() if body.name else p["name"]
    desc = body.description.strip() if body.description is not None else p["description"]
    db.x("UPDATE projects SET name=?, description=?, settings=?, updated_at=? WHERE id=?", (name, desc, db.jdump(stored), db.now_iso(), p["id"]))
    return {"ok": True, "project": project_public(dict(db.q1("SELECT * FROM projects WHERE id = ?", (p["id"],))))}


@router.delete("/{project_id}")
def delete_project(project_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    p = get_project(project_id, user)
    if db.q1("SELECT 1 FROM render_jobs WHERE project_id = ? AND status = 'running'", (p["id"],)):
        raise HTTPException(409, "Loyihada render ketmoqda. Avval uni bekor qiling.")
    with db.tx():
        db.x("DELETE FROM timeline_clips WHERE project_id = ?", (p["id"],))
        db.x("DELETE FROM projects WHERE id = ?", (p["id"],))
    storage.remove_tree(storage.project_dir(user["id"], p["id"]))
    return {"ok": True}


class AttachIn(BaseModel):
    asset_id: str = Field(max_length=64)


@router.post("/{project_id}/assets")
def attach(project_id: str, body: AttachIn, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    p = get_project(project_id, user)
    a = get_asset(body.asset_id, user)
    db.x("INSERT OR IGNORE INTO project_assets(project_id, asset_id, added_at) VALUES (?,?,?)", (p["id"], a["id"], db.now_iso()))
    db.x("UPDATE projects SET updated_at = ? WHERE id = ?", (db.now_iso(), p["id"]))
    return {"ok": True}


@router.delete("/{project_id}/assets/{asset_id}")
def detach(project_id: str, asset_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    p = get_project(project_id, user)
    check_id(asset_id)
    used = db.q1("SELECT COUNT(*) c FROM timeline_clips WHERE project_id = ? AND asset_id = ?", (p["id"], asset_id))["c"]
    if used:
        raise HTTPException(409, f"Fayl timeline'da {used} ta clip'da ishlatilmoqda.")
    db.x("DELETE FROM project_assets WHERE project_id = ? AND asset_id = ?", (p["id"], asset_id))
    return {"ok": True}


class TimelineIn(BaseModel):
    clips: list[dict[str, Any]]
    expected_rev: int | None = None


def _errors_response(exc: tl.TimelineError) -> HTTPException:
    return HTTPException(422, detail={"message": "Timeline tekshiruvdan o'tmadi.", "errors": exc.errors[:50]})


@router.get("/{project_id}/timeline")
def get_timeline(project_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    p = get_project(project_id, user)
    clips = tl.load_clips(p["id"])
    return {"rev": p["timeline_rev"], "clips": clips, "duration": round(tl.timeline_duration(clips), 3), "settings": tl.project_settings(p)}


@router.post("/{project_id}/timeline/validate")
def validate_timeline(project_id: str, body: TimelineIn, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    p = get_project(project_id, user)
    try:
        clips, warns = tl.prepare(p, body.clips)
    except tl.TimelineError as exc:
        raise _errors_response(exc) from exc
    return {"ok": True, "warnings": warns, "duration": round(tl.timeline_duration(clips), 3)}


@router.put("/{project_id}/timeline")
def put_timeline(project_id: str, body: TimelineIn, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    p = get_project(project_id, user)
    try:
        clips, warns = tl.prepare(p, body.clips)
        rev = tl.save_clips(p, clips, body.expected_rev)
    except tl.TimelineError as exc:
        raise _errors_response(exc) from exc
    except tl.RevisionConflict as exc:
        raise HTTPException(409, detail={"message": "Timeline boshqa oynada o'zgartirilgan. Sahifani yangilang.", "current_rev": exc.current}) from exc
    return {"ok": True, "rev": rev, "warnings": warns, "duration": round(tl.timeline_duration(clips), 3), "clips": clips}


@router.get("/{project_id}/subtitles.{fmt}")
def export_subs(project_id: str, fmt: str, user: dict[str, Any] = Depends(current_user)) -> Response:
    p = get_project(project_id, user)
    if fmt not in ("srt", "vtt"):
        raise HTTPException(404, "Format topilmadi.")
    cues = subtitles.cues_from_clips(tl.load_clips(p["id"]))
    if not cues:
        raise HTTPException(404, "Loyihada subtitr yo'q.")
    body = subtitles.to_srt(cues) if fmt == "srt" else subtitles.to_vtt(cues)
    mt = "application/x-subrip" if fmt == "srt" else "text/vtt"
    return Response(body, media_type=f"{mt}; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="subtitles.{fmt}"'})
