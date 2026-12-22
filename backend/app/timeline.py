"""Edit Decision Engine: timeline JSON ni me'yorlash, TEKSHIRISH va ma'lumotlar bazasiga saqlash.

Noto'g'ri vaqt, mavjud bo'lmagan fayl yoki yaroqsiz parametr hech qachon renderga yetib bormaydi.
"""
from __future__ import annotations

import math
from typing import Any

from . import db
from .core import effective_limits
from .styles import GRADES, TRANSITIONS

TRACKS = ["V1", "V2", "I1", "T1", "S1", "A1", "A2"]
TRACK_KINDS = {
    "V1": {"video", "image"}, "V2": {"video", "image"}, "I1": {"image"},
    "T1": {"text"}, "S1": {"subtitle"}, "A1": {"audio"}, "A2": {"audio"},
}
LAYER_ORDER = ["V1", "V2", "I1"]  # pastdan yuqoriga
MAX_CLIPS = 5000
EPS = 0.001

DEFAULT_SETTINGS = {"width": 1920, "height": 1080, "fps": 30}
DEFAULT_EFFECTS = {"brightness": 0.0, "contrast": 1.0, "saturation": 1.0, "grade": "none", "crop": None,
                   "rotate": 0.0, "scale": 1.0, "pos_x": 0.0, "pos_y": 0.0}
DEFAULT_SUB_STYLE = {"font": "Arial", "size": 56, "color": "#FFFFFF", "bg": "#000000", "bg_opacity": 0.55,
                     "position": "bottom", "animation": "none", "bold": True, "outline": 2}


class TimelineError(Exception):
    def __init__(self, errors: list[dict[str, Any]]) -> None:
        super().__init__("; ".join(e["message"] for e in errors[:3]))
        self.errors = errors


def _num(v: Any, default: float, name: str, errs: list, cid: str | None, lo: float | None = None, hi: float | None = None) -> float:
    if v is None:
        return default
    try:
        f = float(v)
    except (TypeError, ValueError):
        errs.append({"clip": cid, "field": name, "message": f"'{name}' son bo'lishi kerak."})
        return default
    if not math.isfinite(f):
        errs.append({"clip": cid, "field": name, "message": f"'{name}' yaroqsiz qiymat."})
        return default
    if (lo is not None and f < lo - 1e-9) or (hi is not None and f > hi + 1e-9):
        errs.append({"clip": cid, "field": name, "message": f"'{name}' {lo}..{hi} oralig'ida bo'lishi kerak (hozir {f:g})."})
        return default  # keyingi hisob-kitoblar (masalan bo'lish) buzilmasligi uchun xavfsiz qiymat
    return f


