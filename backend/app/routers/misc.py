from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .. import db
from ..core import effective_limits
from ..deps import check_id, current_user, rate_limit
from ..services import ai_models, ff, resources
from ..styles import STYLE_BY_ID

router = APIRouter(prefix="/api", tags=["misc"])


@router.get("/health")
def health() -> dict[str, Any]:
    return {"ok": True}


@router.get("/dashboard")
def dashboard(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    uid = user["id"]
    projects = db.q("SELECT id, name, status, style_id, updated_at FROM projects WHERE user_id = ? ORDER BY updated_at DESC LIMIT 6", (uid,))
    renders = db.q("SELECT j.id, j.project_id, j.status, j.progress, j.stage, j.created_at, p.name AS project_name FROM render_jobs j "
                   "JOIN projects p ON p.id = j.project_id WHERE j.user_id = ? ORDER BY j.created_at DESC LIMIT 6", (uid,))
    counts = {
        "projects": db.q1("SELECT COUNT(*) c FROM projects WHERE user_id = ?", (uid,))["c"],
        "assets": db.q1("SELECT COUNT(*) c FROM media_assets WHERE user_id = ?", (uid,))["c"],
        "rendered": db.q1("SELECT COUNT(*) c FROM render_jobs WHERE user_id = ? AND status = 'done'", (uid,))["c"],
        "active_renders": db.q1("SELECT COUNT(*) c FROM render_jobs WHERE user_id = ? AND status IN ('queued','running')", (uid,))["c"],
    }
    activity: list[dict[str, Any]] = []
    for r in db.q("SELECT name, updated_at FROM projects WHERE user_id = ? ORDER BY updated_at DESC LIMIT 5", (uid,)):
        activity.append({"at": r["updated_at"], "text": f"Loyiha yangilandi: {r['name']}"})
    for r in db.q("SELECT orig_name, created_at FROM media_assets WHERE user_id = ? ORDER BY created_at DESC LIMIT 5", (uid,)):
        activity.append({"at": r["created_at"], "text": f"Fayl yuklandi: {r['orig_name']}"})
    for r in db.q("SELECT j.status, j.created_at, p.name FROM render_jobs j JOIN projects p ON p.id=j.project_id WHERE j.user_id=? ORDER BY j.created_at DESC LIMIT 5", (uid,)):
        activity.append({"at": r["created_at"], "text": f"Render ({r['status']}): {r['name']}"})
    activity.sort(key=lambda a: a["at"], reverse=True)
    ai = [{"id": m["id"], "name": m["name"], "usable": m["usable"], "state": m["status"]["state"], "message": m["status"]["message"]}
          for m in ai_models.models_overview()]
    return {"projects": [dict(r) for r in projects], "renders": [dict(r) for r in renders], "counts": counts,
            "activity": activity[:8], "ai": ai, "light_mode": resources.light_mode(),
            "unread": _unread(uid)}


def _unread(uid: str) -> int:
    return db.q1(
        "SELECT COUNT(*) c FROM notifications n WHERE (n.user_id IS NULL OR n.user_id = ?) AND (n.expires_at IS NULL OR n.expires_at > ?) "
        "AND NOT EXISTS (SELECT 1 FROM notification_reads r WHERE r.notification_id = n.id AND r.user_id = ?)",
        (uid, db.now_iso(), uid))["c"]


@router.get("/notifications")
def notifications(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    rows = db.q(
        "SELECT n.*, (SELECT 1 FROM notification_reads r WHERE r.notification_id = n.id AND r.user_id = ?) AS is_read FROM notifications n "
        "WHERE (n.user_id IS NULL OR n.user_id = ?) AND (n.expires_at IS NULL OR n.expires_at > ?) ORDER BY n.created_at DESC LIMIT 50",
        (user["id"], user["id"], db.now_iso()))
    return {"notifications": [{"id": r["id"], "kind": r["kind"], "title": r["title"], "body": r["body"], "created_at": r["created_at"],
                               "read": bool(r["is_read"])} for r in rows]}


@router.post("/notifications/{nid}/read")
def mark_read(nid: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    check_id(nid)
    if db.q1("SELECT 1 FROM notifications WHERE id = ? AND (user_id IS NULL OR user_id = ?)", (nid, user["id"])) is None:
        raise HTTPException(404, "Topilmadi.")
    db.x("INSERT OR IGNORE INTO notification_reads(notification_id, user_id, read_at) VALUES (?,?,?)", (nid, user["id"], db.now_iso()))
    return {"ok": True}


@router.get("/templates")
def templates(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    rows = db.q("SELECT * FROM templates WHERE enabled = 1 ORDER BY builtin DESC, name")
    return {"templates": [{"id": r["id"], "name": r["name"], "description": r["description"], "style_id": r["style_id"],
                           "style_name": STYLE_BY_ID.get(r["style_id"], {}).get("name", r["style_id"]),
                           "settings": db.jload(r["settings"], {})} for r in rows]}


@router.get("/trends")
def trends(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    rows = db.q("SELECT * FROM trends WHERE enabled = 1 ORDER BY category, name")
    last = db.q1("SELECT MAX(updated_at) m FROM trends")["m"]
    return {"trends": [{"id": r["id"], "name": r["name"], "category": r["category"], "description": r["description"],
                        "how_it_works": r["how_it_works"], "engine_support": r["engine_support"], "source": r["source"],
                        "source_url": r["source_url"], "updated_at": r["updated_at"]} for r in rows],
            "auto_update": False,
            "note": "Trendlar katalogi qo'lda yuritiladi (administrator tahrirlaydi). Internetdan avtomatik yangilanish YO'Q.",
            "last_updated": last}


@router.get("/system/status")
def system_status(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    caps = ff.capabilities()
    return {"ffmpeg": {"available": caps["available"], "version": caps.get("version"), "error": caps.get("error"),
                       "h265": bool(caps["encoders"].get("libx265")), "libass": bool(caps["filters"].get("ass"))},
            "light_mode": resources.light_mode(), "ram_total_gb": round(resources.ram_total_gb(), 1), "limits": effective_limits()}


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    history: list[dict[str, str]] = Field(default_factory=list, max_length=10)


ASSISTANT_SYSTEM = (
    "Siz VITRINO AI STUDIO video montaj platformasining yordamchisisiz. O'zbek tilida qisqa va aniq javob bering. "
    "Platforma: media yuklash, tahlil (sahna, sukunat, beat), montaj uslublari, timeline muharriri, FFmpeg render. "
    "Bilmagan narsangizni to'qimang."
)


@router.post("/assistant")
def assistant(body: ChatIn, request: Request, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    rate_limit(request, "assistant", 30, 600, user["id"])
    ok, st, cfg = ai_models.usable("ollama-llm")
    if not ok:
        msg = st.get("message") or st.get("underlying", {}).get("message") or "mavjud emas"
        raise HTTPException(503, f"AI yordamchi hozircha mavjud emas: {msg}")
    msgs = [{"role": h["role"], "content": h["content"][:1000]} for h in body.history if h.get("role") in ("user", "assistant") and h.get("content")]
    msgs.append({"role": "user", "content": body.message})
    try:
        reply = ai_models.ollama_chat(cfg, ASSISTANT_SYSTEM, msgs[-10:], timeout=float(cfg.get("timeout", 90)) + 30)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"Lokal LLM javob bermadi: {str(exc)[:120]}") from exc
    return {"reply": reply, "model": cfg.get("model")}
