from __future__ import annotations

import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .. import db, worker
from ..config import settings
from ..core import DEFAULT_PLATFORM_SETTINGS, all_settings, audit, effective_limits, set_setting
from ..deps import check_id, require_admin, require_staff
from ..services import ai_models, ff, resources
from ..storage import storage
from .auth import delete_user_data

# GET — admin va moderator, o'zgartirish — faqat admin (require_staff ichida tekshiriladi)
router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(require_staff)])


def _page(page: int, size: int = 25) -> tuple[int, int]:
    page = max(1, page)
    return size, (page - 1) * size


@router.get("/overview")
def overview(user: dict = Depends(require_staff)) -> dict[str, Any]:
    c = lambda sql, a=(): db.q1(sql, a)["c"]  # noqa: E731
    stats = {
        "users": c("SELECT COUNT(*) c FROM users"), "users_blocked": c("SELECT COUNT(*) c FROM users WHERE status='blocked'"),
        "users_active_7d": c("SELECT COUNT(*) c FROM users WHERE last_active_at > ?", (_days_ago(7),)),
        "projects": c("SELECT COUNT(*) c FROM projects"), "assets": c("SELECT COUNT(*) c FROM media_assets"),
        "storage_bytes": db.q1("SELECT COALESCE(SUM(size_bytes),0) c FROM media_assets")["c"],
        "renders_total": c("SELECT COUNT(*) c FROM render_jobs"), "renders_done": c("SELECT COUNT(*) c FROM render_jobs WHERE status='done'"),
        "renders_error": c("SELECT COUNT(*) c FROM render_jobs WHERE status='error'"),
        "renders_queued": c("SELECT COUNT(*) c FROM render_jobs WHERE status='queued'"),
        "renders_running": c("SELECT COUNT(*) c FROM render_jobs WHERE status='running'"),
        "analysis_active": c("SELECT COUNT(*) c FROM analysis_jobs WHERE status IN ('queued','running')"),
        "errors_24h": c("SELECT COUNT(*) c FROM error_logs WHERE created_at > ?", (_days_ago(1),)),
        "security_24h": c("SELECT COUNT(*) c FROM security_events WHERE created_at > ?", (_days_ago(1),)),
    }
    signups = [dict(r) for r in db.q("SELECT substr(created_at,1,10) d, COUNT(*) n FROM users WHERE created_at > ? GROUP BY d ORDER BY d", (_days_ago(14),))]
    return {"stats": stats, "signups": signups, "resources": resources.snapshot(),
            "ffmpeg": {k: v for k, v in ff.capabilities().items() if k in ("available", "version", "error")},
            "me_role": user["role"]}


def _days_ago(n: int) -> str:
    import datetime as dt

    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@router.get("/resources")
def res() -> dict[str, Any]:
    return resources.snapshot()


# ----------------------------------------------------------------- foydalanuvchilar

def _user_row(r: sqlite3.Row) -> dict[str, Any]:
    return {"id": r["id"], "email": r["email"], "name": r["name"], "role": r["role"], "status": r["status"],
            "email_verified": bool(r["email_verified"]), "created_at": r["created_at"], "last_login_at": r["last_login_at"],
            "last_active_at": r["last_active_at"], "storage_quota_mb": r["storage_quota_mb"],
            "project_count": r["project_count"], "storage_bytes": r["storage_bytes"]}


@router.get("/users")
def users(q: str = "", status: str = "", role: str = "", page: int = 1) -> dict[str, Any]:
    size, off = _page(page)
    where, args = ["1=1"], []
    if q:
        where.append("(u.email LIKE ? OR u.name LIKE ?)")
        args += [f"%{q[:60]}%"] * 2
    if status in ("active", "blocked"):
        where.append("u.status = ?")
        args.append(status)
    if role in ("user", "moderator", "admin"):
        where.append("u.role = ?")
        args.append(role)
    base = " FROM users u WHERE " + " AND ".join(where)
    total = db.q1("SELECT COUNT(*) c" + base, args)["c"]
    rows = db.q("SELECT u.*, (SELECT COUNT(*) FROM projects p WHERE p.user_id=u.id) project_count, "
                "(SELECT COALESCE(SUM(size_bytes),0) FROM media_assets a WHERE a.user_id=u.id) storage_bytes" + base +
                " ORDER BY u.created_at DESC LIMIT ? OFFSET ?", [*args, size, off])
    return {"users": [_user_row(r) for r in rows], "total": total, "page": page, "page_size": size}


