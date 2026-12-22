"""FFmpeg / FFprobe o'rami. Hech qachon shell ishlatilmaydi — argumentlar ro'yxat sifatida beriladi."""
from __future__ import annotations

import json
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Callable

from ..config import settings


class FFmpegError(Exception):
    def __init__(self, message: str, stderr: str = "") -> None:
        super().__init__(message)
        self.stderr = stderr


class Canceled(Exception):
    pass


@dataclass
class RunResult:
    returncode: int
    stderr: str


def ffmpeg() -> str:
    return settings().ffmpeg_bin


def ffprobe_bin() -> str:
    return settings().ffprobe_bin


@lru_cache(maxsize=1)
def capabilities() -> dict:
    """FFmpeg mavjudligi va qo'llab-quvvatlanadigan imkoniyatlar (haqiqiy tekshiruv)."""
    caps = {"available": False, "version": None, "encoders": {}, "filters": {}, "error": None}
    try:
        v = subprocess.run([ffmpeg(), "-hide_banner", "-version"], capture_output=True, text=True, timeout=15)
        if v.returncode != 0:
            raise FFmpegError("ffmpeg ishga tushmadi")
        caps["version"] = v.stdout.splitlines()[0] if v.stdout else None
        enc = subprocess.run([ffmpeg(), "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=15).stdout
        flt = subprocess.run([ffmpeg(), "-hide_banner", "-filters"], capture_output=True, text=True, timeout=15).stdout
        for name in ("libx264", "libx265", "aac"):
            caps["encoders"][name] = any(f" {name} " in line for line in enc.splitlines())
        for name in ("ass", "subtitles", "drawtext", "silencedetect", "blackdetect", "scdet", "amix", "xfade"):
            caps["filters"][name] = any(f" {name} " in line for line in flt.splitlines())
        p = subprocess.run([ffprobe_bin(), "-version"], capture_output=True, text=True, timeout=15)
        caps["ffprobe"] = p.returncode == 0
        caps["available"] = bool(caps["encoders"].get("libx264") and caps["encoders"].get("aac") and caps["ffprobe"])
        if not caps["available"]:
            caps["error"] = "FFmpeg da libx264/aac kodeklari yoki ffprobe topilmadi."
    except (FileNotFoundError, subprocess.SubprocessError, FFmpegError) as exc:
        caps["error"] = f"FFmpeg topilmadi yoki ishlamayapti: {exc}"
    return caps


def reset_capabilities_cache() -> None:
    capabilities.cache_clear()


def probe(path: Path, timeout: int = 60) -> dict:
    try:
        r = subprocess.run(
            [ffprobe_bin(), "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise FFmpegError("ffprobe vaqti tugadi") from exc
    except FileNotFoundError as exc:
        raise FFmpegError("ffprobe topilmadi. FFmpeg o'rnatilganini tekshiring.") from exc
    if r.returncode != 0:
        raise FFmpegError("Fayl o'qilmadi (buzilgan yoki qo'llab-quvvatlanmaydigan format).", r.stderr)
    try:
        return json.loads(r.stdout or "{}")
    except ValueError as exc:
        raise FFmpegError("ffprobe javobi noto'g'ri", r.stdout) from exc


def run(
    args: list[str],
    *,
    total_duration: float | None = None,
    on_progress: Callable[[float], None] | None = None,
    cancel: Callable[[], bool] | None = None,
    timeout: float | None = None,
    pre_args: list[str] | None = None,
) -> RunResult:
    """ffmpeg ni ishga tushiradi. Progress `-progress pipe:1` orqali olinadi. Bekor qilish — jarayonni o'ldirish."""
    cmd = [ffmpeg(), "-hide_banner", "-nostdin", "-y", "-loglevel", "info", "-progress", "pipe:1", "-nostats"]
    cmd += (pre_args or []) + args
    settings().tmp_dir.mkdir(parents=True, exist_ok=True)
    errfile = tempfile.NamedTemporaryFile(prefix="ff-", suffix=".log", dir=settings().tmp_dir, delete=False)
    proc: subprocess.Popen | None = None
    canceled = threading.Event()
    timed_out = threading.Event()
    stop = threading.Event()
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errfile, stdin=subprocess.DEVNULL, text=True, bufsize=1)
        start = time.monotonic()

        def watcher() -> None:
            while not stop.wait(0.4):
                if cancel is not None and cancel():
                    canceled.set()
                    _kill(proc)
                    return
                if timeout is not None and time.monotonic() - start > timeout:
                    timed_out.set()
                    _kill(proc)
                    return

        t = threading.Thread(target=watcher, daemon=True)
        t.start()
        assert proc.stdout is not None
        for line in proc.stdout:
            if on_progress is not None and total_duration and total_duration > 0:
                if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                    try:
                        val = int(line.split("=", 1)[1].strip())
                        on_progress(max(0.0, min(1.0, (val / 1_000_000.0) / total_duration)))
                    except ValueError:
                        pass
        proc.wait()
        stop.set()
        errfile.close()
        stderr = Path(errfile.name).read_text(encoding="utf-8", errors="replace")
        if canceled.is_set():
            raise Canceled()
        if timed_out.is_set():
            raise FFmpegError("FFmpeg vaqt chegarasidan oshdi", stderr[-3000:])
        return RunResult(proc.returncode, stderr)
    finally:
        stop.set()
        if proc is not None and proc.poll() is None:
            _kill(proc)
        try:
            errfile.close()
        except Exception:
            pass
        try:
            Path(errfile.name).unlink(missing_ok=True)
        except OSError:
            pass


def run_checked(args: list[str], **kw) -> RunResult:
    res = run(args, **kw)
    if res.returncode != 0:
        raise FFmpegError("FFmpeg xatolik bilan tugadi", res.stderr[-3000:])
    return res


def _kill(proc: subprocess.Popen) -> None:
    try:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
    except Exception:
        pass


def tail(text: str, n: int = 1800) -> str:
    return text[-n:] if text else ""
