from __future__ import annotations

import shutil
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .. import db, timeline as tl, worker
from ..config import settings
from ..core import effective_limits
from ..deps import check_id, current_user, get_project, rate_limit
from ..services import ff, render as render_svc, resources
from ..storage import storage, StorageError

router = APIRouter(prefix="/api", tags=["render"])


def _4k_allowed() -> tuple[bool, str | None]:
    if not effective_limits()["allow_4k"]:
        return False, "4K administrator tomonidan o'chirilgan."
    if resources.light_mode():
        return False, f"4K yengil rejimda (RAM {resources.ram_total_gb():.0f} GB) o'chirilgan: resurs yetarli emas."
    return True, None


@router.get("/render/options")
def options(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    caps = ff.capabilities()
    ok4k, why = _4k_allowed()
    lim = effective_limits()
    heights = [{"value": 720, "label": "720p", "enabled": True}, {"value": 1080, "label": "1080p", "enabled": True},
               {"value": 2160, "label": "4K", "enabled": ok4k, "reason": why}]
    return {"ffmpeg_available": caps["available"], "ffmpeg_error": caps.get("error"), "ffmpeg_version": caps.get("version"),
            "codecs": [{"value": "h264", "label": "H.264", "enabled": bool(caps["encoders"].get("libx264"))},
                       {"value": "h265", "label": "H.265 (HEVC)", "enabled": bool(caps["encoders"].get("libx265")),
                        "reason": None if caps["encoders"].get("libx265") else "Bu FFmpeg build'ida libx265 yo'q"}],
            "heights": heights, "fps": list(render_svc.FPS_OPTIONS), "qualities": list(render_svc.QUALITIES),
            "libass": bool(caps["filters"].get("ass")), "max_project_minutes": lim["max_project_minutes"],
            "light_mode": resources.light_mode(), "ram_total_gb": round(resources.ram_total_gb(), 1),
            "notice": (f"Eksport 10 soniyadan {lim['max_project_minutes']} daqiqagacha qo'llab-quvvatlanadi. "
                       "Haqiqiy tezlik va maksimal davomiylik server resurslariga (CPU, RAM, disk) bog'liq. "
                       + ("Bu server yengil rejimda ishlayapti: bir vaqtda bitta render, 4K o'chirilgan." if resources.light_mode() else ""))}


class RenderIn(BaseModel):
    height: int = 1080
    fps: int = 30
    codec: str = "h264"
    quality: str = "standard"
    burn_subtitles: bool = True


def job_public(j: dict[str, Any], out: dict[str, Any] | None = None) -> dict[str, Any]:
    d = {"id": j["id"], "project_id": j["project_id"], "status": j["status"], "progress": j["progress"], "stage": j["stage"],
         "settings": db.jload(j["settings"], {}), "error": j["error"], "log": j["log"][-3000:], "attempts": j["attempts"],
         "created_at": j["created_at"], "started_at": j["started_at"], "finished_at": j["finished_at"], "output": None}
    if out:
        d["output"] = {"size_bytes": out["size_bytes"], "duration": out["duration"], "width": out["width"], "height": out["height"],
                       "fps": out["fps"], "video_codec": out["video_codec"], "has_audio": bool(out["has_audio"])}
    return d


@router.post("/projects/{project_id}/render")
def start_render(project_id: str, body: RenderIn, request: Request, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    rate_limit(request, "render", 20, 600, user["id"])
    p = get_project(project_id, user)
    try:
        rs = render_svc.normalize_settings(body.model_dump())
    except render_svc.RenderError as exc:
        raise HTTPException(422, str(exc)) from exc
    if rs["height"] == 2160:
        ok, why = _4k_allowed()
        if not ok:
            raise HTTPException(422, why)
    caps = ff.capabilities()
    if not caps["available"]:
        raise HTTPException(503, caps.get("error") or "FFmpeg mavjud emas.")
    if rs["codec"] == "h265" and not caps["encoders"].get("libx265"):
        raise HTTPException(422, "Bu FFmpeg build'ida H.265 yo'q.")
    raw = tl.load_clips(p["id"])
    if not raw:
        raise HTTPException(422, "Timeline bo'sh. Avval montaj rejasini qo'llang yoki clip qo'shing.")
    try:
        clips, _ = tl.prepare(p, raw)  # render oldidan QAYTA tekshirish
    except tl.TimelineError as exc:
        raise HTTPException(422, detail={"message": "Timeline yaroqsiz — render boshlanmadi.", "errors": exc.errors[:30]}) from exc
    active = db.q1("SELECT COUNT(*) c FROM render_jobs WHERE user_id = ? AND status IN ('queued','running')", (user["id"],))["c"]
    if active >= 2:
        raise HTTPException(429, "Sizda allaqachon 2 ta faol render bor. Tugashini kuting yoki bekor qiling.")
    snap = {"clips": clips, "settings": tl.project_settings(p), "rev": p["timeline_rev"]}
    jid = db.new_id()
    db.x("INSERT INTO render_jobs(id, user_id, project_id, status, settings, snapshot, created_at, stage) VALUES (?,?,?,'queued',?,?,?,'Navbatda')",
         (jid, user["id"], p["id"], db.jdump(rs), db.jdump(snap), db.now_iso()))
    worker.kick()
    return {"ok": True, "job_id": jid}


@router.get("/projects/{project_id}/renders")
def list_renders(project_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    p = get_project(project_id, user)
    rows = db.q("SELECT j.*, o.size_bytes, o.duration, o.width, o.height, o.fps, o.video_codec, o.has_audio, o.id AS out_id "
                "FROM render_jobs j LEFT JOIN render_outputs o ON o.job_id = j.id WHERE j.project_id = ? ORDER BY j.created_at DESC LIMIT 20", (p["id"],))
    return {"renders": [job_public(dict(r), dict(r) if r["out_id"] else None) for r in rows]}


def _job(job_id: str, user: dict[str, Any]) -> dict[str, Any]:
    check_id(job_id)
    j = db.q1("SELECT * FROM render_jobs WHERE id = ? AND user_id = ?", (job_id, user["id"]))
    if j is None:
        raise HTTPException(404, "Render topilmadi.")
    return dict(j)


@router.get("/renders/{job_id}")
def render_status(job_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    j = _job(job_id, user)
    out = db.q1("SELECT * FROM render_outputs WHERE job_id = ?", (job_id,))
    return job_public(j, dict(out) if out else None)


@router.post("/renders/{job_id}/cancel")
def render_cancel(job_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    j = _job(job_id, user)
    if j["status"] == "queued":
        db.x("UPDATE render_jobs SET status='canceled', finished_at=?, stage='Bekor qilindi' WHERE id=?", (db.now_iso(), job_id))
    elif j["status"] == "running":
        db.x("UPDATE render_jobs SET cancel_requested = 1, stage = 'Bekor qilinmoqda...' WHERE id = ?", (job_id,))
    else:
        raise HTTPException(409, "Bu render allaqachon tugagan.")
    return {"ok": True}


@router.post("/renders/{job_id}/retry")
def render_retry(job_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    j = _job(job_id, user)
    if j["status"] not in ("error", "canceled"):
        raise HTTPException(409, "Faqat xato yoki bekor qilingan renderni qayta urinish mumkin.")
    db.x("UPDATE render_jobs SET status='queued', error=NULL, cancel_requested=0, attempts=0, finished_at=NULL, stage='Navbatda (qayta urinish)' WHERE id=?", (job_id,))
    worker.kick()
    return {"ok": True, "message": "Qayta urinish: avval tugallangan oynalar qayta hisoblanmaydi."}


def _verified_output(job_id: str, user: dict[str, Any]):
    j = _job(job_id, user)
    if j["status"] != "done":
        raise HTTPException(409, "Render hali tugamagan — yuklab olish mumkin emas.")
    out = db.q1("SELECT * FROM render_outputs WHERE job_id = ? AND user_id = ?", (job_id, user["id"]))
    if out is None or not out["verified"]:
        raise HTTPException(409, "Natija tekshiruvdan o'tmagan.")
    try:
        path = storage.from_relative(out["rel_path"])
    except StorageError as exc:
        raise HTTPException(404, "Fayl topilmadi.") from exc
    if not path.is_file() or path.stat().st_size != out["size_bytes"]:  # fayl mavjudligi va butunligi
        raise HTTPException(410, "Natija fayli diskda topilmadi yoki o'zgargan. Qayta render qiling.")
    return path, dict(out)


@router.get("/renders/{job_id}/download")
def render_download(job_id: str, user: dict[str, Any] = Depends(current_user)):
    path, out = _verified_output(job_id, user)
    pname = db.q1("SELECT p.name FROM render_jobs j JOIN projects p ON p.id = j.project_id WHERE j.id = ?", (job_id,))
    safe = "".join(ch if ch.isalnum() or ch in " ._-" else "_" for ch in (pname["name"] if pname else "vitrino"))[:60].strip() or "vitrino"
    return FileResponse(path, media_type="video/mp4", filename=f"{safe}.mp4", headers={"X-Content-Type-Options": "nosniff"})


@router.get("/renders/{job_id}/stream")
def render_stream(job_id: str, user: dict[str, Any] = Depends(current_user)):
    path, _ = _verified_output(job_id, user)
    return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "private, max-age=60", "X-Content-Type-Options": "nosniff"})


@router.delete("/renders/{job_id}")
def render_delete(job_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    j = _job(job_id, user)
    if j["status"] in ("queued", "running"):
        raise HTTPException(409, "Avval renderni bekor qiling.")
    with db.tx():
        db.x("DELETE FROM render_jobs WHERE id = ?", (job_id,))
    storage.remove_tree(storage.render_dir(user["id"], j["project_id"], job_id))
    return {"ok": True}