def _target(uid: str) -> dict[str, Any]:
    check_id(uid)
    r = db.q1("SELECT * FROM users WHERE id = ?", (uid,))
    if r is None:
        raise HTTPException(404, "Foydalanuvchi topilmadi.")
    return dict(r)


def _active_admins() -> int:
    return db.q1("SELECT COUNT(*) c FROM users WHERE role='admin' AND status='active'")["c"]


@router.get("/users/{uid}")
def user_detail(uid: str) -> dict[str, Any]:
    u = _target(uid)
    projects = [dict(r) for r in db.q("SELECT id, name, status, style_id, created_at, updated_at, "
                                      "(SELECT COUNT(*) FROM timeline_clips c WHERE c.project_id=projects.id) clips FROM projects WHERE user_id=? ORDER BY updated_at DESC LIMIT 100", (uid,))]
    assets = db.q1("SELECT COUNT(*) c, COALESCE(SUM(size_bytes),0) s FROM media_assets WHERE user_id=?", (uid,))
    sessions = db.q1("SELECT COUNT(*) c FROM sessions WHERE user_id = ?", (uid,))["c"]
    sec = [dict(r) for r in db.q("SELECT kind, ip, created_at FROM security_events WHERE user_id = ? ORDER BY created_at DESC LIMIT 10", (uid,))]
    return {"user": {k: u[k] for k in ("id", "email", "name", "role", "status", "email_verified", "created_at", "last_login_at", "last_active_at", "storage_quota_mb")},
            "projects": projects, "asset_count": assets["c"], "storage_bytes": assets["s"], "active_sessions": sessions, "security": sec}


class UserPatch(BaseModel):
    status: str | None = None
    role: str | None = None
    name: str | None = Field(default=None, min_length=1, max_length=80)
    storage_quota_mb: int | None = Field(default=None, ge=0, le=10_000_000)
    email_verified: bool | None = None


@router.patch("/users/{uid}")
def patch_user(uid: str, body: UserPatch, request: Request, admin: dict = Depends(require_admin)) -> dict[str, Any]:
    u = _target(uid)
    changes: dict[str, Any] = {}
    if body.status is not None:
        if body.status not in ("active", "blocked"):
            raise HTTPException(422, "Holat active yoki blocked bo'lishi kerak.")
        if uid == admin["id"] and body.status == "blocked":
            raise HTTPException(409, "O'zingizni bloklab bo'lmaydi.")
        if body.status == "blocked" and u["role"] == "admin" and _active_admins() <= 1:
            raise HTTPException(409, "Oxirgi faol administratorni bloklab bo'lmaydi.")
        changes["status"] = body.status
    if body.role is not None:
        if body.role not in ("user", "moderator", "admin"):
            raise HTTPException(422, "Rol noto'g'ri.")
        if uid == admin["id"] and body.role != "admin":
            raise HTTPException(409, "O'z rolingizni pasaytirib bo'lmaydi.")
        if u["role"] == "admin" and body.role != "admin" and _active_admins() <= 1:
            raise HTTPException(409, "Oxirgi administratorni pasaytirib bo'lmaydi.")
        changes["role"] = body.role
    if body.name is not None:
        changes["name"] = body.name.strip()
    if body.storage_quota_mb is not None:
        changes["storage_quota_mb"] = body.storage_quota_mb or None
    if body.email_verified is not None:
        changes["email_verified"] = int(body.email_verified)
    if not changes:
        return {"ok": True}
    sets = ", ".join(f"{k} = ?" for k in changes)
    with db.tx():
        db.x(f"UPDATE users SET {sets} WHERE id = ?", (*changes.values(), uid))
        if changes.get("status") == "blocked" or "role" in changes:
            db.x("DELETE FROM sessions WHERE user_id = ?", (uid,))  # kerakli holatlarda sessiya bekor
        audit(admin, "user.update", "user", uid, {"email": u["email"], "changes": changes}, request)
    return {"ok": True}


