"""AI Director — montaj rejasini tuzish.

HALOL ISHLASH: reja tuzish asosan algoritmik (tahlil natijalari + uslub parametrlari). Lokal LLM (Ollama) yoqilgan
va ishlayotgan bo'lsagina promptni tushunishda ishlatiladi; aks holda kalit so'zlar tahlili. Qaysi bosqich nima bilan
bajarilgani `pipeline` va `decisions` maydonlarida aniq yozib boriladi.
"""
from __future__ import annotations

import math
import random
import re
from typing import Any

from ..styles import GRADES, IMPLEMENTED, NOT_AVAILABLE, STYLE_BY_ID

VARIANTS = [
    {"key": "A", "name": "Balanslangan", "pace": 1.0, "motion_boost": 0.0, "quality_boost": 0.0},
    {"key": "B", "name": "Tezroq ritm", "pace": 0.65, "motion_boost": 0.15, "quality_boost": -0.05},
    {"key": "C", "name": "Sokinroq, sifat ustun", "pace": 1.5, "motion_boost": -0.15, "quality_boost": 0.15},
]


class PlanError(Exception):
    pass


# --------------------------------------------------------------------- prompt tahlili (kalit so'zlar)

def parse_prompt_keywords(prompt: str) -> dict[str, Any]:
    p = (prompt or "").lower()
    out: dict[str, Any] = {}
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:daqiqa|daq\b|minut|min\b|минут|mins?\b)", p)
    if m:
        out["target_duration"] = float(m.group(1).replace(",", ".")) * 60
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:soniya|sek\b|sekund|секунд|sec\b|seconds?|s\b)", p)
    if m and "target_duration" not in out:
        out["target_duration"] = float(m.group(1).replace(",", "."))
    if re.search(r"subtitr|subtitle|sub-title|титр|субтитр|taglavha", p):
        out["subtitles"] = True
    if re.search(r"subtitrsiz|without subtitles|no subtitles", p):
        out["subtitles"] = False
    if re.search(r"beat|ritm|rhythm|ритм|musiqa ritm", p):
        out["beat_sync"] = True
    if re.search(r"tez\b|tezkor|fast|dynamic|dinamik|быстр", p):
        out["pace"] = "fast"
    elif re.search(r"sekin|sokin|slow|calm|медлен|спокой", p):
        out["pace"] = "slow"
    if re.search(r"sekinlashtir|slow ?mo", p):
        out["slowmo"] = True
    if re.search(r"keraksiz|kes\b|cut out|remove|trim|убер", p):
        out["strict_quality"] = True
    for gid, kw in (("cinematic", r"kino|cinematic|film"), ("warm", r"iliq|warm|тёпл"), ("cool", r"sovuq|cool|холод"),
                    ("bw", r"oq-?qora|black.?and.?white|b&w|чёрно"), ("vivid", r"yorqin|vivid|colorful")):
        if re.search(kw, p):
            out["grade"] = gid
            break
    lang = None
    if re.search(r"o['‘’`]?zbek|uzbek|узбек", p):
        lang = "uz"
    elif re.search(r"ingliz|english|английск", p):
        lang = "en"
    elif re.search(r"ruscha|russian|русск", p):
        lang = "ru"
    if lang:
        out["language"] = lang
    return out


