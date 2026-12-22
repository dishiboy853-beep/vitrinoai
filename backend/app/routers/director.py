from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .. import db, timeline as tl, worker
from ..core import effective_limits
from ..deps import check_id, current_user, get_project, rate_limit
from ..director import planner
from ..services import ai_models, resources
from ..styles import GRADES, IMPLEMENTED, NOT_AVAILABLE, STYLES, STYLE_BY_ID, TRANSITIONS
from .media import _enqueue, job_public

router = APIRouter(prefix="/api", tags=["director"])


@router.get("/director/styles")
def styles(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    return {"styles": STYLES, "grades": {k: v["name"] for k, v in GRADES.items()}, "transitions": TRANSITIONS,
            "implemented": IMPLEMENTED, "not_available": NOT_AVAILABLE}


@router.get("/director/engine")
def engine_status(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """Qaysi imkoniyat HAQIQATDA mavjudligi (foydalanuvchiga ochiq ko'rsatiladi)."""
    models = ai_models.models_overview()
    return {"light_mode": resources.light_mode(), "ram_total_gb": round(resources.ram_total_gb(), 1),
            "models": [{"id": m["id"], "name": m["name"], "kind": m["kind"], "enabled": m["enabled"], "usable": m["usable"],
                        "state": m["status"]["state"], "message": m["status"]["message"], "license": m["license"]} for m in models],
            "limits": effective_limits()}


@router.get("/projects/{project_id}/analysis-status")
def analysis_status(project_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    p = get_project(project_id, user)
    assets = [dict(r) for r in db.q("SELECT a.* FROM media_assets a JOIN project_assets pa ON pa.asset_id=a.id WHERE pa.project_id=? ORDER BY pa.added_at", (p["id"],))]
    an = worker.load_analyses([a["id"] for a in assets])
    out = []
    for a in assets:
        j = db.q1("SELECT * FROM analysis_jobs WHERE asset_id = ? AND kind IN ('analyze','proxy','transcribe') ORDER BY created_at DESC LIMIT 1", (a["id"],))
        need = {"video": ["scenes"], "audio": ["audio"], "image": []}[a["kind"]]
        out.append({"asset_id": a["id"], "name": a["orig_name"], "kind": a["kind"], "analyses": sorted(an[a["id"]].keys()),
                    "ready": all(k in an[a["id"]] for k in need), "job": job_public(dict(j)) if j else None})
    return {"assets": out, "all_ready": all(x["ready"] for x in out) if out else False}


class AnalyzeProjectIn(BaseModel):
    force: bool = False


@router.post("/projects/{project_id}/analyze")
def analyze_project(project_id: str, body: AnalyzeProjectIn, request: Request, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    rate_limit(request, "analyze", 60, 600, user["id"])
    p = get_project(project_id, user)
    assets = [dict(r) for r in db.q("SELECT a.* FROM media_assets a JOIN project_assets pa ON pa.asset_id=a.id WHERE pa.project_id=?", (p["id"],))]
    an = worker.load_analyses([a["id"] for a in assets])
    started = []
    for a in assets:
        if a["kind"] == "image":
            continue
        need = "scenes" if a["kind"] == "video" else "audio"
        if need in an[a["id"]] and not body.force:
            continue
        busy = db.q1("SELECT id FROM analysis_jobs WHERE asset_id = ? AND kind='analyze' AND status IN ('queued','running')", (a["id"],))
        if busy:
            started.append(busy["id"])
            continue
        started.append(_enqueue(user["id"], p["id"], a["id"], "analyze"))
    return {"ok": True, "jobs": started, "message": "Tahlil boshlandi." if started else "Barcha fayllar allaqachon tahlil qilingan."}


class PlanIn(BaseModel):
    style_id: str = Field(max_length=40)
    prompt: str = Field(default="", max_length=2000)
    variants: int = Field(default=1, ge=1, le=3)
    target_duration: float | None = Field(default=None, ge=3, le=2700)
    title_text: str = Field(default="", max_length=120)
    cta_text: str = Field(default="", max_length=120)
    music_asset_id: str | None = Field(default=None, max_length=64)
    grade: str | None = Field(default=None, max_length=20)
    transition: str | None = Field(default=None, max_length=12)


LLM_SYSTEM = (
    "Siz video montaj yordamchisisiz. Foydalanuvchi so'rovidan FAQAT JSON qaytaring: "
    '{"target_duration": son soniyada yoki null, "pace": "fast"|"medium"|"slow", "subtitles": true|false, '
    '"beat_sync": true|false, "slowmo": true|false, "strict_quality": true|false, '
    '"grade": "none"|"cinematic"|"vivid"|"soft"|"warm"|"cool"|"commercial"|"bw"|"dramatic"|null}. '
    "Hech narsa to'qimang: so'rovda aytilmagan narsani null yoki false qiling."
)


def _parse_prompt(prompt: str) -> tuple[dict[str, Any], str, list[str]]:
    notes: list[str] = []
    parsed = planner.parse_prompt_keywords(prompt)
    engine = "keywords"
    if prompt.strip():
        ok, st, cfg = ai_models.usable("ollama-llm")
        if ok:
            try:
                raw = ai_models.ollama_generate_json(cfg, LLM_SYSTEM, prompt, timeout=float(cfg.get("timeout", 90)))
                llm = planner.sanitize_llm_options(raw)
                for k, v in llm.items():
                    parsed.setdefault(k, v)  # kalit so'zlar aniq aytgan narsa ustun
                engine = f"ollama:{cfg.get('model')}"
            except Exception as exc:  # noqa: BLE001
                notes.append(f"Lokal LLM javob bermadi ({str(exc)[:80]}); kalit so'zlar tahlili ishlatildi.")
        else:
            state = st.get("state")
            if state != "disabled":
                notes.append(f"Lokal LLM mavjud emas ({st.get('message')}); prompt kalit so'zlar orqali tahlil qilindi.")
    if parsed.get("language") and parsed["language"] != "en":
        pass
    return parsed, engine, notes


@router.post("/projects/{project_id}/plans")
def make_plans(project_id: str, body: PlanIn, request: Request, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    rate_limit(request, "plans", 40, 600, user["id"])
    p = get_project(project_id, user)
    if body.style_id not in STYLE_BY_ID:
        raise HTTPException(422, "Noma'lum uslub.")
    if body.grade and body.grade not in GRADES:
        raise HTTPException(422, "Noma'lum rang uslubi.")
    assets = [dict(r) for r in db.q("SELECT a.* FROM media_assets a JOIN project_assets pa ON pa.asset_id=a.id WHERE pa.project_id=? AND a.status='ready' ORDER BY pa.added_at", (p["id"],))]
    if not assets:
        raise HTTPException(422, "Loyihaga fayl biriktirilmagan.")
    analyses = worker.load_analyses([a["id"] for a in assets])
    parsed, engine, notes = _parse_prompt(body.prompt)
    options = {"parsed": parsed, "prompt_engine": engine, "target_duration": body.target_duration, "title_text": body.title_text,
               "cta_text": body.cta_text, "music_asset_id": body.music_asset_id, "grade": body.grade, "transition": body.transition,
               "seed": int(db.now_iso()[17:19]) + 1}
    max_s = effective_limits()["max_project_minutes"] * 60.0
    variants = planner.VARIANTS[: body.variants]
    group = db.new_id()
    results = []
    for v in variants:
        try:
            plan = planner.build_plan(body.style_id, assets, analyses, options, v, db.new_id, max_s)
        except planner.PlanError as exc:
            raise HTTPException(422, str(exc)) from exc
        try:  # Edit Decision Engine: reja ham tekshiruvdan o'tishi shart
            clips, warns = tl.prepare(p, plan["clips"])
        except tl.TimelineError as exc:
            raise HTTPException(500, detail={"message": "Reja ichki tekshiruvdan o'tmadi (xatolik hisobotga yozildi).", "errors": exc.errors[:10]}) from exc
        plan["clips"] = clips
        plan["warnings"] = notes + plan["warnings"] + warns
        plan["prompt_engine"] = engine
        plan["parsed_prompt"] = parsed
        plan["settings_used"] = {"target_duration": options["target_duration"], "grade": body.grade}
        pid = db.new_id()
        db.x("INSERT INTO edit_plans(id, project_id, user_id, group_id, variant, style_id, prompt, engine, plan, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
             (pid, p["id"], user["id"], group, v["key"], body.style_id, body.prompt, engine, db.jdump(plan), db.now_iso()))
        results.append({"id": pid, **plan})
    db.x("UPDATE projects SET style_id = ?, updated_at = ? WHERE id = ?", (body.style_id, db.now_iso(), p["id"]))
    return {"ok": True, "group_id": group, "plans": results}


@router.get("/projects/{project_id}/plans")
def list_plans(project_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    p = get_project(project_id, user)
    rows = db.q("SELECT * FROM edit_plans WHERE project_id = ? ORDER BY created_at DESC LIMIT 12", (p["id"],))
    return {"plans": [{"id": r["id"], "group_id": r["group_id"], "variant": r["variant"], "style_id": r["style_id"], "prompt": r["prompt"],
                       "engine": r["engine"], "created_at": r["created_at"], "applied_at": r["applied_at"],
                       **{k: v for k, v in db.jload(r["plan"], {}).items() if k != "clips"},
                       "clip_count": len(db.jload(r["plan"], {}).get("clips", []))} for r in rows]}


class ApplyIn(BaseModel):
    expected_rev: int | None = None


@router.post("/projects/{project_id}/plans/{plan_id}/apply")
def apply_plan(project_id: str, plan_id: str, body: ApplyIn, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    p = get_project(project_id, user)
    check_id(plan_id)
    row = db.q1("SELECT * FROM edit_plans WHERE id = ? AND project_id = ?", (plan_id, p["id"]))
    if row is None:
        raise HTTPException(404, "Reja topilmadi.")
    plan = db.jload(row["plan"], {})
    try:
        clips, warns = tl.prepare(p, plan["clips"])  # fayllar o'chirilgan bo'lishi mumkin — qayta tekshiramiz
        rev = tl.save_clips(p, clips, body.expected_rev)
    except tl.TimelineError as exc:
        raise HTTPException(422, detail={"message": "Reja endi yaroqsiz (fayllar o'zgargan?).", "errors": exc.errors[:20]}) from exc
    except tl.RevisionConflict as exc:
        raise HTTPException(409, detail={"message": "Timeline boshqa joyda o'zgartirilgan.", "current_rev": exc.current}) from exc
    db.x("UPDATE edit_plans SET applied_at = ? WHERE id = ?", (db.now_iso(), plan_id))
    db.x("UPDATE projects SET style_id = ? WHERE id = ?", (row["style_id"], p["id"]))
    return {"ok": True, "rev": rev, "warnings": warns}