@router.post("/users/{uid}/revoke-sessions")
def revoke(uid: str, request: Request, admin: dict = Depends(require_admin)) -> dict[str, Any]:
    u = _target(uid)
    db.x("DELETE FROM sessions WHERE user_id = ?", (uid,))
    audit(admin, "user.revoke_sessions", "user", uid, {"email": u["email"]}, request)
    return {"ok": True}


@router.delete("/users/{uid}")
def delete_user(uid: str, request: Request, admin: dict = Depends(require_admin)) -> dict[str, Any]:
    u = _target(uid)
    if uid == admin["id"]:
        raise HTTPException(409, "O'zingizni o'chirib bo'lmaydi.")
    if u["role"] == "admin" and _active_admins() <= 1:
        raise HTTPException(409, "Oxirgi administratorni o'chirib bo'lmaydi.")
    if db.q1("SELECT 1 FROM render_jobs WHERE user_id = ? AND status = 'running'", (uid,)):
        raise HTTPException(409, "Foydalanuvchida render ketmoqda. Avval bekor qiling.")
    audit(admin, "user.delete", "user", uid, {"email": u["email"]}, request)
    delete_user_data(uid)
    return {"ok": True}


# ----------------------------------------------------------------- loyihalar, renderlar

@router.get("/projects")
def projects(q: str = "", page: int = 1) -> dict[str, Any]:
    size, off = _page(page)
    args: list[Any] = []
    where = "1=1"
    if q:
        where = "(p.name LIKE ? OR u.email LIKE ?)"
        args = [f"%{q[:60]}%"] * 2
    total = db.q1(f"SELECT COUNT(*) c FROM projects p JOIN users u ON u.id=p.user_id WHERE {where}", args)["c"]
    rows = db.q(f"SELECT p.id, p.name, p.status, p.style_id, p.updated_at, u.email, u.id uid, "
                f"(SELECT COUNT(*) FROM timeline_clips c WHERE c.project_id=p.id) clips FROM projects p JOIN users u ON u.id=p.user_id "
                f"WHERE {where} ORDER BY p.updated_at DESC LIMIT ? OFFSET ?", [*args, size, off])
    return {"projects": [dict(r) for r in rows], "total": total, "page": page, "page_size": size}


@router.get("/renders")
def renders(status: str = "", page: int = 1) -> dict[str, Any]:
    size, off = _page(page)
    args: list[Any] = []
    where = "1=1"
    if status in ("queued", "running", "done", "error", "canceled"):
        where, args = "j.status = ?", [status]
    total = db.q1(f"SELECT COUNT(*) c FROM render_jobs j WHERE {where}", args)["c"]
    rows = db.q(f"SELECT j.id, j.status, j.progress, j.stage, j.error, j.created_at, j.started_at, j.finished_at, j.attempts, p.name project, u.email "
                f"FROM render_jobs j JOIN projects p ON p.id=j.project_id JOIN users u ON u.id=j.user_id WHERE {where} "
                f"ORDER BY CASE j.status WHEN 'running' THEN 0 WHEN 'queued' THEN 1 ELSE 2 END, j.created_at DESC LIMIT ? OFFSET ?", [*args, size, off])
    return {"renders": [dict(r) for r in rows], "total": total, "page": page, "page_size": size}


@router.post("/renders/{job_id}/cancel")
def admin_cancel_render(job_id: str, request: Request, admin: dict = Depends(require_admin)) -> dict[str, Any]:
    check_id(job_id)
    j = db.q1("SELECT * FROM render_jobs WHERE id = ?", (job_id,))
    if j is None:
        raise HTTPException(404, "Topilmadi.")
    if j["status"] == "queued":
        db.x("UPDATE render_jobs SET status='canceled', finished_at=?, stage='Admin bekor qildi' WHERE id=?", (db.now_iso(), job_id))
    elif j["status"] == "running":
        db.x("UPDATE render_jobs SET cancel_requested=1 WHERE id=?", (job_id,))
    else:
        raise HTTPException(409, "Render allaqachon tugagan.")
    audit(admin, "render.cancel", "render", job_id, {}, request)
    return {"ok": True}


