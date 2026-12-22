"""Media tekshiruv va tayyorlash: probe, tasniflash, thumbnail, proxy, waveform, avatar."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any, Callable

import numpy as np

from ..config import settings
from . import ff

VIDEO_EXT = {"mp4", "mov", "webm"}
IMAGE_EXT = {"jpg", "jpeg", "png", "webp"}
AUDIO_EXT = {"mp3", "wav", "m4a"}
ALL_EXT = VIDEO_EXT | IMAGE_EXT | AUDIO_EXT

_FORMAT_OK = {
    "mp4": {"mov", "mp4"}, "mov": {"mov", "mp4"}, "m4a": {"mov", "mp4", "m4a"},
    "webm": {"matroska", "webm"}, "mp3": {"mp3"}, "wav": {"wav"},
    "jpg": {"image2", "jpeg_pipe"}, "jpeg": {"image2", "jpeg_pipe"},
    "png": {"image2", "png_pipe"}, "webp": {"image2", "webp_pipe"},
}
MAX_IMAGE_SIDE = 16384


class MediaError(Exception):
    pass


def _fps(stream: dict) -> float | None:
    for key in ("avg_frame_rate", "r_frame_rate"):
        raw = stream.get(key) or ""
        if "/" in raw:
            a, _, b = raw.partition("/")
            try:
                if float(b) > 0 and float(a) > 0:
                    return round(float(a) / float(b), 3)
            except ValueError:
                continue
    return None


def _f(value: Any) -> float | None:
    try:
        v = float(value)
        return v if v == v and v != float("inf") else None
    except (TypeError, ValueError):
        return None


def inspect(path: Path, ext: str) -> dict[str, Any]:
    """Faylni ffprobe orqali tekshiradi va tasniflaydi. Yaroqsiz bo'lsa MediaError."""
    ext = ext.lower().lstrip(".")
    if ext not in ALL_EXT:
        raise MediaError("Bu format qo'llab-quvvatlanmaydi. MP4, MOV, WebM, JPG, PNG, WebP, MP3, WAV, M4A yuklang.")
    try:
        data = ff.probe(path)
    except ff.FFmpegError as exc:
        raise MediaError(str(exc)) from exc
    fmt = data.get("format", {})
    format_names = set((fmt.get("format_name") or "").split(","))
    if not format_names & _FORMAT_OK[ext]:
        raise MediaError(f"Fayl mazmuni '.{ext}' kengaytmasiga mos kelmaydi (aniqlangan format: {fmt.get('format_name')}).")
    streams = data.get("streams", [])
    vstreams = [s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")]
    astreams = [s for s in streams if s.get("codec_type") == "audio"]

    info: dict[str, Any] = {
        "ext": "jpg" if ext == "jpeg" else ext, "container": fmt.get("format_name"),
        "size_bytes": int(fmt.get("size") or path.stat().st_size),
        "bit_rate": int(fmt["bit_rate"]) if fmt.get("bit_rate", "").isdigit() else None,
        "duration": _f(fmt.get("duration")), "width": None, "height": None, "fps": None,
        "has_audio": bool(astreams), "video_codec": None, "audio_codec": None, "meta": {},
    }

    if ext in IMAGE_EXT:
        if not vstreams:
            raise MediaError("Rasm fayli o'qilmadi.")
        v = vstreams[0]
        info.update(kind="image", width=v.get("width"), height=v.get("height"), video_codec=v.get("codec_name"),
                    duration=None, has_audio=False)
        if not info["width"] or not info["height"] or max(info["width"], info["height"]) > MAX_IMAGE_SIDE:
            raise MediaError("Rasm o'lchami noto'g'ri yoki juda katta.")
        return info

    if ext in AUDIO_EXT or (not vstreams and astreams):
        if not astreams:
            raise MediaError("Faylda audio oqimi topilmadi.")
        if info["duration"] is None or info["duration"] <= 0:
            raise MediaError("Audio davomiyligini aniqlab bo'lmadi (fayl buzilgan bo'lishi mumkin).")
        info.update(kind="audio", audio_codec=astreams[0].get("codec_name"), has_audio=True)
        info["meta"] = {"sample_rate": astreams[0].get("sample_rate"), "channels": astreams[0].get("channels")}
        return info

    if not vstreams:
        raise MediaError("Faylda video oqimi topilmadi.")
    v = vstreams[0]
    dur = info["duration"] or _f(v.get("duration"))
    if dur is None or dur <= 0:
        raise MediaError("Video davomiyligini aniqlab bo'lmadi (fayl buzilgan bo'lishi mumkin).")
    w, h = v.get("width"), v.get("height")
    if not w or not h:
        raise MediaError("Video o'lchami aniqlanmadi.")
    rotation = 0
    for sd in v.get("side_data_list", []) or []:
        if "rotation" in sd:
            rotation = int(sd["rotation"])
    tags_rot = (v.get("tags") or {}).get("rotate")
    if tags_rot:
        try:
            rotation = int(tags_rot)
        except ValueError:
            pass
    if abs(rotation) in (90, 270):
        w, h = h, w
    info.update(
        kind="video", duration=dur, width=w, height=h, fps=_fps(v), video_codec=v.get("codec_name"),
        audio_codec=astreams[0].get("codec_name") if astreams else None,
    )
    a0 = astreams[0] if astreams else {}
    info["meta"] = {
        "pix_fmt": v.get("pix_fmt"), "rotation": rotation, "video_start": _f(v.get("start_time")),
        "audio_start": _f(a0.get("start_time")), "video_duration": _f(v.get("duration")),
        "audio_duration": _f(a0.get("duration")), "sample_rate": a0.get("sample_rate"), "channels": a0.get("channels"),
    }
    return info


def decode_check(path: Path, kind: str) -> str | None:
    """Fayl boshini haqiqatan dekod qilib ko'radi. Muammo bo'lsa xabar qaytaradi."""
    if kind == "image":
        args = ["-i", str(path), "-frames:v", "1", "-f", "null", "-"]
    else:
        args = ["-t", "3", "-i", str(path), "-f", "null", "-"]
    try:
        res = ff.run(args, timeout=60)
    except ff.FFmpegError:
        return "Faylni tekshirish vaqti tugadi."
    if res.returncode != 0:
        return "Fayl dekod qilinmadi (buzilgan bo'lishi mumkin)."
    return None


def make_thumbnail(src: Path, dst: Path, kind: str, duration: float | None) -> bool:
    if kind == "audio":
        return False
    args: list[str] = []
    if kind == "video":
        ss = 0.0 if not duration else min(1.0, duration * 0.1)
        args += ["-ss", f"{ss:.2f}"]
    args += ["-i", str(src), "-frames:v", "1", "-vf", "scale=480:-2:flags=lanczos", "-q:v", "4", str(dst)]
    try:
        res = ff.run(args, timeout=60)
    except ff.FFmpegError:
        return False
    return res.returncode == 0 and dst.is_file() and dst.stat().st_size > 0


def make_avatar(data: bytes, dst: Path) -> bool:
    settings().tmp_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=settings().tmp_dir) as td:
        src = Path(td) / "in.bin"
        src.write_bytes(data)
        try:
            probe = ff.probe(src)
        except ff.FFmpegError:
            return False
        fmt = set((probe.get("format", {}).get("format_name") or "").split(","))
        if not fmt & {"image2", "jpeg_pipe", "png_pipe", "webp_pipe"}:
            return False
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp_out = Path(td) / "out.jpg"
        res = ff.run(["-i", str(src), "-frames:v", "1", "-vf",
                      "scale=256:256:force_original_aspect_ratio=increase,crop=256:256", "-q:v", "3", str(tmp_out)], timeout=60)
        if res.returncode != 0 or not tmp_out.is_file():
            return False
        tmp_out.replace(dst)
        return True


