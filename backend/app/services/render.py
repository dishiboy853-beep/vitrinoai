"""Render dvigateli (FFmpeg).

Tuzilma (45 daqiqagacha loyihalar uchun):
  1. Timeline ~90 soniyalik OYNALARGA bo'linadi (chegaralar kadr to'rida va iloji bo'lsa clip'lar orasida).
  2. Har bir oyna uchun alohida: video segment (H.264/H.265, ovozsiz) va audio segment (PCM WAV).
  3. Har bir tugagan oyna diskka saqlanadi (checkpoint + spetsifikatsiya xeshi) — render uzilsa, qayta
     urinishda tugallangan oynalar qayta hisoblanmaydi.
  4. Segmentlar `-c copy` bilan birlashtiriladi, audio bir marta AAC ga kodlanadi.
  5. Natija ffprobe bilan TEKSHIRILADI (davomiylik, o'lcham, oqimlar). Tekshiruvdan o'tmasa "tayyor" deyilmaydi.
Butun video hech qachon xotiraga yuklanmaydi.
"""
from __future__ import annotations

import bisect
import hashlib
import json
import math
import shutil
from pathlib import Path
from typing import Any, Callable

from ..styles import GRADES
from . import ff, subtitles

FPS_OPTIONS = (24, 25, 30, 50, 60)
HEIGHT_OPTIONS = (480, 720, 1080, 2160)
CODECS = ("h264", "h265")
QUALITIES = {
    "draft": {"preset": "ultrafast", "crf": 28, "crf265": 32},
    "standard": {"preset": "veryfast", "crf": 22, "crf265": 26},
    "high": {"preset": "medium", "crf": 18, "crf265": 22},
}
SEGMENT_SECONDS = 90.0
VISUAL_TRACKS = ["V1", "V2", "I1"]

Stage = Callable[[str, float], None]


class RenderError(Exception):
    pass


def normalize_settings(raw: dict[str, Any]) -> dict[str, Any]:
    s = {
        "height": int(raw.get("height", 1080)), "fps": int(raw.get("fps", 30)), "codec": str(raw.get("codec", "h264")),
        "quality": str(raw.get("quality", "standard")), "burn_subtitles": bool(raw.get("burn_subtitles", True)),
    }
    if s["height"] not in HEIGHT_OPTIONS:
        raise RenderError(f"Ruxsat etilgan o'lchamlar: {', '.join(str(h) + 'p' for h in HEIGHT_OPTIONS)}")
    if s["fps"] not in FPS_OPTIONS:
        raise RenderError(f"Ruxsat etilgan FPS: {', '.join(map(str, FPS_OPTIONS))}")
    if s["codec"] not in CODECS:
        raise RenderError("Kodek h264 yoki h265 bo'lishi kerak.")
    if s["quality"] not in QUALITIES:
        raise RenderError("Sifat: draft, standard yoki high.")
    return s


