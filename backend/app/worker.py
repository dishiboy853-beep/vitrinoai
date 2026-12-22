"""Yengil fon ishchisi (thread'lar). Navbat — SQLite jadvallari (analysis_jobs, render_jobs).

Kelajakda Redis + Celery ga o'tish uchun `run_analysis_job(job_id)` va `run_render_job(job_id)` funksiyalari
mustaqil: Celery task ichida shularni chaqirish kifoya.
Uzilgan (server o'chib qolgan) ishlar qayta ishga tushganda navbatga qaytariladi va tugallangan bosqichlar
(checkpoint) qayta hisoblanmaydi.
"""
from __future__ import annotations

import logging
import shutil
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import db
from .config import settings
from .core import effective_limits, format_exc, log_error
from .services import ai_models, analysis, ff, media, resources, render as render_svc
from .storage import storage

log = logging.getLogger("vitrino.worker")
MAX_ATTEMPTS = 3
_stop = threading.Event()
_threads: list[threading.Thread] = []
_wake = threading.Event()


# ------------------------------------------------------------------ yo'llar

def asset_paths(asset: dict[str, Any]) -> dict[str, Path]:
    d = storage.asset_dir(asset["user_id"], asset["id"])
    return {"dir": d, "original": storage.original_path(asset["user_id"], asset["id"], asset["ext"]),
            "thumb": d / "thumb.jpg", "proxy": d / "proxy.mp4", "work": d / "work", "waveform": d / "waveform.json"}


def playback_source(asset: dict[str, Any]) -> Path:
    p = asset_paths(asset)
    return p["proxy"] if asset["has_proxy"] and p["proxy"].is_file() else p["original"]


# ------------------------------------------------------------------ job yordamchilari

def _update(table: str, job_id: str, **fields: Any) -> None:
    sets = ", ".join(f"{k} = ?" for k in fields)
    db.x(f"UPDATE {table} SET {sets}, heartbeat_at = ? WHERE id = ?", (*fields.values(), db.now_iso(), job_id))


def _append_log(table: str, job_id: str, line: str) -> None:
    db.x(f"UPDATE {table} SET log = substr(log || ?, -8000) WHERE id = ?", (f"[{time.strftime('%H:%M:%S')}] {line}\n", job_id))


def _canceled(table: str, job_id: str):
    last = {"t": 0.0, "v": False}

    def check() -> bool:
        now = time.monotonic()
        if now - last["t"] > 0.5:
            row = db.q1(f"SELECT cancel_requested FROM {table} WHERE id = ?", (job_id,))
            last["v"] = bool(row and row["cancel_requested"])
            last["t"] = now
        return last["v"]

    return check


def _throttled_progress(table: str, job_id: str):
    last = {"t": 0.0}

    def upd(stage: str, progress: float) -> None:
        now = time.monotonic()
        if now - last["t"] >= 0.7 or progress >= 0.999:
            last["t"] = now
            _update(table, job_id, stage=stage, progress=round(max(0.0, min(1.0, progress)), 4))

    return upd


# ------------------------------------------------------------------ tahlil

def save_analysis(asset_id: str, kind: str, engine: str, data: Any) -> None:
    db.x("INSERT INTO analysis_results(id, asset_id, kind, engine, data, created_at) VALUES (?,?,?,?,?,?) "
         "ON CONFLICT(asset_id, kind) DO UPDATE SET engine=excluded.engine, data=excluded.data, created_at=excluded.created_at",
         (db.new_id(), asset_id, kind, engine, db.jdump(data), db.now_iso()))


def load_analyses(asset_ids: list[str]) -> dict[str, dict[str, dict[str, Any]]]:
    out: dict[str, dict[str, dict[str, Any]]] = {a: {} for a in asset_ids}
    if not asset_ids:
        return out
    marks = ",".join("?" for _ in asset_ids)
    for r in db.q(f"SELECT asset_id, kind, engine, data, created_at FROM analysis_results WHERE asset_id IN ({marks})", asset_ids):
        out[r["asset_id"]][r["kind"]] = {"engine": r["engine"], "data": db.jload(r["data"], {}), "created_at": r["created_at"]}
    return out


