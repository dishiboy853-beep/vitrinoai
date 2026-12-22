"""AI modullar reyestri.

Har bir model alohida modul: mavjud emas bo'lsa tizim buzilmaydi va holat aniq qaytariladi.
Pullik API YO'Q: faqat lokal ochiq kodli vositalar.

  algorithmic-core — FFmpeg + numpy (AI EMAS; klassik algoritmlar)
  whisper          — faster-whisper (nutq -> matn), ixtiyoriy o'rnatiladi
  ollama-llm       — lokal LLM (Ollama) orqali promptni tushunish, ixtiyoriy
  vision-language  — HOZIRCHA MAVJUD EMAS (kelajak uchun interfeys)
"""
from __future__ import annotations

import importlib.util
import json
import time
from pathlib import Path
from typing import Any, Callable

import httpx

from .. import db
from ..config import settings
from . import resources

WHISPER_SIZES = {"tiny": 0.5, "base": 1.0, "small": 2.0, "medium": 5.0, "large-v3": 10.0}
LIGHT_ALLOWED_WHISPER = {"tiny", "base", "small"}

DEFAULT_MODELS = [
    {"id": "algorithmic-core", "name": "Algoritmik yadro (FFmpeg + numpy)", "kind": "algorithm",
     "description": "Sahna, sukunat, qora kadr, harakat, o'tkirlik, beat grid. Bu AI emas — klassik algoritmlar.",
     "license": "FFmpeg LGPL/GPL, numpy BSD", "enabled": 1, "min_ram_gb": 0.0, "config": {}},
    {"id": "whisper", "name": "Whisper (faster-whisper) — nutqni matnga aylantirish", "kind": "stt",
     "description": "Ochiq kodli nutq tanish. O'zbek tili qo'llab-quvvatlanadi, lekin kichik modellarda aniqlik past.",
     "license": "faster-whisper MIT; Whisper modellari MIT", "enabled": 0, "min_ram_gb": 1.0,
     "config": {"model_size": "base", "compute_type": "int8", "device": "cpu"}},
    {"id": "ollama-llm", "name": "Lokal LLM (Ollama) — montaj rejasi tushunchasi", "kind": "llm",
     "description": "Foydalanuvchi promptini tuzilgan sozlamalarga aylantiradi. Ollama alohida o'rnatilishi kerak.",
     "license": "Tanlangan modelga bog'liq (litsenziyasini tekshiring)", "enabled": 0, "min_ram_gb": 3.0,
     "config": {"model": "qwen2.5:1.5b", "url": "", "timeout": 90}},
    {"id": "vision-language", "name": "Vision-Language model (kadr tavsifi)", "kind": "vlm",
     "description": "Hozircha amalga oshirilmagan. Modul interfeysi tayyor (services/ai_models.py: VisionCaptioner).",
     "license": "-", "enabled": 0, "min_ram_gb": 4.0, "config": {}},
]


def seed_models() -> None:
    for m in DEFAULT_MODELS:
        if db.q1("SELECT 1 FROM ai_models WHERE id = ?", (m["id"],)) is None:
            db.x("INSERT INTO ai_models(id,name,kind,description,license,enabled,min_ram_gb,updated_at) VALUES (?,?,?,?,?,?,?,?)",
                 (m["id"], m["name"], m["kind"], m["description"], m["license"], m["enabled"], m["min_ram_gb"], db.now_iso()))
            for k, v in m["config"].items():
                db.x("INSERT OR IGNORE INTO ai_model_settings(model_id,key,value) VALUES (?,?,?)", (m["id"], k, json.dumps(v)))


def model_config(model_id: str) -> dict[str, Any]:
    return {r["key"]: json.loads(r["value"]) for r in db.q("SELECT key, value FROM ai_model_settings WHERE model_id = ?", (model_id,))}


def set_model_config(model_id: str, cfg: dict[str, Any]) -> None:
    for k, v in cfg.items():
        db.x("INSERT INTO ai_model_settings(model_id,key,value) VALUES (?,?,?) ON CONFLICT(model_id,key) DO UPDATE SET value=excluded.value",
             (model_id, k, json.dumps(v)))
    db.x("UPDATE ai_models SET updated_at = ? WHERE id = ?", (db.now_iso(), model_id))