def output_size(pw: int, ph: int, short_side: int) -> tuple[int, int]:
    if pw >= ph:
        h = short_side
        w = int(round(short_side * pw / ph / 2)) * 2
    else:
        w = short_side
        h = int(round(short_side * ph / pw / 2)) * 2
    return max(2, w // 2 * 2), max(2, h // 2 * 2)


def check_paths_safe(*paths: Path) -> None:
    for p in paths:
        s = str(p)
        if "'" in s or "\\" in s or "\n" in s:
            raise RenderError("Ma'lumotlar papkasi yo'lida ' yoki \\ belgisi bo'lmasligi kerak (FFmpeg filtr cheklovi).")


# ----------------------------------------------------------------------------- tayyorgarlik

def decorate(clips: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Har bir clip uchun o'tishlardan kelib chiqqan fade davomiyliklarini hisoblaydi."""
    out = [dict(c) for c in clips]
    by_track: dict[str, list[dict[str, Any]]] = {}
    for c in out:
        by_track.setdefault(c["track"], []).append(c)
    for items in by_track.values():
        items.sort(key=lambda z: z["tl_start"])
        for i, c in enumerate(items):
            nxt = items[i + 1] if i + 1 < len(items) else None
            td = c["transition"]["duration"] if c["transition"]["type"] != "none" else 0.0
            c["vis_fi"] = max(c["fade_in"], td)
            c["aud_fi"] = max(c["fade_in"], td)
            ntd = nxt["transition"]["duration"] if nxt and nxt["transition"]["type"] != "none" else 0.0
            ntype = nxt["transition"]["type"] if nxt else "none"
            c["vis_fo"] = max(c["fade_out"], ntd if ntype == "dip" else 0.0)
            c["aud_fo"] = max(c["fade_out"], ntd)
    return out


def clip_to_window(c: dict[str, Any], a: float, b: float) -> dict[str, Any] | None:
    s, e = c["tl_start"], c["tl_start"] + c["tl_duration"]
    if e <= a + 1e-6 or s >= b - 1e-6:
        return None
    ns, ne = max(s, a), min(e, b)
    head, tail = ns - s, e - ne
    w = dict(c)
    w["tl_start"] = ns - a
    w["tl_duration"] = ne - ns
    if c["kind"] in ("video", "audio"):
        w["src_in"] = c["src_in"] + head * c["speed"]
        w["src_out"] = w["src_in"] + w["tl_duration"] * c["speed"]
    for key in ("vis_fi", "aud_fi"):
        w[key] = max(0.0, c[key] - head) if head > 0 else c[key]
    for key in ("vis_fo", "aud_fo"):
        w[key] = 0.0 if tail > 1e-6 else c[key]
    return w


def plan_windows(clips: list[dict[str, Any]], total_frames: int, fps: int, seg_seconds: float | None = None) -> list[tuple[int, int]]:
    """Kadr to'ri bo'yicha oynalar (boshlanish_kadr, tugash_kadr). Chegara iloji boricha vizual clip'lar orasida."""
    target = max(1, int((seg_seconds or SEGMENT_SECONDS) * fps))
    vis = [c for c in clips if c["track"] in VISUAL_TRACKS]
    spans = [(int(round(c["tl_start"] * fps)), int(round((c["tl_start"] + c["tl_duration"]) * fps))) for c in vis]
    cands = sorted({s for s, _ in spans} | {e for _, e in spans})

    def spanned(f: int) -> bool:
        return any(s < f < e for s, e in spans)

    bounds = [0]
    while total_frames - bounds[-1] > target * 1.5:
        t = bounds[-1] + target
        lo, hi = t - target // 3, t + target // 3
        i = bisect.bisect_left(cands, lo)
        best = None
        while i < len(cands) and cands[i] <= hi:
            f = cands[i]
            if f > bounds[-1] and not spanned(f) and (best is None or abs(f - t) < abs(best - t)):
                best = f
            i += 1
        nxt = best if best is not None else t
        bounds.append(min(nxt, total_frames - 1))
    bounds.append(total_frames)
    return [(a, b) for a, b in zip(bounds[:-1], bounds[1:]) if b > a]


# ----------------------------------------------------------------------------- filtr yig'ish

def _atempo_chain(speed: float) -> list[str]:
    out: list[str] = []
    s = speed
    while s > 2.0 + 1e-9:
        out.append("atempo=2.0")
        s /= 2.0
    while s < 0.5 - 1e-9:
        out.append("atempo=0.5")
        s /= 0.5
    if abs(s - 1.0) > 1e-6:
        out.append(f"atempo={s:.6f}")
    return out


def _visual_chain(c: dict[str, Any], ctx: dict[str, Any]) -> str:
    e = c["effects"]
    W, H, fps, ratio = ctx["W"], ctx["H"], ctx["fps"], ctx["ratio"]
    f: list[str] = []
    f.append(f"setpts=(PTS-STARTPTS)/{c['speed']:.6f}" if c["kind"] == "video" else "setpts=PTS-STARTPTS")
    f.append(f"fps={fps}")
    crop = e.get("crop")
    if crop:
        f.append(f"crop='iw*{crop['w']:.5f}':'ih*{crop['h']:.5f}':'iw*{crop['x']:.5f}':'ih*{crop['y']:.5f}'")
    s = e["scale"]
    tw, th = f"trunc({W}*{s:.5f}/2)*2", f"trunc({H}*{s:.5f}/2)*2"
    if e.get("fit") == "cover":
        f.append(f"scale=w='{tw}':h='{th}':force_original_aspect_ratio=increase:flags=bicubic,crop=w='{tw}':h='{th}'")
    else:
        f.append(f"scale=w='{tw}':h='{th}':force_original_aspect_ratio=decrease:flags=bicubic")
    if abs(e["rotate"]) > 1e-6:
        rad = f"{e['rotate']:.4f}*PI/180"
        f.append(f"format=yuva420p,rotate='{rad}':ow='rotw({rad})':oh='roth({rad})':c=none")
    vf = GRADES.get(e.get("grade", "none"), GRADES["none"])["vf"]
    if vf:
        f.append(vf)
    if abs(e["brightness"]) > 1e-6 or abs(e["contrast"] - 1) > 1e-6 or abs(e["saturation"] - 1) > 1e-6:
        f.append(f"eq=brightness={e['brightness']:.4f}:contrast={e['contrast']:.4f}:saturation={e['saturation']:.4f}")
    f.append("format=yuva420p")
    dur = c["tl_duration"]
    if c["vis_fi"] > 1e-3:
        f.append(f"fade=t=in:st=0:d={min(c['vis_fi'], dur):.4f}:alpha=1")
    if c["vis_fo"] > 1e-3:
        d = min(c["vis_fo"], dur)
        f.append(f"fade=t=out:st={max(0.0, dur - d):.4f}:d={d:.4f}:alpha=1")
    f.append(f"setpts=PTS+{c['tl_start']:.5f}/TB")
    return ",".join(f)


def build_video_command(window_clips: list[dict[str, Any]], ctx: dict[str, Any], frames: int, out_path: Path,
                        ass_path: Path | None) -> list[str]:
    W, H, fps = ctx["W"], ctx["H"], ctx["fps"]
    seg_dur = frames / fps
    inputs: list[str] = []
    chains: list[str] = []
    visuals = [c for c in window_clips if c["track"] in VISUAL_TRACKS]
    visuals.sort(key=lambda z: (VISUAL_TRACKS.index(z["track"]), z["tl_start"]))
    for k, c in enumerate(visuals):
        path = ctx["paths"][c["asset_id"]]
        if c["kind"] == "video":
            inputs += ["-an", "-ss", f"{c['src_in']:.4f}", "-t", f"{c['src_out'] - c['src_in'] + 0.1:.4f}", "-i", str(path)]
        else:
            inputs += ["-loop", "1", "-framerate", str(fps), "-t", f"{c['tl_duration'] + 0.1:.4f}", "-i", str(path)]
        chains.append(f"[{k}:v]{_visual_chain(c, ctx)}[v{k}]")
    chains.insert(0, f"color=c=black:s={W}x{H}:r={fps}:d={seg_dur:.5f},format=yuv420p[b0]")
    last = "b0"
    for k, c in enumerate(visuals):
        e = c["effects"]
        px, py = e["pos_x"] * ctx["ratio"], e["pos_y"] * ctx["ratio"]
        s0, s1 = c["tl_start"], c["tl_start"] + c["tl_duration"]
        chains.append(
            f"[{last}][v{k}]overlay=x='(W-w)/2+({px:.3f})':y='(H-h)/2+({py:.3f})':format=auto:eof_action=pass:repeatlast=0:"
            f"enable='between(t,{s0:.5f},{s1:.5f})'[b{k + 1}]")
        last = f"b{k + 1}"
    if ass_path is not None:
        chains.append(f"[{last}]ass='{ass_path}'[vo]")
    else:
        chains.append(f"[{last}]null[vo]")
    q = QUALITIES[ctx["quality"]]
    args = inputs + ["-filter_complex", ";".join(chains), "-map", "[vo]"]
    if ctx["codec"] == "h265":
        args += ["-c:v", "libx265", "-preset", q["preset"], "-crf", str(q["crf265"]), "-tag:v", "hvc1",
                 "-x265-params", "log-level=error"]
    else:
        args += ["-c:v", "libx264", "-preset", q["preset"], "-crf", str(q["crf"])]
    args += ["-pix_fmt", "yuv420p", "-r", str(fps), "-fps_mode", "cfr", "-frames:v", str(frames), "-g", str(fps * 2),
             "-an", "-f", "mp4", str(out_path)]
    return args


def build_audio_command(window_clips: list[dict[str, Any]], ctx: dict[str, Any], frames: int, out_path: Path) -> list[str]:
    seg_dur = frames / ctx["fps"]
    sources = []
    for c in window_clips:
        if c["kind"] == "audio" or (c["kind"] == "video" and ctx["assets"][c["asset_id"]].get("has_audio")):
            sources.append(c)
    args = ["-f", "lavfi", "-t", f"{seg_dur:.5f}", "-i", "anullsrc=r=48000:cl=stereo"]
    chains: list[str] = []
    labels = ["[0:a]"]
    for k, c in enumerate(sources, start=1):
        path = ctx["paths"][c["asset_id"]]
        args += ["-vn", "-ss", f"{c['src_in']:.4f}", "-t", f"{c['src_out'] - c['src_in'] + 0.1:.4f}", "-i", str(path)]
        f = ["aresample=48000", "aformat=sample_fmts=fltp:channel_layouts=stereo"] + _atempo_chain(c["speed"])
        dur = c["tl_duration"]
        f.append(f"atrim=0:{dur:.5f}")
        f.append("asetpts=PTS-STARTPTS")
        if c["aud_fi"] > 1e-3:
            f.append(f"afade=t=in:st=0:d={min(c['aud_fi'], dur):.4f}")
        if c["aud_fo"] > 1e-3:
            d = min(c["aud_fo"], dur)
            f.append(f"afade=t=out:st={max(0.0, dur - d):.4f}:d={d:.4f}")
        if abs(c["volume"] - 1.0) > 1e-6:
            f.append(f"volume={c['volume']:.4f}")
        ms = int(round(c["tl_start"] * 1000))
        if ms > 0:
            f.append(f"adelay={ms}:all=1")
        chains.append(f"[{k}:a]{','.join(f)}[a{k}]")
        labels.append(f"[a{k}]")
    chains.append(f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0:duration=first:dropout_transition=0,"
                  f"alimiter=limit=0.95[ao]")
    args += ["-filter_complex", ";".join(chains), "-map", "[ao]", "-t", f"{seg_dur:.5f}", "-c:a", "pcm_s16le",
             "-ar", "48000", "-ac", "2", str(out_path)]
    return args


# ----------------------------------------------------------------------------- asosiy oqim

def preflight(snapshot: dict[str, Any], settings: dict[str, Any], assets: dict[str, dict[str, Any]],
              paths: dict[str, Path], free_bytes: int) -> list[str]:
    """Render boshlashdan oldin muammolarni topadi (foydalanuvchiga tushunarli xabar bilan)."""
    problems: list[str] = []
    caps = ff.capabilities()
    if not caps["available"]:
        problems.append(caps.get("error") or "FFmpeg mavjud emas.")
        return problems
    if settings["codec"] == "h265" and not caps["encoders"].get("libx265"):
        problems.append("Bu FFmpeg build'ida H.265 (libx265) yo'q. H.264 ni tanlang.")
    clips = snapshot["clips"]
    if not clips:
        problems.append("Timeline bo'sh.")
    has_text = any(c["kind"] == "text" or (c["kind"] == "subtitle" and settings["burn_subtitles"]) for c in clips)
    if has_text and not caps["filters"].get("ass"):
        problems.append("Bu FFmpeg build'ida libass yo'q: subtitr/matnni videoga joylab bo'lmaydi. Subtitr burn-in ni o'chiring yoki libass bilan build o'rnating.")
    for aid, p in paths.items():
        if not p.is_file():
            problems.append(f"Manba fayl diskda topilmadi: {assets[aid]['orig_name']}")
    D = max((c["tl_start"] + c["tl_duration"] for c in clips), default=0.0)
    W, H = output_size(snapshot["settings"]["width"], snapshot["settings"]["height"], settings["height"])
    need = int(D * (1.5e6 * (H / 1080.0) ** 2 + 0.25e6) * 2 + 3e8)
    if free_bytes < need:
        problems.append(f"Diskda joy yetarli emas: kamida ~{need / 1e9:.1f} GB kerak, bo'sh: {free_bytes / 1e9:.1f} GB.")
    return problems


def render(snapshot: dict[str, Any], settings: dict[str, Any], assets: dict[str, dict[str, Any]], paths: dict[str, Path],
           work_dir: Path, final_path: Path, on_stage: Stage, cancel: Callable[[], bool], log: Callable[[str], None]) -> dict[str, Any]:
    clips = decorate(snapshot["clips"])
    ps = snapshot["settings"]
    D = max(c["tl_start"] + c["tl_duration"] for c in clips)
    fps = settings["fps"]
    W, H = output_size(ps["width"], ps["height"], settings["height"])
    ratio = H / float(ps["height"])
    total_frames = int(math.ceil(D * fps - 1e-6))
    if total_frames < 2:
        raise RenderError("Timeline juda qisqa (kamida 2 kadr).")
    work_dir.mkdir(parents=True, exist_ok=True)
    check_paths_safe(work_dir, final_path)
    ctx = {"W": W, "H": H, "fps": fps, "ratio": ratio, "paths": paths, "assets": assets,
           "quality": settings["quality"], "codec": settings["codec"]}
    text_items = [c for c in clips if c["kind"] == "text" or (c["kind"] == "subtitle" and settings["burn_subtitles"])]
    windows = plan_windows(clips, total_frames, fps)
    log(f"Render: {W}x{H} @ {fps} FPS, {settings['codec']}, davomiyligi {D:.2f} s, {len(windows)} ta oyna")
    asset_sig = {aid: [assets[aid]["size_bytes"], assets[aid].get("duration")] for aid in paths}

    vfiles: list[Path] = []
    afiles: list[Path] = []
    done_frames = 0
    for i, (fa, fb) in enumerate(windows):
        if cancel():
            raise ff.Canceled()
        a, b = fa / fps, fb / fps
        frames = fb - fa
        wclips = [w for w in (clip_to_window(c, a, b) for c in clips) if w is not None]
        spec = hashlib.sha256(json.dumps([wclips, [W, H, fps, settings["codec"], settings["quality"]], asset_sig, text_items and 1],
                                         sort_keys=True, default=str).encode()).hexdigest()
        vpath, apath = work_dir / f"v_{i:04d}.mp4", work_dir / f"a_{i:04d}.wav"
        ok_file = work_dir / f"w_{i:04d}.ok"
        vfiles.append(vpath)
        afiles.append(apath)
        if ok_file.is_file() and ok_file.read_text() == spec and vpath.is_file() and apath.is_file():
            log(f"Oyna {i + 1}/{len(windows)} avval tugagan (checkpoint) — o'tkazib yuborildi")
            done_frames += frames
            on_stage(f"Oyna {i + 1}/{len(windows)} (tayyor)", 0.9 * done_frames / total_frames)
            continue
        ok_file.unlink(missing_ok=True)
        base = 0.9 * done_frames / total_frames
        span = 0.9 * frames / total_frames
        on_stage(f"Audio {i + 1}/{len(windows)}", base)
        a_tmp = work_dir / f"a_{i:04d}.part.wav"
        res = ff.run(build_audio_command(wclips, ctx, frames, a_tmp) + [], total_duration=frames / fps, cancel=cancel,
                     on_progress=lambda p, base=base, span=span: on_stage(f"Audio {i + 1}/{len(windows)}", base + 0.1 * span * p),
                     pre_args=[])
        if res.returncode != 0:
            raise RenderError("Audio render xatosi:\n" + ff.tail(res.stderr))
        a_tmp.replace(apath)
        ass_path = None
        if text_items:
            ass = subtitles.build_ass(text_items, W, H, (a, b))
            if ass:
                ass_path = work_dir / f"t_{i:04d}.ass"
                ass_path.write_text(ass, encoding="utf-8")
        v_tmp = work_dir / f"v_{i:04d}.part.mp4"
        cmd = build_video_command(wclips, ctx, frames, v_tmp, ass_path)
        res = ff.run(cmd, total_duration=frames / fps, cancel=cancel,
                     on_progress=lambda p, base=base, span=span: on_stage(f"Video {i + 1}/{len(windows)}", base + span * (0.1 + 0.9 * p)))
        if res.returncode != 0:
            raise RenderError("Video render xatosi:\n" + ff.tail(res.stderr))
        v_tmp.replace(vpath)
        ok_file.write_text(spec)
        done_frames += frames
        log(f"Oyna {i + 1}/{len(windows)} tayyor ({a:.1f}–{b:.1f} s)")

    on_stage("Birlashtirish", 0.92)
    if cancel():
        raise ff.Canceled()
    vlist, alist = work_dir / "video.txt", work_dir / "audio.txt"
    vlist.write_text("".join(f"file '{p}'\n" for p in vfiles))
    alist.write_text("".join(f"file '{p}'\n" for p in afiles))
    final_path.parent.mkdir(parents=True, exist_ok=True)
    part = final_path.with_suffix(".part.mp4")
    args = ["-f", "concat", "-safe", "0", "-i", str(vlist), "-f", "concat", "-safe", "0", "-i", str(alist),
            "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
            "-movflags", "+faststart"]
    if settings["codec"] == "h265":
        args += ["-tag:v", "hvc1"]
    args += ["-f", "mp4", str(part)]
    res = ff.run(args, total_duration=D, cancel=cancel,
                 on_progress=lambda p: on_stage("Birlashtirish", 0.92 + 0.05 * p))
    if res.returncode != 0:
        raise RenderError("Birlashtirish xatosi:\n" + ff.tail(res.stderr))
    part.replace(final_path)

    on_stage("Tekshirish", 0.98)
    info = verify_output(final_path, D, W, H)
    log(f"Tekshiruv muvaffaqiyatli: {info['duration']:.2f} s, {info['width']}x{info['height']}, {info['size_bytes'] / 1e6:.1f} MB")
    shutil.rmtree(work_dir, ignore_errors=True)
    return info


def verify_output(path: Path, expected_duration: float, W: int, H: int) -> dict[str, Any]:
    """Faylni ffprobe bilan haqiqatan tekshiradi. Aks holda RenderError."""
    if not path.is_file() or path.stat().st_size < 1024:
        raise RenderError("Render fayli yaratilmadi yoki bo'sh.")
    try:
        data = ff.probe(path)
    except ff.FFmpegError as exc:
        raise RenderError(f"Natija fayli o'qilmadi: {exc}") from exc
    v = next((s for s in data["streams"] if s["codec_type"] == "video"), None)
    a = next((s for s in data["streams"] if s["codec_type"] == "audio"), None)
    if v is None:
        raise RenderError("Natijada video oqimi yo'q.")
    dur = float(data["format"].get("duration") or 0)
    tol = max(0.6, expected_duration * 0.02)
    if abs(dur - expected_duration) > tol:
        raise RenderError(f"Natija davomiyligi mos emas: kutilgan {expected_duration:.2f} s, haqiqiy {dur:.2f} s.")
    if int(v["width"]) != W or int(v["height"]) != H:
        raise RenderError(f"Natija o'lchami mos emas: kutilgan {W}x{H}, haqiqiy {v['width']}x{v['height']}.")
    num, _, den = (v.get("avg_frame_rate") or "0/1").partition("/")
    fps = float(num) / float(den) if den and float(den) else None
    return {"duration": dur, "width": int(v["width"]), "height": int(v["height"]), "fps": fps,
            "video_codec": v.get("codec_name"), "has_audio": a is not None, "size_bytes": path.stat().st_size}