def _stage_runner(stages: list[tuple[str, float]], upd, log_fn):
    """Bosqichlar og'irligi bo'yicha umumiy progress."""
    total = sum(w for _, w in stages)
    state = {"i": -1, "base": 0.0}

    def begin(i: int) -> None:
        state["i"] = i
        state["base"] = sum(w for _, w in stages[:i]) / total
        log_fn(f"Bosqich: {stages[i][0]}")
        upd(stages[i][0], state["base"])

    def sub(p: float) -> None:
        i = state["i"]
        upd(stages[i][0], state["base"] + (stages[i][1] / total) * p)

    return begin, sub


def run_analysis_job(job_id: str) -> None:
    job = db.q1("SELECT * FROM analysis_jobs WHERE id = ?", (job_id,))
    if job is None:
        return
    job = dict(job)
    cancel = _canceled("analysis_jobs", job_id)
    upd = _throttled_progress("analysis_jobs", job_id)
    log_fn = lambda line: _append_log("analysis_jobs", job_id, line)  # noqa: E731
    try:
        asset = db.q1("SELECT * FROM media_assets WHERE id = ?", (job["asset_id"],)) if job["asset_id"] else None
        if job["kind"] == "model_download":
            _run_model_download(job, log_fn)
        elif asset is None:
            raise RuntimeError("Fayl topilmadi (o'chirilgan bo'lishi mumkin).")
        elif job["kind"] == "analyze":
            _run_analyze(dict(asset), db.jload(job["params"], {}), upd, log_fn, cancel)
        elif job["kind"] == "proxy":
            _run_proxy(dict(asset), upd, log_fn, cancel)
        elif job["kind"] == "transcribe":
            _run_transcribe(dict(asset), db.jload(job["params"], {}), upd, log_fn, cancel)
        else:
            raise RuntimeError(f"Noma'lum ish turi: {job['kind']}")
        _update("analysis_jobs", job_id, status="done", progress=1.0, stage="Tugadi", finished_at=db.now_iso())
    except ff.Canceled:
        _update("analysis_jobs", job_id, status="canceled", stage="Bekor qilindi", finished_at=db.now_iso())
        log_fn("Foydalanuvchi bekor qildi")
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)[:500] or exc.__class__.__name__
        stderr = getattr(exc, "stderr", "")
        _update("analysis_jobs", job_id, status="error", error=msg, stage="Xatolik", finished_at=db.now_iso())
        log_fn(f"XATO: {msg}\n{stderr}")
        log_error("analysis", msg, format_exc() + "\n" + str(stderr), job["user_id"], job["kind"])