@router.get("/analysis-jobs")
def analysis_jobs(page: int = 1) -> dict[str, Any]:
    size, off = _page(page)
    rows = db.q("SELECT j.id, j.kind, j.status, j.progress, j.stage, j.error, j.created_at, u.email FROM analysis_jobs j JOIN users u ON u.id=j.user_id "
                "ORDER BY j.created_at DESC LIMIT ? OFFSET ?", (size, off))
    return {"jobs": [dict(r) for r in rows]}


# ----------------------------------------------------------------- AI modellar

@router.get("/models")
def models() -> dict[str, Any]:
    return {"models": ai_models.models_overview(), "light_mode": resources.light_mode(), "ram_total_gb": round(resources.ram_total_gb(), 1),
            "whisper_sizes": ai_models.WHISPER_SIZES}


class ModelPatch(BaseModel):
    enabled: bool | None = None
    config: dict[str, Any] | None = None


_ALLOWED_CFG = {"whisper": {"model_size": str, "compute_type": str, "device": str},
                "ollama-llm": {"model": str, "url": str, "timeout": (int, float)}}


@router.patch("/models/{model_id}")
def patch_model(model_id: str, body: ModelPatch, request: Request, admin: dict = Depends(require_admin)) -> dict[str, Any]:
    row = db.q1("SELECT * FROM ai_models WHERE id = ?", (model_id,))
    if row is None:
        raise HTTPException(404, "Model topilmadi.")
    if body.enabled is not None:
        if model_id == "algorithmic-core" and not body.enabled:
            raise HTTPException(409, "Algoritmik yadroni o'chirib bo'lmaydi (platformaning asosi).")
        if model_id == "vision-language" and body.enabled:
            raise HTTPException(409, "Vision-language modul hozircha mavjud emas.")
        db.x("UPDATE ai_models SET enabled = ?, updated_at = ? WHERE id = ?", (int(body.enabled), db.now_iso(), model_id))
    if body.config:
        allowed = _ALLOWED_CFG.get(model_id, {})
        clean = {}
        for k, v in body.config.items():
            if k not in allowed or not isinstance(v, allowed[k]):
                raise HTTPException(422, f"Noma'lum yoki noto'g'ri sozlama: {k}")
            clean[k] = v
        if model_id == "whisper":
            if clean.get("model_size") and clean["model_size"] not in ai_models.WHISPER_SIZES:
                raise HTTPException(422, "Noma'lum model o'lchami.")
            if clean.get("compute_type") and clean["compute_type"] not in ("int8", "int8_float16", "float16", "float32"):
                raise HTTPException(422, "compute_type noto'g'ri.")
            if clean.get("device") and clean["device"] not in ("cpu", "cuda"):
                raise HTTPException(422, "device cpu yoki cuda bo'lishi kerak.")
        if model_id == "ollama-llm" and clean.get("url") and not str(clean["url"]).startswith(("http://127.0.0.1", "http://localhost", "http://[::1]")):
            raise HTTPException(422, "Xavfsizlik uchun Ollama manzili faqat lokal (127.0.0.1/localhost) bo'lishi mumkin.")
        ai_models.set_model_config(model_id, clean)
    audit(admin, "model.update", "model", model_id, {"enabled": body.enabled, "config": body.config}, request)
    return {"ok": True}


class DownloadIn(BaseModel):
    size: str = "base"


@router.post("/models/whisper/download")
def download_whisper(body: DownloadIn, request: Request, admin: dict = Depends(require_admin)) -> dict[str, Any]:
    if body.size not in ai_models.WHISPER_SIZES:
        raise HTTPException(422, "Noma'lum model o'lchami.")
    if resources.light_mode() and body.size not in ai_models.LIGHT_ALLOWED_WHISPER:
        raise HTTPException(409, f"'{body.size}' yengil rejim uchun juda og'ir. tiny/base/small ni tanlang.")
    if not ai_models.whisper_installed():
        raise HTTPException(409, "faster-whisper o'rnatilmagan: `pip install -r requirements-ai.txt`")
    jid = db.new_id()
    db.x("INSERT INTO analysis_jobs(id, user_id, kind, status, params, created_at) VALUES (?,?, 'model_download','queued',?,?)",
         (jid, admin["id"], db.jdump({"size": body.size}), db.now_iso()))
    worker.kick()
    audit(admin, "model.download", "model", "whisper", {"size": body.size}, request)
    return {"ok": True, "job_id": jid, "message": "Yuklash boshlandi (internet kerak). Jarayonni 'AI ishlar' bo'limida kuzating."}