# ------------------------------------------------------------------ Whisper

def whisper_installed() -> bool:
    return importlib.util.find_spec("faster_whisper") is not None


def whisper_model_dir(size: str) -> Path:
    return settings().models_dir / "whisper" / size


def whisper_downloaded(size: str) -> bool:
    d = whisper_model_dir(size)
    return d.is_dir() and any(d.glob("model.bin"))


def whisper_status(cfg: dict[str, Any]) -> dict[str, Any]:
    size = cfg.get("model_size", "base")
    installed = whisper_installed()
    downloaded = installed and whisper_downloaded(size)
    ram_ok = True
    note = None
    if size not in WHISPER_SIZES:
        return {"state": "error", "message": f"Noma'lum model o'lchami: {size}"}
    if resources.light_mode() and size not in LIGHT_ALLOWED_WHISPER:
        ram_ok = False
        note = f"'{size}' modeli bu serverning RAM hajmi (yengil rejim) uchun juda og'ir. tiny/base/small dan foydalaning."
    if not installed:
        return {"state": "not_installed",
                "message": "faster-whisper o'rnatilmagan. O'rnatish: backend/.venv da `pip install -r requirements-ai.txt`."}
    if not ram_ok:
        return {"state": "too_heavy", "message": note}
    if not downloaded:
        return {"state": "not_downloaded",
                "message": f"'{size}' modeli hali yuklab olinmagan. Admin panelda 'Modelni yuklab olish' (internet kerak, bir martalik)."}
    return {"state": "ready", "message": f"Tayyor: {size} ({cfg.get('compute_type', 'int8')}, {cfg.get('device', 'cpu')})"}


def whisper_download(size: str, progress: Callable[[str], None] | None = None) -> str:
    if not whisper_installed():
        raise RuntimeError("faster-whisper o'rnatilmagan")
    from faster_whisper.utils import download_model

    d = whisper_model_dir(size)
    d.mkdir(parents=True, exist_ok=True)
    if progress:
        progress(f"'{size}' modeli yuklab olinmoqda (internet talab qilinadi)...")
    path = download_model(size, output_dir=str(d))
    return str(path)