def sanitize_llm_options(raw: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    try:
        td = float(raw.get("target_duration"))
        if 5 <= td <= 2700:
            out["target_duration"] = td
    except (TypeError, ValueError):
        pass
    if raw.get("pace") in ("fast", "medium", "slow"):
        out["pace"] = raw["pace"]
    for k in ("subtitles", "beat_sync", "slowmo", "strict_quality"):
        if isinstance(raw.get(k), bool):
            out[k] = raw[k]
    if raw.get("grade") in GRADES:
        out["grade"] = raw["grade"]
    return out


# --------------------------------------------------------------------- yordamchi

def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _slots(scene: dict[str, Any], L: float, asset_dur: float) -> list[tuple[float, float]]:
    s0, s1 = scene["start"], scene["end"]
    dur = s1 - s0
    if dur <= L + 0.05:
        return [(s0, s1)]
    c = _clamp(scene.get("best_t", (s0 + s1) / 2) - L / 2, s0, s1 - L)
    wins = [c]
    x = c - L
    while x >= s0 - 1e-6:
        wins.append(x)
        x -= L
    x = c + L
    while x + L <= s1 + 1e-6:
        wins.append(x)
        x += L
    center = scene.get("best_t", (s0 + s1) / 2)
    wins.sort(key=lambda w: abs(w + L / 2 - center))
    return [(w, min(w + L, asset_dur)) for w in wins[:4]]


def _nearest_beat(beats: list[float], t: float, after: float) -> float | None:
    cands = [b for b in beats if b > after + 0.05]
    if not cands:
        return None
    return min(cands, key=lambda b: abs(b - t))


def _map_transcript(clips: list[dict[str, Any]], transcripts: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    cues = []
    for c in clips:
        if c["kind"] != "video" or c["asset_id"] not in transcripts:
            continue
        for seg in transcripts[c["asset_id"]].get("segments", []):
            a, b = max(seg["start"], c["src_in"]), min(seg["end"], c["src_out"])
            if b - a < 0.3:
                continue
            ts = c["tl_start"] + (a - c["src_in"]) / c["speed"]
            te = c["tl_start"] + (b - c["src_in"]) / c["speed"]
            te = min(te, c["tl_start"] + c["tl_duration"])
            if te - ts >= 0.3:
                cues.append({"start": ts, "end": te, "text": seg["text"]})
    cues.sort(key=lambda z: z["start"])
    for i in range(len(cues) - 1):  # ustma-ust tushmasin
        if cues[i]["end"] > cues[i + 1]["start"]:
            cues[i]["end"] = max(cues[i]["start"] + 0.3, cues[i + 1]["start"])
    return cues


def _text_clip(track: str, kind: str, text: str, start: float, dur: float, style: dict[str, Any], cid: str) -> dict[str, Any]:
    return {"id": cid, "track": track, "kind": kind, "asset_id": None, "src_in": 0, "src_out": 0, "tl_start": round(start, 3),
            "tl_duration": round(dur, 3), "speed": 1, "volume": 1, "fade_in": 0, "fade_out": 0,
            "transition": {"type": "none", "duration": 0}, "effects": {}, "content": {"text": text, "style": style},
            "label": text[:40]}


# --------------------------------------------------------------------- asosiy reja

def build_plan(style_id: str, assets: list[dict[str, Any]], analyses: dict[str, dict[str, Any]], options: dict[str, Any],
               variant: dict[str, Any], new_id, max_seconds: float) -> dict[str, Any]:
    style = STYLE_BY_ID.get(style_id)
    if style is None:
        raise PlanError("Noma'lum uslub.")
    rnd = random.Random(options.get("seed", 1) * 1009 + ord(variant["key"]))
    decisions: list[dict[str, str]] = []
    warnings: list[str] = []

    def decide(title: str, why: str) -> None:
        decisions.append({"title": title, "why": why})

    videos = [a for a in assets if a["kind"] == "video"]
    images = [a for a in assets if a["kind"] == "image"]
    audios = [a for a in assets if a["kind"] == "audio"]
    if not videos and not images and not audios:
        raise PlanError("Loyihada montaj qilish uchun material yo'q. Avval video, rasm yoki audio biriktiring.")

    # ----- prompt parametrlari (foydalanuvchi aniq bergan qiymatlar ustun)
    opt = dict(options.get("parsed", {}))
    pace = opt.get("pace")
    pace_factor = {"fast": 0.7, "slow": 1.4}.get(pace, 1.0) * variant["pace"]
    sub_want = opt.get("subtitles", style["subtitles"])
    beat_want = opt.get("beat_sync", style["beat_sync"])
    grade_id = opt.get("grade") or options.get("grade") or style["grade"]
    slowmo = style["slowmo"]
    if opt.get("slowmo") and not slowmo:
        slowmo = {"factor": 0.5, "count": 2}
    transition = dict(style["transition"])
    if options.get("transition") in ("none", "crossfade", "dip"):
        transition["type"] = options["transition"]
        transition["duration"] = transition["duration"] or 0.4
        if transition["type"] == "none":
            transition["duration"] = 0.0

    # ----- podcast / sukutni kesish
    if style.get("silence_cut"):
        return _plan_speech(style, videos, audios, analyses, options, opt, sub_want, grade_id, new_id, max_seconds,
                            decisions, warnings, variant)

    # ----- musiqa
    music = None
    if audios:
        mid = options.get("music_asset_id")
        music = next((a for a in audios if a["id"] == mid), None) or audios[0]
    beats: list[float] = []
    bpm = None
    music_has_beats = False
    if music is not None:
        au = analyses.get(music["id"], {}).get("audio")
        if au and au.get("data", {}).get("beats"):
            beats = au["data"]["beats"]
            bpm = au["data"].get("bpm")
            music_has_beats = len(beats) >= 8
    do_beats = bool(beat_want and music_has_beats)
    if beat_want and music is None:
        warnings.append("Beat sync so'raldi, lekin musiqa (audio) fayli biriktirilmagan — kesish beat'ga moslanmadi.")
    elif beat_want and music is not None and not music_has_beats:
        warnings.append("Musiqada aniq beat aniqlanmadi — kesish beat'ga moslanmadi.")
    if do_beats:
        decide("Beat sync yoqildi", f"Musiqadan ~{bpm} BPM va {len(beats)} ta beat topildi (energiya + avtokorrelyatsiya algoritmi, AI emas). Kesishlar beat'larga moslandi.")

    # ----- nomzod kadrlar
    cands: list[dict[str, Any]] = []
    order_idx = {a["id"]: i for i, a in enumerate(assets)}
    shot_avg = _clamp(style["shot"]["avg"] * pace_factor, style["shot"]["min"], style["shot"]["max"])
    if do_beats and bpm:
        period = 60.0 / bpm
        mult = max(1, round(shot_avg / period))
        shot_avg = mult * period
    w = dict(style["weights"])
    w["motion"] += variant["motion_boost"]
    w["quality"] += variant["quality_boost"]
    for a in videos:
        sc = analyses.get(a["id"], {}).get("scenes")
        if not sc:
            raise PlanError(f"'{a['orig_name']}' tahlil qilinmagan. Avval 'Tahlil qilish' ni bajaring.")
        scenes = sc["data"]["scenes"]
        dropped = 0
        for s in scenes:
            if s["black_ratio"] > 0.6 or s["duration"] < 0.4:
                dropped += 1
                continue
            if s.get("dup_of") is not None:
                dropped += 1
                continue
            base = w["quality"] * s["quality"] + w["motion"] * s["motion_rank"] + w["sharp"] * s["sharp_rank"]
            if opt.get("strict_quality") and s["quality"] < 0.25:
                dropped += 1
                continue
            base *= 1.0 + rnd.uniform(-0.12, 0.12) * (0 if variant["key"] == "A" else 1)
            for k, (a0, a1) in enumerate(_slots(s, shot_avg, a.get("duration") or s["end"])):
                cands.append({"kind": "video", "asset": a, "scene": s, "src_in": a0, "src_out": a1, "score": base - 0.04 * k,
                              "motion": s["motion_rank"], "pos": (order_idx[a["id"]], a0)})
        if dropped:
            decide(f"'{a['orig_name']}': {dropped} ta sahna chetlab o'tildi",
                   "Qora kadr, juda qisqa, takroriy (perceptual hash bo'yicha) yoki sifati past sahnalar tanlovga kiritilmadi.")
    for a in images:
        cands.append({"kind": "image", "asset": a, "scene": None, "src_in": 0, "src_out": 0, "score": 0.5 + rnd.uniform(-0.05, 0.05),
                      "motion": 0.2, "pos": (order_idx[a["id"]], 0)})
    if not cands:
        raise PlanError("Montaj uchun yaroqli kadr topilmadi (hammasi qora yoki juda qisqa).")

    # ----- maqsad davomiyligi
    avail = sum((c["src_out"] - c["src_in"]) if c["kind"] == "video" else shot_avg for c in {id(x): x for x in cands}.values())
    target = float(options.get("target_duration") or opt.get("target_duration") or style["duration"]["default"])
    explicit = bool(options.get("target_duration") or opt.get("target_duration"))
    if music is not None and do_beats and not explicit:
        target = min(target, music.get("duration") or target)
    target = _clamp(target, 3.0, min(max_seconds, style["duration"]["max"] * (3 if explicit else 1)))
    if target > avail * 0.98:
        decide("Maqsad davomiylik qisqartirildi", f"So'ralgan {target:.0f} s, lekin ishlatishga yaroqli material {avail:.0f} s. Reja {avail:.0f} s ga moslandi.")
        target = max(3.0, avail * 0.98)

    # ----- tanlash
    def pick(pool: list[dict[str, Any]], need: float) -> list[dict[str, Any]]:
        chosen: list[dict[str, Any]] = []
        used_scene: dict[int, int] = {}
        total = 0.0
        for c in sorted(pool, key=lambda z: -z["score"]):
            if total >= need:
                break
            key = id(c["scene"]) if c["scene"] else id(c["asset"])
            if c["kind"] == "image" and any(x["asset"]["id"] == c["asset"]["id"] for x in chosen):
                continue
            if any(x["scene"] is c["scene"] and c["scene"] is not None and abs(x["src_in"] - c["src_in"]) < 0.01 for x in chosen):
                continue
            used_scene[key] = used_scene.get(key, 0) + 1
            chosen.append(c)
            total += (c["src_out"] - c["src_in"]) if c["kind"] == "video" else shot_avg
        return chosen

    if style["order"] == "acts":
        srt = sorted(cands, key=lambda z: z["pos"])
        n = len(srt)
        picked: list[dict[str, Any]] = []
        for lo, hi, share in ((0, n // 3, 0.25), (n // 3, 2 * n // 3, 0.5), (2 * n // 3, n, 0.25)):
            part = srt[lo:hi] or srt[lo:lo + 1]
            picked += sorted(pick(part, target * share), key=lambda z: z["pos"])
        decide("Hikoya tuzilishi: 3 parda", "Material xronologik tartibda uchga bo'lindi; kirish ~25%, rivojlanish ~50%, yakun ~25% vaqt oldi va har pardadan eng yuqori ballli kadrlar tanlandi.")
    else:
        picked = pick(cands, target)
        decide("Kadrlar tanlandi", f"{len(cands)} ta nomzod kadr ichidan o'tkirlik/ekspozitsiya/kontrast va harakat bo'yicha ball (uslub vaznlari: sifat {w['quality']:.2f}, harakat {w['motion']:.2f}, o'tkirlik {w['sharp']:.2f}) asosida {len(picked)} tasi tanlandi.")

    # ----- tartib
    hook = max(picked, key=lambda z: z["score"])
    if style["order"] == "chrono" or style["order"] == "acts":
        picked.sort(key=lambda z: z["pos"])
        decide("Tartib: xronologik", "Kadrlar manba fayllardagi tabiiy ketma-ketlikda joylashtirildi.")
    elif style["order"] == "intensity_up":
        rest = sorted([c for c in picked if c is not hook], key=lambda z: z["motion"])
        picked = [hook] + rest
        decide("Tartib: o'sib boruvchi intensivlik", "Eng yuqori ballli kadr kirish (hook) sifatida boshiga qo'yildi, qolganlari harakat intensivligi o'sishi bo'yicha tartiblandi.")
    else:
        rest = [c for c in picked if c is not hook]
        rest.sort(key=lambda z: z["pos"])
        rnd.shuffle(rest)
        lo = sorted(rest, key=lambda z: z["motion"])
        mixed: list[dict[str, Any]] = []
        i, j = 0, len(lo) - 1
        while i <= j:
            mixed.append(lo[j])
            j -= 1
            if i <= j:
                mixed.append(lo[i])
                i += 1
        picked = [hook] + mixed
        decide("Tartib: harakat almashinuvi", "Yuqori va past harakatli kadrlar navbatlashtirildi (ritm uchun), eng kuchli kadr boshiga qo'yildi.")

    # ----- davomiyliklar va timeline
    td0 = transition["duration"] if transition["type"] != "none" else 0.0
    clips: list[dict[str, Any]] = []
    cursor_src_time = 0.0  # kesish nuqtasi (musiqa vaqti)
    boundary = 0.0
    total_cap = target * 1.04
    motion_sorted = sorted(range(len(picked)), key=lambda i: -picked[i]["motion"])
    slow_idx = set(motion_sorted[: slowmo["count"]]) if slowmo and picked[0]["kind"] is not None else set()
    slow_idx = {i for i in slow_idx if picked[i]["kind"] == "video"}
    for i, c in enumerate(picked):
        base_len = (c["src_out"] - c["src_in"]) if c["kind"] == "video" else shot_avg
        base_len = _clamp(base_len, style["shot"]["min"], max(style["shot"]["max"], style["shot"]["min"]))
        speed = slowmo["factor"] if i in slow_idx else 1.0
        want = base_len / speed if speed < 1 else base_len
        want = min(want, style["shot"]["max"] * 1.2)
        end = boundary + want
        if do_beats:
            nb = _nearest_beat(beats, end, boundary)
            if nb is None:
                break
            end = nb
        if end > total_cap and clips:
            break
        dur = end - boundary
        td = min(td0, 0.45 * dur) if i > 0 else 0.0
        tl_start = boundary - (td if transition["type"] == "crossfade" else 0.0)
        tl_dur = dur + (td if transition["type"] == "crossfade" else 0.0)
        clip: dict[str, Any] = {
            "id": new_id(), "track": "V1", "kind": c["kind"], "asset_id": c["asset"]["id"], "tl_start": round(tl_start, 3),
            "tl_duration": round(tl_dur, 3), "speed": speed, "volume": 1.0, "fade_in": 0, "fade_out": 0,
            "transition": {"type": transition["type"] if i > 0 else "none", "duration": round(td, 3) if i > 0 else 0.0},
            "effects": {"grade": grade_id}, "content": {}, "label": c["asset"]["orig_name"][:40],
        }
        if c["kind"] == "video":
            need_src = tl_dur * speed
            a_dur = c["asset"].get("duration") or c["src_out"]
            s_in = min(c["src_in"], max(0.0, a_dur - need_src))
            s_out = min(a_dur, s_in + need_src)
            if s_out - s_in < 0.2:
                continue
            clip["src_in"], clip["src_out"] = round(s_in, 3), round(s_out, 3)
            clip["tl_duration"] = round((s_out - s_in) / speed, 3)
            if speed < 1:
                clip["label"] = f"{clip['label']} (sekin {speed:g}×)"
        else:
            clip["src_in"], clip["src_out"] = 0.0, 0.0
        clips.append(clip)
        boundary = clip["tl_start"] + clip["tl_duration"] if not do_beats else end
    if not clips:
        raise PlanError("Reja tuzib bo'lmadi: kadrlar yetarli emas.")
    if slow_idx:
        decide("Sekinlashtirish", f"Eng harakatli {len(slow_idx)} ta kadr {slowmo['factor']:g}× tezlikda (doimiy slow motion; silliq speed ramp hozircha mavjud emas).")
    decide(f"Rang: {GRADES[grade_id]['name']}", f"'{style['name']}' uslubi uchun FFmpeg eq/colorbalance zanjiri barcha kadrlarga qo'llandi.")
    if transition["type"] != "none":
        decide(f"O'tish: {transition['type']}", f"Kadrlar orasida {td0:g} s {'aralashish (crossfade)' if transition['type'] == 'crossfade' else 'qoraga so`nish (dip to black)'} qo'yildi.")
    else:
        decide("O'tish: to'g'ridan-to'g'ri kesish", "Bu uslub tezkor kesishni talab qiladi.")

    total = max(c["tl_start"] + c["tl_duration"] for c in clips)
    # ----- ovoz
    has_music = music is not None
    orig_vol = style["music"]["orig_volume"] if has_music else 1.0
    for c in clips:
        if c["kind"] == "video":
            c["volume"] = round(orig_vol, 3)
    if has_music:
        m_dur = music.get("duration") or total
        use = min(total, m_dur)
        if m_dur < total - 0.5:
            warnings.append(f"Musiqa ({m_dur:.0f} s) timeline'dan ({total:.0f} s) qisqa: oxiri musiqasiz qoladi.")
        clips.append({"id": new_id(), "track": "A1", "kind": "audio", "asset_id": music["id"], "src_in": 0.0, "src_out": round(use, 3),
                      "tl_start": 0.0, "tl_duration": round(use, 3), "speed": 1, "volume": style["music"]["volume"],
                      "fade_in": 0.5, "fade_out": round(min(2.0, use / 4), 2), "transition": {"type": "none", "duration": 0},
                      "effects": {}, "content": {}, "label": music["orig_name"][:40]})
        decide("Musiqa", f"'{music['orig_name']}' A1 trekiga qo'yildi (ovoz balansi: musiqa {style['music']['volume']:g}, asl ovoz {orig_vol:g}).")
    elif style["music"]["volume"] > 0.3 and not style["speech"]:
        warnings.append("Musiqa fayli biriktirilmagan: video faqat asl ovoz bilan qoladi. Audio (MP3/WAV/M4A) yuklab, qayta rejalashtiring.")

    # ----- matn / subtitr
    pipeline_stt = {"status": "skipped", "detail": "Bu uslub subtitr talab qilmaydi"}
    if sub_want:
        transcripts = {aid: v["transcript"]["data"] for aid, v in analyses.items() if "transcript" in v}
        cues = _map_transcript(clips, transcripts) if transcripts else []
        if cues:
            sub_style = {"size": 54, "position": "bottom", "animation": style.get("caption_anim", "fade"), "bg_opacity": 0.55}
            for cue in cues:
                clips.append(_text_clip("S1", "subtitle", cue["text"], cue["start"], cue["end"] - cue["start"], sub_style, new_id()))
            decide("Subtitr", f"Transkripsiyadan {len(cues)} ta subtitr qatori timeline vaqtiga moslab joylandi.")
            pipeline_stt = {"status": "done", "detail": f"{len(cues)} ta subtitr"}
        else:
            warnings.append("Subtitr so'raldi, lekin transkripsiya yo'q (Whisper o'rnatilmagan/yoqilmagan yoki hali bajarilmagan). Subtitr QO'SHILMADI — keyin qo'lda yoki Whisper bilan qo'shing.")
            pipeline_stt = {"status": "unavailable", "detail": "Transkripsiya mavjud emas"}
    title_text = (options.get("title_text") or "").strip()
    cta_text = (options.get("cta_text") or "").strip()
    big = {"size": 84, "position": "middle", "animation": "fade", "bg_opacity": 0.0, "outline": 3}
    if style["title"] in ("intro", "intro_cta") and title_text:
        clips.append(_text_clip("T1", "text", title_text, 0.3, min(3.0, total - 0.3), big, new_id()))
        decide("Sarlavha", "Siz kiritgan sarlavha boshiga qo'yildi.")
    if style["title"] == "intro_cta" and cta_text and total > 4:
        clips.append(_text_clip("T1", "text", cta_text, max(0.0, total - 3.0), 2.8, big, new_id()))
        decide("CTA", "Siz kiritgan CTA matni oxiriga qo'yildi.")
    if style["title"] == "intro_cta" and not (title_text or cta_text):
        warnings.append("Commercial uslubi uchun sarlavha/CTA matnini kiritmadingiz — matn qo'shilmadi (tizim matn to'qimaydi).")

    pipeline = _pipeline(analyses, assets, options, pipeline_stt, music is not None, bool(clips))
    return {"style_id": style_id, "variant": variant["key"], "variant_name": variant["name"], "clips": clips,
            "duration": round(total, 2), "settings": {"grade": grade_id}, "warnings": warnings, "decisions": decisions,
            "pipeline": pipeline, "implemented": IMPLEMENTED, "not_available": NOT_AVAILABLE,
            "stats": {"candidates": len(cands), "selected": sum(1 for c in clips if c["track"] == "V1"),
                      "beats": len(beats) if do_beats else 0, "bpm": bpm if do_beats else None}}


def _pipeline(analyses: dict, assets: list, options: dict, stt: dict, has_music: bool, built: bool) -> list[dict[str, str]]:
    have = lambda kind: any(kind in v for v in analyses.values())  # noqa: E731
    prompt_engine = options.get("prompt_engine", "keywords")
    steps = [
        ("Materiallarni tahlil qilish", "done", f"{len(assets)} ta fayl (ffprobe metadata)"),
        ("Video sahnalarini aniqlash", "done" if have("scenes") else "skipped", "FFmpeg scene detection (algoritm, AI emas)"),
        ("Kadrlarni baholash", "done" if have("scenes") else "skipped", "numpy: o'tkirlik, ekspozitsiya, kontrast, harakat (evristika, AI emas)"),
        ("Ovoz va musiqani tahlil qilish", "done" if have("audio") else "skipped", "numpy: energiya, beat grid" if have("audio") else "Audio tahlili bajarilmagan"),
        ("Nutqni matnga aylantirish", stt["status"] if stt["status"] != "skipped" else ("done" if have("transcript") else "skipped"),
         stt["detail"] if stt["status"] != "skipped" else ("Whisper transkripsiyasi mavjud" if have("transcript") else "Transkripsiya yo'q")),
        ("Mazmunni aniqlash (vision-language)", "unavailable", "VLM model ulanmagan — kadr mazmuni tushunilmaydi, faqat vizual metrikalar ishlatildi"),
        ("Promptni tushunish", "done", "Lokal LLM (Ollama)" if prompt_engine.startswith("ollama") else "Kalit so'zlar tahlili (LLM ishlatilmadi)"),
        ("Montaj uslubini tanlash", "done", "Foydalanuvchi tanlovi"),
        ("Kadrlar ketma-ketligini rejalashtirish", "done" if built else "error", "Algoritmik tanlash va tartiblash"),
        ("Montaj vaqt jadvalini yaratish", "done" if built else "error", "Timeline JSON (tekshiruvdan o'tgan)"),
        ("Transition va effektlarni belgilash", "done", "Uslub parametrlari bo'yicha"),
        ("Audio va subtitrlarni joylashtirish", "done" if (has_music or stt["status"] == "done") else "partial", "Mavjud materiallar bo'yicha"),
        ("Render qilish", "pending", "Editor sahifasida 'Render' tugmasi bilan"),
        ("Natijani tekshirish", "pending", "Render tugagach ffprobe bilan avtomatik tekshiriladi"),
    ]
    return [{"step": i + 1, "name": n, "status": s, "detail": d} for i, (n, s, d) in enumerate(steps)]


# --------------------------------------------------------------------- podcast / intervyu

def _plan_speech(style, videos, audios, analyses, options, opt, sub_want, grade_id, new_id, max_seconds, decisions,
                 warnings, variant) -> dict[str, Any]:
    sources = videos + audios
    if not sources:
        raise PlanError("Podcast/intervyu uchun video yoki audio fayl kerak.")
    clips: list[dict[str, Any]] = []
    t = 0.0
    pad = 0.12 if variant["key"] != "B" else 0.06
    min_sil = {"A": 0.6, "B": 0.4, "C": 0.9}[variant["key"]]
    removed = 0.0
    for a in sources:
        if not a.get("has_audio"):
            continue
        sil_an = analyses.get(a["id"], {}).get("silence")
        if not sil_an:
            raise PlanError(f"'{a['orig_name']}' uchun sukunat tahlili yo'q. Avval 'Tahlil qilish' ni bajaring.")
        dur = a["duration"]
        sils = [s for s in sil_an["data"]["segments"] if s["end"] - s["start"] >= min_sil]
        keep: list[tuple[float, float]] = []
        cur = 0.0
        for s in sils:
            a0, a1 = cur, s["start"] + pad
            if a1 - a0 >= 0.4:
                keep.append((max(0.0, a0), min(dur, a1)))
            else:
                removed += 0
            removed += max(0.0, (s["end"] - pad) - (s["start"] + pad))
            cur = max(cur, s["end"] - pad)
        if dur - cur >= 0.4:
            keep.append((cur, dur))
        if not keep:
            keep = [(0.0, dur)]
        for (k0, k1) in keep:
            if t + (k1 - k0) > max_seconds:
                warnings.append("Natija loyiha maksimal davomiyligidan oshdi: oxiri kesildi.")
                break
            track, kind = ("V1", "video") if a["kind"] == "video" else ("A1", "audio")
            clips.append({"id": new_id(), "track": track, "kind": kind, "asset_id": a["id"], "src_in": round(k0, 3),
                          "src_out": round(k1, 3), "tl_start": round(t, 3), "tl_duration": round(k1 - k0, 3), "speed": 1,
                          "volume": 1.0, "fade_in": 0.0, "fade_out": 0.0, "transition": {"type": "none", "duration": 0},
                          "effects": {"grade": grade_id}, "content": {}, "label": a["orig_name"][:40]})
            t += k1 - k0
    if not clips:
        raise PlanError("Audio oqimi bor fayl topilmadi.")
    decide("Sukutlarni kesish", f"FFmpeg silencedetect ({min_sil:g} s dan uzun sukunatlar) bo'yicha jami ~{removed:.1f} s sukunat olib tashlandi; har bir kesim atrofida {pad:g} s zaxira qoldirildi.")
    decide("Takroriy gaplar", "Keraksiz takrorlarni avtomatik topish va spiker ajratish hozircha MAVJUD EMAS (nutq mazmunini tushunadigan model talab qilinadi).")
    pipeline_stt = {"status": "skipped", "detail": "Subtitr so'ralmagan"}
    if sub_want:
        transcripts = {aid: v["transcript"]["data"] for aid, v in analyses.items() if "transcript" in v}
        cues = _map_transcript([c for c in clips if c["kind"] == "video"], transcripts)
        if not cues and any(c["kind"] == "audio" for c in clips):
            warnings.append("Audio-only fayl uchun subtitr burn-in video kerak bo'lgani sababli qo'shilmadi.")
        if cues:
            for cue in cues:
                clips.append(_text_clip("S1", "subtitle", cue["text"], cue["start"], cue["end"] - cue["start"],
                                        {"size": 54, "position": "bottom", "animation": "fade", "bg_opacity": 0.55}, new_id()))
            pipeline_stt = {"status": "done", "detail": f"{len(cues)} ta subtitr"}
            decide("Subtitr", f"{len(cues)} ta qator transkripsiyadan vaqt moslab qo'yildi.")
        elif not transcripts:
            warnings.append("Subtitr so'raldi, lekin transkripsiya yo'q (Whisper). Subtitr QO'SHILMADI.")
            pipeline_stt = {"status": "unavailable", "detail": "Transkripsiya mavjud emas"}
    total = max(c["tl_start"] + c["tl_duration"] for c in clips)
    return {"style_id": style["id"], "variant": variant["key"], "variant_name": variant["name"], "clips": clips,
            "duration": round(total, 2), "settings": {"grade": grade_id}, "warnings": warnings, "decisions": decisions,
            "pipeline": _pipeline(analyses, videos + audios, options, pipeline_stt, False, True),
            "implemented": IMPLEMENTED, "not_available": NOT_AVAILABLE,
            "stats": {"candidates": len(clips), "selected": len(clips), "beats": 0, "bpm": None}}