# ----------------------------------------------------------------- jurnallar

@router.get("/errors")
def errors(page: int = 1) -> dict[str, Any]:
    size, off = _page(page, 30)
    rows = db.q("SELECT * FROM error_logs ORDER BY created_at DESC LIMIT ? OFFSET ?", (size, off))
    return {"errors": [dict(r) for r in rows], "total": db.q1("SELECT COUNT(*) c FROM error_logs")["c"]}


@router.get("/security")
def security(page: int = 1, kind: str = "") -> dict[str, Any]:
    size, off = _page(page, 40)
    args: list[Any] = []
    where = "1=1"
    if kind:
        where, args = "kind = ?", [kind[:40]]
    rows = db.q(f"SELECT * FROM security_events WHERE {where} ORDER BY created_at DESC LIMIT ? OFFSET ?", [*args, size, off])
    summary = [dict(r) for r in db.q("SELECT kind, COUNT(*) n FROM security_events WHERE created_at > ? GROUP BY kind ORDER BY n DESC", (_days_ago(7),))]
    return {"events": [dict(r) for r in rows], "summary_7d": summary}


@router.get("/audit")
def audit_log(page: int = 1) -> dict[str, Any]:
    size, off = _page(page, 40)
    rows = db.q("SELECT * FROM admin_audit_logs ORDER BY created_at DESC LIMIT ? OFFSET ?", (size, off))
    return {"logs": [{**dict(r), "details": db.jload(r["details"], {})} for r in rows]}


# ----------------------------------------------------------------- platforma sozlamalari

@router.get("/settings")
def get_settings() -> dict[str, Any]:
    return {"settings": all_settings(), "effective": effective_limits(), "defaults": DEFAULT_PLATFORM_SETTINGS}


class SettingsPatch(BaseModel):
    values: dict[str, Any]


_SETTING_TYPES: dict[str, Any] = {
    "site_name": str, "registration_open": bool, "require_email_verification": (bool, type(None)), "maintenance_mode": bool,
    "max_upload_mb": (int, type(None)), "max_project_minutes": (int, type(None)), "user_quota_mb": (int, type(None)),
    "max_concurrent_renders": int, "allow_4k": bool, "admin_media_access": bool, "light_mode_forced": (bool, type(None)),
}


@router.patch("/settings")
def patch_settings(body: SettingsPatch, request: Request, admin: dict = Depends(require_admin)) -> dict[str, Any]:
    for k, v in body.values.items():
        t = _SETTING_TYPES.get(k)
        if t is None:
            raise HTTPException(422, f"Noma'lum sozlama: {k}")
        if not isinstance(v, t) or (isinstance(v, bool) and t is int):
            raise HTTPException(422, f"'{k}' qiymati noto'g'ri turda.")
        if k == "max_upload_mb" and v is not None and not 1 <= v <= 102400:
            raise HTTPException(422, "max_upload_mb 1..102400 bo'lishi kerak.")
        if k == "max_project_minutes" and v is not None and not 1 <= v <= 45:
            raise HTTPException(422, "Maksimal loyiha davomiyligi 1..45 daqiqa.")
        if k == "max_concurrent_renders" and not 1 <= v <= 8:
            raise HTTPException(422, "Bir vaqtdagi renderlar 1..8.")
    with db.tx():
        for k, v in body.values.items():
            set_setting(k, v, admin["email"])
        audit(admin, "settings.update", "settings", None, body.values, request)
    return {"ok": True, "effective": effective_limits()}


# ----------------------------------------------------------------- e'lonlar

class NotifIn(BaseModel):
    title: str = Field(min_length=1, max_length=140)
    body: str = Field(default="", max_length=3000)
    kind: str = "announcement"
    user_id: str | None = None
    expires_days: int | None = Field(default=None, ge=1, le=365)