def _run_analyze(asset: dict[str, Any], params: dict[str, Any], upd, log_fn, cancel) -> None:
    p = asset_paths(asset)
    src = p["original"]
    if not src.is_file():
        raise RuntimeError("Original fayl diskda topilmadi.")
    kind, dur = asset["kind"], float(asset["duration"] or 0)
    meta = db.jload(asset["meta"], {})
    light = resources.light_mode()
    # tahlil uchun kichikroq manba (proxy) bo'lsa, undan foydalanish tezroq
    vsrc = p["proxy"] if asset["has_proxy"] and p["proxy"].is_file() else src
    stages: list[tuple[str, float]] = []
    if kind == "video":
        stages += [("A/V sinxronlik", 0.02)]
        if asset["has_audio"]:
            stages += [("Sukunat aniqlash", 0.08)]
        stages += [("Qora kadrlar", 0.12), ("Sahna aniqlash", 0.3), ("Kadrlarni baholash", 0.3)]
        if asset["has_audio"]:
            stages += [("Audio energiya va beat", 0.18)]
    elif kind == "audio":
        stages += [("Sukunat aniqlash", 0.3), ("Audio energiya va beat", 0.7)]
    else:
        log_fn("Rasm uchun tahlil talab qilinmaydi.")
        return
    begin, sub = _stage_runner(stages, upd, log_fn)
    names = [s[0] for s in stages]
    results: dict[str, Any] = {}
    chk = p["work"] / "analysis"

    def go(name: str) -> bool:
        if name in names:
            begin(names.index(name))
            return True
        return False

    if go("A/V sinxronlik"):
        results["sync"] = analysis.check_sync(meta, bool(asset["has_audio"]))
        save_analysis(asset["id"], "sync", "ffprobe metadata", results["sync"])
        sub(1.0)
    if go("Sukunat aniqlash"):
        results["silence"] = analysis.detect_silence(src, dur, progress=sub, cancel=cancel)
        save_analysis(asset["id"], "silence", "ffmpeg silencedetect", results["silence"])
    if go("Qora kadrlar"):
        results["black"] = analysis.detect_black(vsrc, dur, progress=sub, cancel=cancel)
        save_analysis(asset["id"], "black", "ffmpeg blackdetect", results["black"])
    if go("Sahna aniqlash"):
        thr = float(params.get("scene_threshold", 0.30))
        results["scenes_raw"] = analysis.detect_scenes(vsrc, dur, threshold=thr, checkpoint_dir=chk, progress=sub, cancel=cancel)
        if results["scenes_raw"]["resumed_chunks"]:
            log_fn(f"{results['scenes_raw']['resumed_chunks']} ta bo'lak avvalgi urinishdan (checkpoint) tiklandi")
    if go("Kadrlarni baholash"):
        mpath = chk / "metrics.json"
        import json

        if mpath.is_file():
            metrics = json.loads(mpath.read_text())
            log_fn("Kadr metrikalari checkpoint'dan tiklandi")
            sub(0.9)
        else:
            metrics = analysis.frame_metrics(vsrc, dur, sample_fps=1.0 if light and dur > 1200 else 2.0, progress=sub, cancel=cancel)
            chk.mkdir(parents=True, exist_ok=True)
            mpath.write_text(json.dumps(metrics))
        scored = analysis.score_scenes(results["scenes_raw"]["scenes"], metrics,
                                       (results.get("silence") or {}).get("segments"), (results.get("black") or {}).get("segments"))
        data = {"threshold": results["scenes_raw"]["threshold"], "scenes": scored, "metrics_fps": metrics["fps"],
                "duplicates": [{"scene": s["index"], "of": s["dup_of"]} for s in scored if s["dup_of"] is not None]}
        save_analysis(asset["id"], "scenes", "ffmpeg scdet + numpy heuristics", data)
        sub(1.0)
    if go("Audio energiya va beat"):
        a = analysis.audio_energy(src, dur, progress=sub, cancel=cancel)
        save_analysis(asset["id"], "audio", "numpy (energiya, avtokorrelyatsiya)", a)
        log_fn(f"Audio: BPM={a['bpm']}, beat soni={len(a['beats'])}, ishonch={a['beat_confidence']}")
    shutil.rmtree(chk, ignore_errors=True)  # muvaffaqiyatli tugadi — checkpointlar kerak emas
    if kind == "video":
        try:
            media.waveform_peaks(src, dur, p["waveform"]) if asset["has_audio"] else None
        except Exception:  # noqa: BLE001
            log_fn("Waveform yaratilmadi (muhim emas)")
    elif kind == "audio":
        try:
            media.waveform_peaks(src, dur, p["waveform"])
        except Exception:  # noqa: BLE001
            log_fn("Waveform yaratilmadi (muhim emas)")


def _run_proxy(asset: dict[str, Any], upd, log_fn, cancel) -> None:
    p = asset_paths(asset)
    if asset["kind"] != "video":
        raise RuntimeError("Proxy faqat video uchun.")
    log_fn("Proxy (720p H.264) yaratilmoqda")
    media.make_proxy(p["original"], p["proxy"], float(asset["duration"]), bool(asset["has_audio"]),
                     on_progress=lambda x: upd("Proxy yaratish", x), cancel=cancel)
    db.x("UPDATE media_assets SET has_proxy = 1 WHERE id = ?", (asset["id"],))