class WhisperRunner:
    """Modelni faqat kerak bo'lganda yuklaydi va tugagach xotiradan bo'shatadi (8 GB RAM uchun muhim)."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.model = None

    def __enter__(self) -> "WhisperRunner":
        st = whisper_status(self.cfg)
        if st["state"] != "ready":
            raise RuntimeError(st["message"])
        from faster_whisper import WhisperModel

        size = self.cfg.get("model_size", "base")
        self.model = WhisperModel(str(whisper_model_dir(size)), device=self.cfg.get("device", "cpu"),
                                  compute_type=self.cfg.get("compute_type", "int8"), cpu_threads=0)
        return self

    def __exit__(self, *a: Any) -> None:
        self.model = None
        import gc

        gc.collect()

    def transcribe_file(self, wav: Path, language: str | None) -> tuple[list[dict[str, Any]], str, float]:
        assert self.model is not None
        segs, info = self.model.transcribe(str(wav), language=language, vad_filter=True, beam_size=1,
                                           condition_on_previous_text=False)
        out = [{"start": round(float(s.start), 3), "end": round(float(s.end), 3), "text": s.text.strip()}
               for s in segs if s.text.strip()]
        return out, info.language, float(info.language_probability)


# ------------------------------------------------------------------ Ollama (lokal LLM)

def ollama_url(cfg: dict[str, Any]) -> str:
    return (cfg.get("url") or settings().ollama_url).rstrip("/")


def ollama_status(cfg: dict[str, Any]) -> dict[str, Any]:
    url = ollama_url(cfg)
    model = cfg.get("model", "")
    try:
        r = httpx.get(f"{url}/api/tags", timeout=3.0)
        r.raise_for_status()
        names = [m.get("name", "") for m in r.json().get("models", [])]
    except Exception as exc:
        return {"state": "unreachable", "message": f"Ollama serveriga ulanib bo'lmadi ({url}). O'rnatilmagan yoki ishlamayapti.", "detail": str(exc)[:200]}
    wanted = {model, model if ":" in model else model + ":latest"}
    if not any(n in wanted for n in names):
        return {"state": "model_missing", "message": f"Ollama ishlayapti, lekin '{model}' modeli yuklanmagan. `ollama pull {model}`", "available": names}
    if resources.light_mode() and _guess_params_b(model) > 4:
        return {"state": "too_heavy", "message": f"'{model}' yengil rejim uchun og'ir (>4B). Kichikroq model tanlang."}
    return {"state": "ready", "message": f"Tayyor: {model}", "available": names}


def _guess_params_b(model: str) -> float:
    import re

    m = re.search(r"(\d+(?:\.\d+)?)b", model.lower())
    return float(m.group(1)) if m else 0.0


def ollama_generate_json(cfg: dict[str, Any], system: str, prompt: str, timeout: float = 90.0) -> dict[str, Any]:
    url = ollama_url(cfg)
    body = {"model": cfg.get("model"), "stream": False, "format": "json",
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "options": {"temperature": 0.2, "num_ctx": 2048}}
    r = httpx.post(f"{url}/api/chat", json=body, timeout=timeout)
    r.raise_for_status()
    content = r.json().get("message", {}).get("content", "")
    return json.loads(content)


def ollama_chat(cfg: dict[str, Any], system: str, messages: list[dict[str, str]], timeout: float = 120.0) -> str:
    url = ollama_url(cfg)
    body = {"model": cfg.get("model"), "stream": False,
            "messages": [{"role": "system", "content": system}] + messages, "options": {"temperature": 0.4, "num_ctx": 2048}}
    r = httpx.post(f"{url}/api/chat", json=body, timeout=timeout)
    r.raise_for_status()
    return r.json().get("message", {}).get("content", "")


# ------------------------------------------------------------------ Vision-Language (kelajak)

class VisionCaptioner:
    """Kelajakdagi VLM moduli uchun interfeys. Hozircha amalga oshirilmagan: `available()` False."""

    def available(self) -> bool:
        return False

    def caption(self, image_path: Path) -> str:  # pragma: no cover
        raise NotImplementedError("Vision-language model hozircha mavjud emas")


# ------------------------------------------------------------------ Umumiy holat

def models_overview() -> list[dict[str, Any]]:
    out = []
    for r in db.q("SELECT * FROM ai_models ORDER BY CASE kind WHEN 'algorithm' THEN 0 WHEN 'stt' THEN 1 WHEN 'llm' THEN 2 ELSE 3 END"):
        m = dict(r)
        cfg = model_config(m["id"])
        m["config"] = cfg
        if m["id"] == "algorithmic-core":
            from . import ff

            caps = ff.capabilities()
            m["status"] = {"state": "ready" if caps["available"] else "error",
                           "message": ("Tayyor: " + (caps.get("version") or "ffmpeg")) if caps["available"] else (caps.get("error") or "FFmpeg mavjud emas")}
        elif m["id"] == "whisper":
            m["status"] = whisper_status(cfg)
        elif m["id"] == "ollama-llm":
            m["status"] = ollama_status(cfg)
        else:
            m["status"] = {"state": "not_implemented", "message": "Hozircha mavjud emas"}
        m["usable"] = bool(m["enabled"]) and m["status"]["state"] == "ready"
        m["enabled"] = bool(m["enabled"])
        out.append(m)
    return out


def usable(model_id: str) -> tuple[bool, dict[str, Any], dict[str, Any]]:
    """(ishlatish mumkinmi, holat, config)"""
    row = db.q1("SELECT * FROM ai_models WHERE id = ?", (model_id,))
    cfg = model_config(model_id)
    if row is None:
        return False, {"state": "missing", "message": "Model reyestrda yo'q"}, cfg
    if model_id == "whisper":
        st = whisper_status(cfg)
    elif model_id == "ollama-llm":
        st = ollama_status(cfg)
    elif model_id == "algorithmic-core":
        st = {"state": "ready", "message": "ok"}
    else:
        st = {"state": "not_implemented", "message": "Hozircha mavjud emas"}
    if not row["enabled"]:
        return False, {"state": "disabled", "message": "Admin tomonidan o'chirilgan", "underlying": st}, cfg
    return st["state"] == "ready", st, cfg