@router.get("/notifications")
def admin_notifs() -> dict[str, Any]:
    rows = db.q("SELECT n.*, (SELECT COUNT(*) FROM notification_reads r WHERE r.notification_id=n.id) reads FROM notifications n ORDER BY created_at DESC LIMIT 100")
    return {"notifications": [dict(r) for r in rows]}


@router.post("/notifications")
def create_notif(body: NotifIn, request: Request, admin: dict = Depends(require_admin)) -> dict[str, Any]:
    if body.kind not in ("announcement", "news", "system"):
        raise HTTPException(422, "Tur noto'g'ri.")
    if body.user_id:
        _target(body.user_id)
    exp = None
    if body.expires_days:
        import datetime as dt

        exp = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=body.expires_days)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    nid = db.new_id()
    db.x("INSERT INTO notifications(id, user_id, kind, title, body, created_by, created_at, expires_at) VALUES (?,?,?,?,?,?,?,?)",
         (nid, body.user_id, body.kind, body.title.strip(), body.body.strip(), admin["email"], db.now_iso(), exp))
    audit(admin, "notification.create", "notification", nid, {"title": body.title, "kind": body.kind}, request)
    return {"ok": True, "id": nid}


@router.delete("/notifications/{nid}")
def delete_notif(nid: str, request: Request, admin: dict = Depends(require_admin)) -> dict[str, Any]:
    check_id(nid)
    db.x("DELETE FROM notifications WHERE id = ?", (nid,))
    audit(admin, "notification.delete", "notification", nid, {}, request)
    return {"ok": True}


# ----------------------------------------------------------------- shablonlar va trendlar

class TemplateIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    style_id: str
    settings: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True


def _check_tpl(b: TemplateIn) -> None:
    from ..styles import STYLE_BY_ID

    if b.style_id not in STYLE_BY_ID:
        raise HTTPException(422, "Noma'lum uslub.")
    s = b.settings
    for k in s:
        if k not in ("width", "height", "fps", "target_duration"):
            raise HTTPException(422, f"Shablon sozlamasi noto'g'ri: {k}")
    if "fps" in s and s["fps"] not in (24, 25, 30, 50, 60):
        raise HTTPException(422, "FPS noto'g'ri.")
    for k in ("width", "height"):
        if k in s and not (isinstance(s[k], int) and 240 <= s[k] <= 7680):
            raise HTTPException(422, f"{k} noto'g'ri.")


@router.get("/templates")
def admin_templates() -> dict[str, Any]:
    return {"templates": [{**dict(r), "settings": db.jload(r["settings"], {})} for r in db.q("SELECT * FROM templates ORDER BY builtin DESC, name")]}


@router.post("/templates")
def create_template(body: TemplateIn, request: Request, admin: dict = Depends(require_admin)) -> dict[str, Any]:
    _check_tpl(body)
    tid = db.new_id()
    ts = db.now_iso()
    db.x("INSERT INTO templates(id,name,description,style_id,settings,enabled,builtin,created_at,updated_at) VALUES (?,?,?,?,?,?,0,?,?)",
         (tid, body.name.strip(), body.description, body.style_id, db.jdump(body.settings), int(body.enabled), ts, ts))
    audit(admin, "template.create", "template", tid, {"name": body.name}, request)
    return {"ok": True, "id": tid}


@router.put("/templates/{tid}")
def update_template(tid: str, body: TemplateIn, request: Request, admin: dict = Depends(require_admin)) -> dict[str, Any]:
    _check_tpl(body)
    if db.q1("SELECT 1 FROM templates WHERE id = ?", (tid,)) is None:
        raise HTTPException(404, "Shablon topilmadi.")
    db.x("UPDATE templates SET name=?, description=?, style_id=?, settings=?, enabled=?, updated_at=? WHERE id=?",
         (body.name.strip(), body.description, body.style_id, db.jdump(body.settings), int(body.enabled), db.now_iso(), tid))
    audit(admin, "template.update", "template", tid, {"name": body.name}, request)
    return {"ok": True}


@router.delete("/templates/{tid}")
def delete_template(tid: str, request: Request, admin: dict = Depends(require_admin)) -> dict[str, Any]:
    db.x("DELETE FROM templates WHERE id = ?", (tid,))
    audit(admin, "template.delete", "template", tid, {}, request)
    return {"ok": True}


class TrendIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    category: str = Field(default="", max_length=60)
    description: str = Field(default="", max_length=1000)
    how_it_works: str = Field(default="", max_length=2000)
    engine_support: str = "no"
    source_url: str | None = Field(default=None, max_length=300)
    enabled: bool = True


@router.get("/trends")
def admin_trends() -> dict[str, Any]:
    return {"trends": [dict(r) for r in db.q("SELECT * FROM trends ORDER BY category, name")]}


@router.post("/trends")
def create_trend(body: TrendIn, request: Request, admin: dict = Depends(require_admin)) -> dict[str, Any]:
    if body.engine_support not in ("yes", "partial", "no"):
        raise HTTPException(422, "engine_support: yes/partial/no")
    tid = db.new_id()
    ts = db.now_iso()
    db.x("INSERT INTO trends(id,name,category,description,how_it_works,engine_support,source,source_url,enabled,updated_by,created_at,updated_at) VALUES (?,?,?,?,?,?, 'manual',?,?,?,?,?)",
         (tid, body.name.strip(), body.category, body.description, body.how_it_works, body.engine_support, body.source_url, int(body.enabled), admin["email"], ts, ts))
    audit(admin, "trend.create", "trend", tid, {"name": body.name}, request)
    return {"ok": True, "id": tid}


@router.put("/trends/{tid}")
def update_trend(tid: str, body: TrendIn, request: Request, admin: dict = Depends(require_admin)) -> dict[str, Any]:
    if body.engine_support not in ("yes", "partial", "no"):
        raise HTTPException(422, "engine_support: yes/partial/no")
    if db.q1("SELECT 1 FROM trends WHERE id = ?", (tid,)) is None:
        raise HTTPException(404, "Trend topilmadi.")
    db.x("UPDATE trends SET name=?, category=?, description=?, how_it_works=?, engine_support=?, source_url=?, enabled=?, updated_by=?, updated_at=? WHERE id=?",
         (body.name.strip(), body.category, body.description, body.how_it_works, body.engine_support, body.source_url, int(body.enabled), admin["email"], db.now_iso(), tid))
    audit(admin, "trend.update", "trend", tid, {"name": body.name}, request)
    return {"ok": True}


@router.delete("/trends/{tid}")
def delete_trend(tid: str, request: Request, admin: dict = Depends(require_admin)) -> dict[str, Any]:
    db.x("DELETE FROM trends WHERE id = ?", (tid,))
    audit(admin, "trend.delete", "trend", tid, {}, request)
    return {"ok": True}


# ----------------------------------------------------------------- saqlash hajmi

@router.get("/storage")
def storage_overview() -> dict[str, Any]:
    rows = db.q("SELECT u.id, u.email, COALESCE(SUM(a.size_bytes),0) assets, COUNT(a.id) n FROM users u LEFT JOIN media_assets a ON a.user_id=u.id GROUP BY u.id ORDER BY assets DESC LIMIT 100")
    out_rows = {r["user_id"]: r["s"] for r in db.q("SELECT user_id, COALESCE(SUM(size_bytes),0) s FROM render_outputs GROUP BY user_id")}
    users = [{"id": r["id"], "email": r["email"], "assets_bytes": r["assets"], "asset_count": r["n"], "renders_bytes": out_rows.get(r["id"], 0)} for r in rows]
    s = settings()
    tmp = sum(p.stat().st_size for p in s.tmp_dir.rglob("*") if p.is_file()) if s.tmp_dir.exists() else 0
    du = shutil.disk_usage(s.data_dir)
    return {"users": users, "tmp_bytes": tmp, "disk_free_gb": round(du.free / 1024 ** 3, 1), "disk_total_gb": round(du.total / 1024 ** 3, 1),
            "db_bytes": s.db_path.stat().st_size if s.db_path.exists() else 0}