def _run_transcribe(asset: dict[str, Any], params: dict[str, Any], upd, log_fn, cancel) -> None:
    ok, st, cfg = ai_models.usable("whisper")
    if not ok:
        raise RuntimeError(f"Whisper ishlatib bo'lmaydi: {st.get('message') or st.get('underlying', {}).get('message', '')}")
    if not asset["has_audio"]:
        raise RuntimeError("Faylda audio yo'q.")
    p = asset_paths(asset)
    lang = params.get("language") or None
    settings().tmp_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=settings().tmp_dir) as td:
        wav = Path(td) / "a.wav"
        upd("Audio tayyorlash", 0.05)
        ff.run_checked(["-i", str(p["original"]), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)],
                       total_duration=float(asset["duration"]), cancel=cancel,
                       on_progress=lambda x: upd("Audio tayyorlash", 0.05 + 0.15 * x))
        upd("Nutqni tanish (Whisper)", 0.25)
        log_fn(f"Whisper ishga tushdi: {cfg.get('model_size')} / {cfg.get('compute_type')}")
        with ai_models.WhisperRunner(cfg) as w:
            segs, detected, prob = w.transcribe_file(wav, lang)
    save_analysis(asset["id"], "transcript", f"faster-whisper ({cfg.get('model_size')})",
                  {"language": detected, "language_probability": round(prob, 3), "requested_language": lang, "segments": segs,
                   "note": "Avtomatik transkripsiya xato qilishi mumkin; subtitr muharririda tekshiring."})
    log_fn(f"Transkripsiya: {len(segs)} segment, til={detected} ({prob:.2f})")


def _run_model_download(job: dict[str, Any], log_fn) -> None:
    params = db.jload(job["params"], {})
    size = params.get("size", "base")
    if size not in ai_models.WHISPER_SIZES:
        raise RuntimeError("Noma'lum model o'lchami.")
    path = ai_models.whisper_download(size, log_fn)
    log_fn(f"Model yuklandi: {path}")


# ------------------------------------------------------------------ render

def run_render_job(job_id: str) -> None:
    job = db.q1("SELECT * FROM render_jobs WHERE id = ?", (job_id,))
    if job is None:
        return
    job = dict(job)
    cancel = _canceled("render_jobs", job_id)
    stage_fn = _throttled_progress("render_jobs", job_id)
    log_fn = lambda line: _append_log("render_jobs", job_id, line)  # noqa: E731
    try:
        snapshot = db.jload(job["snapshot"], {})
        rs = db.jload(job["settings"], {})
        clips = snapshot["clips"]
        ids = {c["asset_id"] for c in clips if c.get("asset_id")}
        assets: dict[str, dict[str, Any]] = {}
        for aid in ids:
            row = db.q1("SELECT * FROM media_assets WHERE id = ? AND user_id = ?", (aid, job["user_id"]))
            if row is None:
                raise render_svc.RenderError("Timeline'dagi fayllardan biri o'chirilgan.")
            assets[aid] = dict(row)
        paths = {aid: asset_paths(a)["original"] for aid, a in assets.items()}
        free = shutil.disk_usage(settings().data_dir).free
        problems = render_svc.preflight(snapshot, rs, assets, paths, free)
        if problems:
            raise render_svc.RenderError("\n".join(problems))
        out_dir = storage.render_dir(job["user_id"], job["project_id"], job_id)
        work = out_dir / "work"
        final = out_dir / "output.mp4"
        info = render_svc.render(snapshot, rs, assets, paths, work, final, lambda s, p: stage_fn(s, p), cancel, log_fn)
        with db.tx():
            db.x("INSERT INTO render_outputs(id, job_id, project_id, user_id, rel_path, size_bytes, duration, width, height, fps, "
                 "video_codec, has_audio, verified, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,1,?)",
                 (db.new_id(), job_id, job["project_id"], job["user_id"], storage.relative(final), info["size_bytes"],
                  info["duration"], info["width"], info["height"], info["fps"], info["video_codec"], int(info["has_audio"]), db.now_iso()))
            _update("render_jobs", job_id, status="done", progress=1.0, stage="Tayyor (tekshirildi)", finished_at=db.now_iso())
            db.x("UPDATE projects SET status = 'rendered', updated_at = ? WHERE id = ?", (db.now_iso(), job["project_id"]))
    except ff.Canceled:
        _update("render_jobs", job_id, status="canceled", stage="Bekor qilindi", finished_at=db.now_iso())
        log_fn("Bekor qilindi (oraliq natijalar saqlandi — qayta urinish davom ettiradi)")
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)[:900] or exc.__class__.__name__
        _update("render_jobs", job_id, status="error", error=msg, stage="Xatolik", finished_at=db.now_iso())
        log_fn(f"XATO: {msg}")
        log_error("render", msg.splitlines()[0][:300], format_exc() + "\n" + msg, job["user_id"], job["project_id"])