def normalize_clips(raw_clips: list[dict[str, Any]], assets: dict[str, dict[str, Any]], settings: dict[str, Any],
                    max_seconds: float | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """(me'yorlangan clip'lar, xatolar, ogohlantirishlar). Xato bo'lsa saqlash/render qilinmaydi."""
    errs: list[dict[str, Any]] = []
    warns: list[str] = []
    out: list[dict[str, Any]] = []
    if not isinstance(raw_clips, list):
        return [], [{"clip": None, "field": "clips", "message": "clips ro'yxat bo'lishi kerak."}], []
    if len(raw_clips) > MAX_CLIPS:
        return [], [{"clip": None, "field": "clips", "message": f"Clip'lar soni {MAX_CLIPS} dan oshmasligi kerak."}], []
    width = int(settings.get("width", 1920))
    seen: set[str] = set()
    for i, rc in enumerate(raw_clips):
        if not isinstance(rc, dict):
            errs.append({"clip": None, "field": "clip", "message": f"{i + 1}-clip noto'g'ri formatda."})
            continue
        cid = str(rc.get("id") or db.new_id())
        if len(cid) > 64 or cid in seen:
            cid = db.new_id()
        seen.add(cid)
        track = rc.get("track")
        kind = rc.get("kind")
        if track not in TRACKS:
            errs.append({"clip": cid, "field": "track", "message": f"Noma'lum trek: {track}"})
            continue
        if kind not in TRACK_KINDS[track]:
            errs.append({"clip": cid, "field": "kind", "message": f"'{track}' trekiga '{kind}' turidagi clip qo'yib bo'lmaydi."})
            continue
        c: dict[str, Any] = {"id": cid, "track": track, "kind": kind, "label": str(rc.get("label") or "")[:120] or None}
        c["tl_start"] = _num(rc.get("tl_start"), 0.0, "tl_start", errs, cid, 0, 86400)
        c["speed"] = _num(rc.get("speed"), 1.0, "speed", errs, cid, 0.25, 4.0)
        c["volume"] = _num(rc.get("volume"), 1.0, "volume", errs, cid, 0.0, 4.0)
        c["fade_in"] = _num(rc.get("fade_in"), 0.0, "fade_in", errs, cid, 0.0, 600)
        c["fade_out"] = _num(rc.get("fade_out"), 0.0, "fade_out", errs, cid, 0.0, 600)
        asset_id = rc.get("asset_id")
        c["asset_id"] = None
        c["src_in"] = 0.0
        c["src_out"] = 0.0
        if kind in ("video", "audio", "image"):
            a = assets.get(str(asset_id)) if asset_id else None
            if a is None:
                errs.append({"clip": cid, "field": "asset_id", "message": "Fayl topilmadi yoki sizga tegishli emas."})
                continue
            if a["kind"] != kind:
                errs.append({"clip": cid, "field": "asset_id", "message": f"Fayl turi mos emas ({a['kind']} ≠ {kind})."})
                continue
            if a.get("status") != "ready":
                errs.append({"clip": cid, "field": "asset_id", "message": "Fayl yaroqsiz holatda."})
                continue
            c["asset_id"] = a["id"]
            if kind == "audio" and not a.get("has_audio"):
                errs.append({"clip": cid, "field": "asset_id", "message": "Faylda audio yo'q."})
                continue
        if kind in ("video", "audio"):
            a = assets[c["asset_id"]]
            dur = float(a.get("duration") or 0)
            c["src_in"] = _num(rc.get("src_in"), 0.0, "src_in", errs, cid, 0.0, None)
            c["src_out"] = _num(rc.get("src_out"), dur, "src_out", errs, cid, 0.0, None)
            if c["src_out"] <= c["src_in"] + EPS:
                errs.append({"clip": cid, "field": "src_out", "message": "src_out src_in dan katta bo'lishi kerak."})
                continue
            if c["src_out"] > dur + 0.05:
                errs.append({"clip": cid, "field": "src_out", "message": f"src_out ({c['src_out']:.2f}) manba davomiyligidan ({dur:.2f}) oshib ketdi."})
                continue
            c["src_out"] = min(c["src_out"], dur)
            c["tl_duration"] = (c["src_out"] - c["src_in"]) / c["speed"]
        else:
            c["tl_duration"] = _num(rc.get("tl_duration"), 3.0, "tl_duration", errs, cid, 0.05, 3600)
        if kind in ("text", "subtitle"):
            content = rc.get("content") if isinstance(rc.get("content"), dict) else {}
            text = str(content.get("text") or "").strip()
            if not text:
                errs.append({"clip": cid, "field": "content.text", "message": "Matn bo'sh bo'lishi mumkin emas."})
                continue
            if len(text) > 500:
                errs.append({"clip": cid, "field": "content.text", "message": "Matn 500 belgidan oshmasligi kerak."})
                continue
            style = content.get("style") if isinstance(content.get("style"), dict) else {}
            c["content"] = {"text": text, "style": _clean_text_style(style)}
        else:
            c["content"] = {}
        if c["fade_in"] + c["fade_out"] > c["tl_duration"] + EPS:
            errs.append({"clip": cid, "field": "fade", "message": "Fade in + fade out clip davomiyligidan oshib ketdi."})
        # o'tish
        tr = rc.get("transition") if isinstance(rc.get("transition"), dict) else {}
        ttype = tr.get("type", "none") or "none"
        if ttype not in TRANSITIONS:
            errs.append({"clip": cid, "field": "transition", "message": f"Noma'lum o'tish turi: {ttype}"})
            ttype = "none"
        tdur = _num(tr.get("duration"), 0.0, "transition.duration", errs, cid, 0.0, 5.0)
        if ttype == "none":
            tdur = 0.0
        if tdur > c["tl_duration"] + EPS:
            errs.append({"clip": cid, "field": "transition", "message": "O'tish davomiyligi clip davomiyligidan oshib ketdi."})
        c["transition"] = {"type": ttype, "duration": round(tdur, 3)}
        # effektlar
        ef = rc.get("effects") if isinstance(rc.get("effects"), dict) else {}
        e: dict[str, Any] = dict(DEFAULT_EFFECTS)
        e["brightness"] = _num(ef.get("brightness"), 0.0, "effects.brightness", errs, cid, -1.0, 1.0)
        e["contrast"] = _num(ef.get("contrast"), 1.0, "effects.contrast", errs, cid, 0.0, 3.0)
        e["saturation"] = _num(ef.get("saturation"), 1.0, "effects.saturation", errs, cid, 0.0, 3.0)
        e["rotate"] = _num(ef.get("rotate"), 0.0, "effects.rotate", errs, cid, -360.0, 360.0)
        e["scale"] = _num(ef.get("scale"), 1.0, "effects.scale", errs, cid, 0.1, 5.0)
        e["pos_x"] = _num(ef.get("pos_x"), 0.0, "effects.pos_x", errs, cid, -2.0 * width, 2.0 * width)
        e["pos_y"] = _num(ef.get("pos_y"), 0.0, "effects.pos_y", errs, cid, -4.0 * width, 4.0 * width)
        grade = ef.get("grade") or "none"
        if grade not in GRADES:
            errs.append({"clip": cid, "field": "effects.grade", "message": f"Noma'lum grade: {grade}"})
            grade = "none"
        e["grade"] = grade
        crop = ef.get("crop")
        if crop:
            if not isinstance(crop, dict):
                errs.append({"clip": cid, "field": "effects.crop", "message": "crop obyekt bo'lishi kerak."})
            else:
                cx = _num(crop.get("x"), 0.0, "crop.x", errs, cid, 0.0, 0.99)
                cy = _num(crop.get("y"), 0.0, "crop.y", errs, cid, 0.0, 0.99)
                cw = _num(crop.get("w"), 1.0, "crop.w", errs, cid, 0.01, 1.0)
                ch = _num(crop.get("h"), 1.0, "crop.h", errs, cid, 0.01, 1.0)
                if cx + cw > 1.0 + 1e-6 or cy + ch > 1.0 + 1e-6:
                    errs.append({"clip": cid, "field": "effects.crop", "message": "Crop maydoni kadrdan tashqarida."})
                e["crop"] = {"x": cx, "y": cy, "w": cw, "h": ch}
        c["effects"] = e
        c["tl_duration"] = round(c["tl_duration"], 4)
        out.append(c)

    # trek ichida to'qnashuv tekshiruvi
    by_track: dict[str, list[dict[str, Any]]] = {}
    for c in out:
        by_track.setdefault(c["track"], []).append(c)
    for track, items in by_track.items():
        if track in ("T1", "S1"):
            continue  # matnlar ustma-ust tushishi mumkin
        items.sort(key=lambda z: z["tl_start"])
        for prev, cur in zip(items[:-1], items[1:]):
            overlap = prev["tl_start"] + prev["tl_duration"] - cur["tl_start"]
            if overlap > cur["transition"]["duration"] + EPS:
                errs.append({"clip": cur["id"], "field": "tl_start",
                             "message": f"'{track}' trekida clip'lar ustma-ust tushdi ({overlap:.2f} s). Faqat o'tish davomiyligicha ustma-ust tushishi mumkin."})
    total = max((c["tl_start"] + c["tl_duration"] for c in out), default=0.0)
    if max_seconds and total > max_seconds + EPS:
        errs.append({"clip": None, "field": "duration", "message": f"Timeline davomiyligi ({total / 60:.1f} daqiqa) ruxsat etilgan {max_seconds / 60:.0f} daqiqadan oshdi."})
    if not any(c["track"] in ("V1", "V2", "I1") for c in out) and out:
        warns.append("Timeline'da video yoki rasm yo'q: faqat audio/matn eksport qilinadi (qora fon bilan).")
    return out, errs, warns


def _clean_text_style(style: dict[str, Any]) -> dict[str, Any]:
    s = dict(DEFAULT_SUB_STYLE)
    s["font"] = str(style.get("font") or s["font"])[:60]
    try:
        s["size"] = int(max(10, min(300, float(style.get("size", s["size"])))))
        s["outline"] = int(max(0, min(10, float(style.get("outline", s["outline"])))))
        s["bg_opacity"] = float(max(0.0, min(1.0, float(style.get("bg_opacity", s["bg_opacity"])))))
    except (TypeError, ValueError):
        pass
    for k in ("color", "bg"):
        v = str(style.get(k) or s[k])
        s[k] = v if len(v) == 7 and v.startswith("#") and all(ch in "0123456789abcdefABCDEF" for ch in v[1:]) else s[k]
    pos = style.get("position", s["position"])
    s["position"] = pos if pos in ("bottom", "middle", "top") else "bottom"
    anim = style.get("animation", s["animation"])
    s["animation"] = anim if anim in ("none", "fade", "pop") else "none"
    s["bold"] = bool(style.get("bold", s["bold"]))
    return s


def timeline_duration(clips: list[dict[str, Any]]) -> float:
    return max((c["tl_start"] + c["tl_duration"] for c in clips), default=0.0)


# ----------------------------------------------------------------- DB I/O

def project_settings(project: dict[str, Any]) -> dict[str, Any]:
    s = dict(DEFAULT_SETTINGS)
    s.update({k: v for k, v in (db.jload(project.get("settings"), {}) or {}).items()})
    return s


def assets_for_user(user_id: str, ids: set[str]) -> dict[str, dict[str, Any]]:
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    rows = db.q(f"SELECT * FROM media_assets WHERE user_id = ? AND id IN ({marks})", [user_id, *ids])
    return {r["id"]: dict(r) for r in rows}


def load_clips(project_id: str) -> list[dict[str, Any]]:
    rows = db.q("SELECT * FROM timeline_clips WHERE project_id = ? ORDER BY track, tl_start, sort_idx", (project_id,))
    out = []
    for r in rows:
        out.append({
            "id": r["id"], "track": r["track"], "kind": r["kind"], "asset_id": r["asset_id"],
            "src_in": r["src_in"], "src_out": r["src_out"], "tl_start": r["tl_start"], "tl_duration": r["tl_duration"],
            "speed": r["speed"], "volume": r["volume"], "fade_in": r["fade_in"], "fade_out": r["fade_out"],
            "transition": db.jload(r["transition"], {"type": "none", "duration": 0}),
            "effects": {**DEFAULT_EFFECTS, **(db.jload(r["effects"], {}) or {})},
            "content": db.jload(r["content"], {}), "label": r["label"],
        })
    return out


def prepare(project: dict[str, Any], raw_clips: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Tekshiradi. Xato bo'lsa TimelineError."""
    settings = project_settings(project)
    ids = {str(c.get("asset_id")) for c in raw_clips if isinstance(c, dict) and c.get("asset_id")}
    assets = assets_for_user(project["user_id"], ids)
    limit_s = effective_limits()["max_project_minutes"] * 60.0
    clips, errs, warns = normalize_clips(raw_clips, assets, settings, limit_s)
    if errs:
        raise TimelineError(errs)
    return clips, warns


def save_clips(project: dict[str, Any], clips: list[dict[str, Any]], expected_rev: int | None) -> int:
    with db.tx():
        cur = db.q1("SELECT timeline_rev FROM projects WHERE id = ?", (project["id"],))
        if cur is None:
            raise TimelineError([{"clip": None, "field": "project", "message": "Loyiha topilmadi."}])
        if expected_rev is not None and cur["timeline_rev"] != expected_rev:
            raise RevisionConflict(cur["timeline_rev"])
        db.x("DELETE FROM timeline_clips WHERE project_id = ?", (project["id"],))
        for idx, c in enumerate(clips):
            db.x(
                "INSERT INTO timeline_clips(id, project_id, track, kind, asset_id, src_in, src_out, tl_start, tl_duration, speed, volume, "
                "fade_in, fade_out, transition, effects, content, label, sort_idx) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (c["id"], project["id"], c["track"], c["kind"], c["asset_id"], c["src_in"], c["src_out"], c["tl_start"],
                 c["tl_duration"], c["speed"], c["volume"], c["fade_in"], c["fade_out"], db.jdump(c["transition"]),
                 db.jdump(c["effects"]), db.jdump(c["content"]), c["label"], idx),
            )
        # biriktirilmagan asset'larni loyihaga biriktirish
        for aid in {c["asset_id"] for c in clips if c["asset_id"]}:
            db.x("INSERT OR IGNORE INTO project_assets(project_id, asset_id, added_at) VALUES (?,?,?)",
                 (project["id"], aid, db.now_iso()))
        new_rev = cur["timeline_rev"] + 1
        db.x("UPDATE projects SET timeline_rev = ?, updated_at = ?, status = CASE WHEN ? > 0 THEN 'editing' ELSE status END WHERE id = ?",
             (new_rev, db.now_iso(), len(clips), project["id"]))
    return new_rev


class RevisionConflict(Exception):
    def __init__(self, current: int) -> None:
        super().__init__("Timeline boshqa joyda o'zgartirilgan")
        self.current = current