@router.post("/storage/cleanup")
def storage_cleanup(request: Request, admin: dict = Depends(require_admin)) -> dict[str, Any]:
    """Xavfsiz tozalash: eski tmp fayllar, bazada yo'q asset papkalari va tugagan renderlarning ish papkalari."""
    s = settings()
    freed = 0
    removed = {"tmp": 0, "orphan_assets": 0, "stale_work": 0}
    now = time.time()
    if s.tmp_dir.exists():
        for p in s.tmp_dir.iterdir():
            try:
                if now - p.stat().st_mtime > 3600:
                    size = sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.is_dir() else p.stat().st_size
                    shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink(missing_ok=True)
                    freed += size
                    removed["tmp"] += 1
            except OSError:
                continue
    if s.users_dir.exists():
        known = {r["id"] for r in db.q("SELECT id FROM media_assets")}
        for udir in s.users_dir.iterdir():
            adir = udir / "assets"
            if adir.is_dir():
                for d in adir.iterdir():
                    if d.is_dir() and d.name not in known:
                        # tez-tez yuklash paytida paydo bo'ladi: 1 soatdan eskilarigina
                        if now - d.stat().st_mtime > 3600:
                            freed += sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
                            shutil.rmtree(d, ignore_errors=True)
                            removed["orphan_assets"] += 1
        for r in db.q("SELECT id, user_id, project_id FROM render_jobs WHERE status IN ('done','error','canceled')"):
            try:
                w = storage.render_dir(r["user_id"], r["project_id"], r["id"]) / "work"
            except Exception:  # noqa: BLE001
                continue
            if w.is_dir() and r and db.q1("SELECT status FROM render_jobs WHERE id=?", (r["id"],))["status"] == "done":
                freed += sum(f.stat().st_size for f in w.rglob("*") if f.is_file())
                shutil.rmtree(w, ignore_errors=True)
                removed["stale_work"] += 1
    audit(admin, "storage.cleanup", "storage", None, {"freed_bytes": freed, **removed}, request)
    return {"ok": True, "freed_bytes": freed, "removed": removed}


# ----------------------------------------------------------------- backup

def _backup_name() -> str:
    return time.strftime("vitrino-db-%Y%m%d-%H%M%S.sqlite")


@router.get("/backups")
def backups() -> dict[str, Any]:
    d = settings().backups_dir
    files = sorted(d.glob("*.sqlite"), reverse=True) if d.exists() else []
    return {"backups": [{"name": f.name, "size_bytes": f.stat().st_size, "created": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(f.stat().st_mtime))} for f in files],
            "restore_note": "Tiklash xavfsizlik uchun faqat serverda amalga oshiriladi: `python manage.py restore <fayl>` (README'ga qarang). Media fayllar zaxirasi — data/users papkasini nusxalash."}


@router.post("/backups")
def create_backup(request: Request, admin: dict = Depends(require_admin)) -> dict[str, Any]:
    d = settings().backups_dir
    d.mkdir(parents=True, exist_ok=True)
    dest = d / _backup_name()
    src = db.conn()
    dst = sqlite3.connect(str(dest))
    try:
        src.backup(dst)  # ishlayotgan bazadan izchil nusxa
    finally:
        dst.close()
    chk = sqlite3.connect(str(dest))
    try:
        ok = chk.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        chk.close()
    if not ok:
        dest.unlink(missing_ok=True)
        raise HTTPException(500, "Zaxira nusxa tekshiruvdan o'tmadi.")
    audit(admin, "backup.create", "backup", dest.name, {"size": dest.stat().st_size}, request)
    return {"ok": True, "name": dest.name, "size_bytes": dest.stat().st_size}


def _backup_path(name: str) -> Path:
    if "/" in name or "\\" in name or not name.endswith(".sqlite") or not name.startswith("vitrino-db-"):
        raise HTTPException(404, "Topilmadi.")
    p = (settings().backups_dir / name).resolve()
    if p.parent != settings().backups_dir.resolve() or not p.is_file():
        raise HTTPException(404, "Topilmadi.")
    return p


@router.get("/backups/{name}/download")
def download_backup(name: str, request: Request, admin: dict = Depends(require_admin)):
    p = _backup_path(name)
    audit(admin, "backup.download", "backup", name, {}, request)
    return FileResponse(p, media_type="application/octet-stream", filename=name)


@router.delete("/backups/{name}")
def delete_backup(name: str, request: Request, admin: dict = Depends(require_admin)) -> dict[str, Any]:
    p = _backup_path(name)
    p.unlink()
    audit(admin, "backup.delete", "backup", name, {}, request)
    return {"ok": True}