def needs_proxy(info: dict[str, Any]) -> bool:
    if info.get("kind") != "video":
        return False
    codec = (info.get("video_codec") or "").lower()
    if codec not in {"h264", "vp8", "vp9", "av1"}:
        return True
    if (info.get("height") or 0) > 1080 or (info.get("bit_rate") or 0) > 20_000_000:
        return True
    return False


def make_proxy(src: Path, dst: Path, duration: float, has_audio: bool,
               on_progress: Callable[[float], None] | None = None, cancel: Callable[[], bool] | None = None) -> None:
    tmp = dst.with_suffix(".part.mp4")
    args = ["-i", str(src), "-map", "0:v:0", "-vf", "scale=-2:720:flags=bicubic,format=yuv420p", "-c:v", "libx264",
            "-preset", "veryfast", "-crf", "28", "-g", "48", "-pix_fmt", "yuv420p"]
    if has_audio:
        args += ["-map", "0:a:0", "-c:a", "aac", "-b:a", "96k", "-ac", "2"]
    args += ["-movflags", "+faststart", "-f", "mp4", str(tmp)]
    ff.run_checked(args, total_duration=duration, on_progress=on_progress, cancel=cancel)
    tmp.replace(dst)


PEAKS_PER_SEC = 20


def waveform_peaks(src: Path, duration: float, cache: Path) -> dict[str, Any]:
    """Audio to'lqin shakli. Oqim sifatida o'qiladi (butun fayl xotiraga yuklanmaydi). Natija keshlanadi."""
    if cache.is_file():
        try:
            return json.loads(cache.read_text())
        except ValueError:
            pass
    import subprocess

    sr = 8000
    bucket = sr // PEAKS_PER_SEC
    cmd = [ff.ffmpeg(), "-hide_banner", "-nostdin", "-v", "error", "-i", str(src), "-vn", "-ac", "1", "-ar", str(sr),
           "-f", "s16le", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    peaks: list[int] = []
    carry = np.zeros(0, dtype=np.int16)
    assert proc.stdout is not None
    try:
        while True:
            chunk = proc.stdout.read(bucket * 2 * 2000)
            if not chunk:
                break
            if len(chunk) % 2:
                chunk = chunk[:-1]
            arr = np.concatenate([carry, np.frombuffer(chunk, dtype=np.int16)])
            n = (len(arr) // bucket) * bucket
            if n:
                blocks = np.abs(arr[:n].astype(np.int32)).reshape(-1, bucket).max(axis=1)
                peaks.extend(int(v) for v in (blocks * 255 // 32768))
            carry = arr[n:]
        if len(carry):
            peaks.append(int(np.abs(carry.astype(np.int32)).max() * 255 // 32768))
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
    out = {"pps": PEAKS_PER_SEC, "duration": duration, "peaks": peaks}
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(out, separators=(",", ":")))
    return out


def grab_frame(src: Path, dst: Path, t: float, width: int = 480, vf_extra: str | None = None) -> bool:
    vf = f"scale={width}:-2:flags=bicubic"
    if vf_extra:
        vf = f"{vf_extra},{vf}"
    args = ["-ss", f"{max(0.0, t):.3f}", "-i", str(src), "-frames:v", "1", "-vf", vf, "-q:v", "4", str(dst)]
    try:
        res = ff.run(args, timeout=60)
    except ff.FFmpegError:
        return False
    return res.returncode == 0 and dst.is_file() and dst.stat().st_size > 0
