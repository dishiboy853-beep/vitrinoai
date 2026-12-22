from __future__ import annotations

import hashlib
import shutil
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .. import db, worker
from ..core import effective_limits, log_error, format_exc
from ..deps import check_id, current_user, get_asset, get_project, rate_limit
from ..security import clean_filename
from ..services import ai_models, media
from ..storage import storage

router = APIRouter(prefix="/api/media", tags=["media"])


def asset_public(a: dict[str, Any], analyses: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": a["id"], "kind": a["kind"], "name": a["orig_name"], "ext": a["ext"], "size_bytes": a["size_bytes"],
        "status": a["status"], "error": a["error"], "duration": a["duration"], "width": a["width"], "height": a["height"],
        "fps": a["fps"], "has_audio": bool(a["has_audio"]), "video_codec": a["video_codec"], "audio_codec": a["audio_codec"],
        "bit_rate": a["bit_rate"], "has_thumb": bool(a["has_thumb"]), "has_proxy": bool(a["has_proxy"]),
        "created_at": a["created_at"], "analyses": sorted((analyses or {}).keys()),
    }


def _quota_bytes(user: dict[str, Any]) -> int:
    return int(user.get("storage_quota_mb") or effective_limits()["user_quota_mb"]) * 1024 * 1024


@router.post("/upload")
async def upload(request: Request, project_id: str | None = None, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """Xom oqim (raw body). Brauzer XHR bilan yuboradi: `X-Filename` sarlavhasi (URL-kodlangan)."""
    from urllib.parse import unquote

    rate_limit(request, "upload", 120, 600, user["id"])
    lim = effective_limits()
    project = get_project(project_id, user) if project_id else None
    name = clean_filename(unquote(request.headers.get("x-filename", "fayl")))
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext == "jpeg":
        ext_store = "jpg"
    else:
        ext_store = ext
    if ext not in media.ALL_EXT:
        raise HTTPException(415, "Format qo'llab-quvvatlanmaydi. MP4, MOV, WebM, JPG, PNG, WebP, MP3, WAV, M4A yuklang.")
    clen = request.headers.get("content-length")
    max_bytes = lim["max_upload_mb"] * 1024 * 1024
    if clen and clen.isdigit() and int(clen) > max_bytes:
        raise HTTPException(413, f"Fayl juda katta. Maksimum: {lim['max_upload_mb']} MB.")
    used = await run_in_threadpool(storage.usage_bytes, user["id"])
    quota = _quota_bytes(user)
    if clen and clen.isdigit() and used + int(clen) > quota:
        raise HTTPException(413, f"Saqlash hajmi yetarli emas (kvota {quota // 1048576} MB, ishlatilgan {used // 1048576} MB).")

    asset_id = db.new_id()
    adir = storage.ensure(storage.asset_dir(user["id"], asset_id))
    dest = storage.original_path(user["id"], asset_id, ext_store)
    part = adir / "upload.part"
    sha = hashlib.sha256()
    size = 0
    try:
        with open(part, "wb") as fh:
            async for chunk in request.stream():
                size += len(chunk)
                if size > max_bytes:
                    raise HTTPException(413, f"Fayl juda katta. Maksimum: {lim['max_upload_mb']} MB.")
                if used + size > quota:
                    raise HTTPException(413, "Saqlash hajmi (kvota) tugadi.")
                sha.update(chunk)
                fh.write(chunk)
        if size == 0:
            raise HTTPException(422, "Fayl bo'sh.")
        part.replace(dest)
        info = await run_in_threadpool(_process_upload, dest, ext_store)
    except HTTPException:
        storage.remove_tree(adir)
        raise
    except media.MediaError as exc:
        storage.remove_tree(adir)
        raise HTTPException(422, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        storage.remove_tree(adir)
        log_error("api", f"upload: {exc}", format_exc(), user["id"], "/api/media/upload")
        raise HTTPException(500, "Faylni qayta ishlashda xatolik yuz berdi.") from exc

    mp = worker.asset_paths({"user_id": user["id"], "id": asset_id, "ext": ext_store})
    has_thumb = False
    if info["kind"] != "audio":
        has_thumb = await run_in_threadpool(media.make_thumbnail, dest, mp["thumb"], info["kind"], info["duration"])
    db.x(
        "INSERT INTO media_assets(id, user_id, kind, orig_name, ext, size_bytes, sha256, status, duration, width, height, fps, has_audio, "
        "video_codec, audio_codec, bit_rate, container, has_thumb, has_proxy, meta, created_at) VALUES (?,?,?,?,?,?,?,'ready',?,?,?,?,?,?,?,?,?,?,0,?,?)",
        (asset_id, user["id"], info["kind"], name, ext_store, size, sha.hexdigest(), info["duration"], info["width"], info["height"],
         info["fps"], int(info["has_audio"]), info["video_codec"], info["audio_codec"], info["bit_rate"], info["container"],
         int(has_thumb), db.jdump(info["meta"]), db.now_iso()),
    )
    if project:
        db.x("INSERT OR IGNORE INTO project_assets(project_id, asset_id, added_at) VALUES (?,?,?)", (project["id"], asset_id, db.now_iso()))
        db.x("UPDATE projects SET updated_at = ? WHERE id = ?", (db.now_iso(), project["id"]))
    warnings: list[str] = []
    if info["kind"] == "video":
        mins = info["duration"] / 60
        if mins > lim["max_project_minutes"]:
            warnings.append(f"Video davomiyligi {mins:.0f} daqiqa — loyiha chegarasi {lim['max_project_minutes']} daqiqadan uzun.")
        if media.needs_proxy(info):
            _enqueue(user["id"], project["id"] if project else None, asset_id, "proxy")
            warnings.append("Katta/og'ir format: tahrirlash uchun 720p proxy fonda yaratilmoqda (original saqlanadi).")
    row = dict(db.q1("SELECT * FROM media_assets WHERE id = ?", (asset_id,)))
    return {"ok": True, "asset": asset_public(row), "warnings": warnings}


def _process_upload(path: Path, ext: str) -> dict[str, Any]:
    info = media.inspect(path, ext)
    problem = media.decode_check(path, info["kind"])
    if problem:
        raise media.MediaError(problem)
    return info


def _enqueue(user_id: str, project_id: str | None, asset_id: str | None, kind: str, params: dict | None = None) -> str:
    jid = db.new_id()
    db.x("INSERT INTO analysis_jobs(id, user_id, project_id, asset_id, kind, status, params, created_at) VALUES (?,?,?,?,?,'queued',?,?)",
         (jid, user_id, project_id, asset_id, kind, db.jdump(params or {}), db.now_iso()))
    worker.kick()
    return jid


@router.get("")
def list_assets(kind: str | None = None, q: str | None = None, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    sql = "SELECT * FROM media_assets WHERE user_id = ?"
    args: list[Any] = [user["id"]]
    if kind in ("video", "image", "audio"):
        sql += " AND kind = ?"
        args.append(kind)
    if q:
        sql += " AND orig_name LIKE ?"
        args.append(f"%{q[:60]}%")
    rows = [dict(r) for r in db.q(sql + " ORDER BY created_at DESC LIMIT 500", args)]
    an = worker.load_analyses([r["id"] for r in rows])
    used = storage.usage_bytes(user["id"])
    return {"assets": [asset_public(r, an[r["id"]]) for r in rows], "used_bytes": used, "quota_bytes": _quota_bytes(user)}


@router.get("/{asset_id}")
def get_one(asset_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    a = get_asset(asset_id, user)
    an = worker.load_analyses([a["id"]])[a["id"]]
    pub = asset_public(a, an)
    pub["analysis"] = {k: {"engine": v["engine"], "created_at": v["created_at"]} for k, v in an.items()}
    return pub


@router.get("/{asset_id}/analysis")
def get_analysis(asset_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    a = get_asset(asset_id, user)
    an = worker.load_analyses([a["id"]])[a["id"]]
    if "scenes" in an:  # klientga hash kerak emas
        for s in an["scenes"]["data"].get("scenes", []):
            s.pop("hash", None)
    return {"asset": asset_public(a, an), "analysis": an, "sync": an.get("sync", {}).get("data")}


@router.get("/{asset_id}/thumb")
def thumb(asset_id: str, user: dict[str, Any] = Depends(current_user)):
    a = get_asset(asset_id, user)
    p = worker.asset_paths(a)["thumb"]
    if not a["has_thumb"] or not p.is_file():
        raise HTTPException(404, "Eskiz yo'q.")
    return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@router.get("/{asset_id}/file")
def file(asset_id: str, original: bool = False, user: dict[str, Any] = Depends(current_user)):
    a = get_asset(asset_id, user)
    paths = worker.asset_paths(a)
    path = paths["original"] if (original or a["kind"] != "video") else worker.playback_source(a)
    if not path.is_file():
        raise HTTPException(404, "Fayl diskda topilmadi.")
    mt = {"mp4": "video/mp4", "mov": "video/mp4", "webm": "video/webm", "jpg": "image/jpeg", "png": "image/png",
          "webp": "image/webp", "mp3": "audio/mpeg", "wav": "audio/wav", "m4a": "audio/mp4"}.get(path.suffix.lstrip("."), "application/octet-stream")
    if path.name == "proxy.mp4":
        mt = "video/mp4"
    headers = {"Cache-Control": "private, max-age=600", "X-Content-Type-Options": "nosniff"}
    if original:
        headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{__import__('urllib.parse', fromlist=['quote']).quote(a['orig_name'])}"
    return FileResponse(path, media_type=mt, headers=headers)


@router.get("/{asset_id}/waveform")
async def waveform(asset_id: str, user: dict[str, Any] = Depends(current_user)):
    a = get_asset(asset_id, user)
    if not a["has_audio"]:
        raise HTTPException(404, "Faylda audio yo'q.")
    p = worker.asset_paths(a)
    data = await run_in_threadpool(media.waveform_peaks, p["original"], float(a["duration"] or 0), p["waveform"])
    return JSONResponse(data, headers={"Cache-Control": "private, max-age=3600"})


class AnalyzeIn(BaseModel):
    force: bool = False
    scene_threshold: float = Field(default=0.30, ge=0.1, le=0.7)


@router.post("/{asset_id}/analyze")
def analyze(asset_id: str, body: AnalyzeIn, request: Request, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    rate_limit(request, "analyze", 60, 600, user["id"])
    a = get_asset(asset_id, user)
    if a["kind"] == "image":
        raise HTTPException(422, "Rasm uchun tahlil talab qilinmaydi.")
    busy = db.q1("SELECT id FROM analysis_jobs WHERE asset_id = ? AND kind = 'analyze' AND status IN ('queued','running')", (asset_id,))
    if busy:
        return {"ok": True, "job_id": busy["id"], "already_running": True}
    jid = _enqueue(user["id"], None, asset_id, "analyze", {"scene_threshold": body.scene_threshold})
    return {"ok": True, "job_id": jid}


class TranscribeIn(BaseModel):
    language: str | None = Field(default=None, max_length=8)


@router.post("/{asset_id}/transcribe")
def transcribe(asset_id: str, body: TranscribeIn, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    a = get_asset(asset_id, user)
    ok, st, _ = ai_models.usable("whisper")
    if not ok:
        msg = st.get("message") or st.get("underlying", {}).get("message") or "Whisper mavjud emas"
        raise HTTPException(409, f"Transkripsiya hozir mavjud emas: {msg}")
    if not a["has_audio"]:
        raise HTTPException(422, "Faylda audio yo'q.")
    lang = (body.language or "").strip().lower() or None
    if lang and not lang.isalpha():
        raise HTTPException(422, "Til kodi noto'g'ri.")
    jid = _enqueue(user["id"], None, asset_id, "transcribe", {"language": lang})
    return {"ok": True, "job_id": jid}


@router.get("/jobs/{job_id}")
def job_status(job_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    check_id(job_id)
    j = db.q1("SELECT * FROM analysis_jobs WHERE id = ? AND user_id = ?", (job_id, user["id"]))
    if j is None:
        raise HTTPException(404, "Ish topilmadi.")
    return job_public(dict(j))


def job_public(j: dict[str, Any]) -> dict[str, Any]:
    return {"id": j["id"], "kind": j["kind"], "asset_id": j["asset_id"], "status": j["status"], "progress": j["progress"],
            "stage": j["stage"], "error": j["error"], "log": j["log"][-2000:], "created_at": j["created_at"], "finished_at": j["finished_at"]}


@router.post("/jobs/{job_id}/cancel")
def job_cancel(job_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    check_id(job_id)
    j = db.q1("SELECT * FROM analysis_jobs WHERE id = ? AND user_id = ?", (job_id, user["id"]))
    if j is None:
        raise HTTPException(404, "Ish topilmadi.")
    if j["status"] == "queued":
        db.x("UPDATE analysis_jobs SET status = 'canceled', finished_at = ?, stage = 'Bekor qilindi' WHERE id = ?", (db.now_iso(), job_id))
    elif j["status"] == "running":
        db.x("UPDATE analysis_jobs SET cancel_requested = 1 WHERE id = ?", (job_id,))
    return {"ok": True}


@router.post("/jobs/{job_id}/retry")
def job_retry(job_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    check_id(job_id)
    j = db.q1("SELECT * FROM analysis_jobs WHERE id = ? AND user_id = ?", (job_id, user["id"]))
    if j is None:
        raise HTTPException(404, "Ish topilmadi.")
    if j["status"] not in ("error", "canceled"):
        raise HTTPException(409, "Faqat xato yoki bekor qilingan ishni qayta urinish mumkin.")
    db.x("UPDATE analysis_jobs SET status='queued', error=NULL, cancel_requested=0, attempts=0, finished_at=NULL, stage=NULL WHERE id=?", (job_id,))
    worker.kick()
    return {"ok": True}


@router.get("/{asset_id}/jobs")
def asset_jobs(asset_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    get_asset(asset_id, user)
    rows = db.q("SELECT * FROM analysis_jobs WHERE asset_id = ? ORDER BY created_at DESC LIMIT 10", (asset_id,))
    return {"jobs": [job_public(dict(r)) for r in rows]}


@router.delete("/{asset_id}")
def delete_asset(asset_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    a = get_asset(asset_id, user)
    used = db.q1("SELECT COUNT(*) c FROM timeline_clips WHERE asset_id = ?", (asset_id,))["c"]
    if used:
        raise HTTPException(409, f"Bu fayl timeline'da {used} ta clip'da ishlatilmoqda. Avval clip'larni o'chiring.")
    running = db.q1("SELECT 1 FROM analysis_jobs WHERE asset_id = ? AND status = 'running'", (asset_id,))
    if running:
        raise HTTPException(409, "Fayl hozir qayta ishlanmoqda. Keyinroq urinib ko'ring.")
    with db.tx():
        db.x("DELETE FROM analysis_jobs WHERE asset_id = ?", (asset_id,))
        db.x("DELETE FROM media_assets WHERE id = ?", (asset_id,))
    storage.remove_tree(storage.asset_dir(user["id"], asset_id))
    return {"ok": True}