# ------------------------------------------------------------------ navbat

def _claim(table: str, limit_running: int) -> str | None:
    with db.tx():
        running = db.q1(f"SELECT COUNT(*) c FROM {table} WHERE status = 'running'")["c"]
        if running >= limit_running:
            return None
        row = db.q1(f"SELECT id FROM {table} WHERE status = 'queued' ORDER BY created_at LIMIT 1")
        if row is None:
            return None
        db.x(f"UPDATE {table} SET status = 'running', started_at = COALESCE(started_at, ?), heartbeat_at = ?, attempts = attempts + 1 WHERE id = ?",
             (db.now_iso(), db.now_iso(), row["id"]))
        return row["id"]


def recover_interrupted() -> int:
    """Server qayta ishga tushganda 'running' holatda qolgan ishlarni navbatga qaytaradi (davom ettirish)."""
    n = 0
    for table in ("analysis_jobs", "render_jobs"):
        for r in db.q(f"SELECT id, attempts FROM {table} WHERE status = 'running'"):
            if r["attempts"] >= MAX_ATTEMPTS:
                db.x(f"UPDATE {table} SET status='error', error=?, finished_at=? WHERE id=?",
                     ("Server qayta ishga tushganda ish tugallanmagan va urinishlar soni tugadi.", db.now_iso(), r["id"]))
            else:
                db.x(f"UPDATE {table} SET status='queued', stage=? WHERE id=?", ("Qayta navbatga qo'yildi (server uzilgan)", r["id"]))
                n += 1
    return n


def _loop(table: str, runner, limit_fn, name: str) -> None:
    active: dict[str, threading.Thread] = {}
    while not _stop.is_set():
        try:
            for jid in [j for j, t in active.items() if not t.is_alive()]:
                active.pop(jid)
            if len(active) < limit_fn():
                jid = _claim(table, limit_fn())
                if jid:
                    t = threading.Thread(target=_guard, args=(runner, jid), name=f"{name}-{jid[:6]}", daemon=True)
                    active[jid] = t
                    t.start()
                    continue
        except Exception:  # noqa: BLE001
            log.exception("%s navbat xatosi", name)
        _wake.wait(1.0)
        _wake.clear()


def _guard(runner, jid: str) -> None:
    try:
        runner(jid)
    finally:
        db.close_thread_conn()


def kick() -> None:
    _wake.set()


def start() -> None:
    if not settings().worker_enabled or _threads:
        return
    _stop.clear()
    n = recover_interrupted()
    if n:
        log.warning("%d ta uzilgan ish navbatga qaytarildi", n)
    ana_limit = lambda: 1 if resources.light_mode() else 2  # noqa: E731
    ren_limit = lambda: 1 if resources.light_mode() else effective_limits()["max_concurrent_renders"]  # noqa: E731
    for table, runner, lim, name in (("analysis_jobs", run_analysis_job, ana_limit, "analysis"),
                                     ("render_jobs", run_render_job, ren_limit, "render")):
        t = threading.Thread(target=_loop, args=(table, runner, lim, name), name=f"queue-{name}", daemon=True)
        t.start()
        _threads.append(t)


def stop() -> None:
    _stop.set()
    _wake.set()
    for t in _threads:
        t.join(timeout=3)
    _threads.clear()
