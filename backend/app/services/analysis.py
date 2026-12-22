"""Video / audio tahlil algoritmlari.

DIQQAT (halollik): bu modul SUN'IY INTELLEKT EMAS. U FFmpeg filtrlari va numpy hisob-kitoblariga
asoslangan klassik algoritmlardan foydalanadi (scene detection, silencedetect, blackdetect,
kadr o'tkirligi/harakati/yorug'ligi, audio energiya va beat grid). Natijalar `engine` maydonida
"ffmpeg" / "numpy" deb belgilanadi. AI modellar (Whisper, LLM) alohida modullarda (ai_models.py).
"""
from __future__ import annotations

import math
import re
import subprocess
from pathlib import Path
from typing import Any, Callable

import numpy as np

from . import ff

CHUNK_SECONDS = 600.0
Progress = Callable[[float], None]
Cancel = Callable[[], bool]


def _noop(_: float) -> None:
    return None


# ---------------------------------------------------------------- scene detection (ffmpeg)

_PTS_RE = re.compile(r"pts_time:([0-9]+\.?[0-9]*)")


def detect_cuts_chunk(path: Path, start: float, length: float, threshold: float, cancel: Cancel | None) -> list[float]:
    args = ["-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", str(path), "-an", "-sn",
            "-vf", f"scale=320:-2:flags=fast_bilinear,select='gt(scene,{threshold})',showinfo", "-f", "null", "-"]
    res = ff.run(args, cancel=cancel)
    if res.returncode != 0:
        raise ff.FFmpegError("Sahna aniqlash muvaffaqiyatsiz", ff.tail(res.stderr))
    cuts = []
    for line in res.stderr.splitlines():
        if "Parsed_showinfo" in line and " n:" in line:
            m = _PTS_RE.search(line)
            if m:
                cuts.append(start + float(m.group(1)))
    return cuts


def detect_scenes(path: Path, duration: float, threshold: float = 0.30, min_len: float = 0.5,
                  checkpoint_dir: Path | None = None, progress: Progress = _noop,
                  cancel: Cancel | None = None) -> dict[str, Any]:
    """Video bo'laklarga bo'lib tahlil qilinadi; har bir bo'lak natijasi diskka saqlanadi (uzilsa davom ettiriladi)."""
    import json

    n_chunks = max(1, math.ceil(duration / CHUNK_SECONDS))
    all_cuts: list[float] = []
    resumed = 0
    for i in range(n_chunks):
        start = i * CHUNK_SECONDS
        length = min(CHUNK_SECONDS, duration - start)
        cp = checkpoint_dir / f"scenes_{int(threshold * 100)}_{i:04d}.json" if checkpoint_dir else None
        if cp is not None and cp.is_file():
            try:
                all_cuts.extend(json.loads(cp.read_text())["cuts"])
                resumed += 1
                progress((i + 1) / n_chunks)
                continue
            except (ValueError, KeyError):
                pass
        cuts = detect_cuts_chunk(path, start, length, threshold, cancel)
        if cp is not None:
            cp.parent.mkdir(parents=True, exist_ok=True)
            cp.write_text(json.dumps({"cuts": cuts}))
        all_cuts.extend(cuts)
        progress((i + 1) / n_chunks)
    cuts = sorted(c for c in all_cuts if 0 < c < duration)
    bounds = [0.0]
    for c in cuts:
        if c - bounds[-1] >= min_len:
            bounds.append(c)
    if duration - bounds[-1] < min_len and len(bounds) > 1:
        bounds.pop()
    bounds.append(duration)
    scenes = [{"start": round(a, 3), "end": round(b, 3)} for a, b in zip(bounds[:-1], bounds[1:]) if b - a > 0.05]
    return {"threshold": threshold, "scenes": scenes, "chunks": n_chunks, "resumed_chunks": resumed}


# ---------------------------------------------------------------- silence / black (ffmpeg)

_SIL_START = re.compile(r"silence_start:\s*(-?[0-9.]+)")
_SIL_END = re.compile(r"silence_end:\s*(-?[0-9.]+)")
_BLK = re.compile(r"black_start:([0-9.]+)\s+black_end:([0-9.]+)")


def detect_silence(path: Path, duration: float, noise_db: float = -35.0, min_dur: float = 0.5,
                   progress: Progress = _noop, cancel: Cancel | None = None) -> dict[str, Any]:
    args = ["-i", str(path), "-vn", "-af", f"silencedetect=noise={noise_db}dB:d={min_dur}", "-f", "null", "-"]
    res = ff.run(args, total_duration=duration, on_progress=progress, cancel=cancel)
    if res.returncode != 0:
        raise ff.FFmpegError("Sukunat aniqlash muvaffaqiyatsiz", ff.tail(res.stderr))
    segs: list[dict[str, float]] = []
    cur: float | None = None
    for line in res.stderr.splitlines():
        if "silencedetect" not in line:
            continue
        ms = _SIL_START.search(line)
        if ms:
            cur = max(0.0, float(ms.group(1)))
            continue
        me = _SIL_END.search(line)
        if me and cur is not None:
            segs.append({"start": round(cur, 3), "end": round(min(float(me.group(1)), duration), 3)})
            cur = None
    if cur is not None:
        segs.append({"start": round(cur, 3), "end": round(duration, 3)})
    return {"noise_db": noise_db, "min_duration": min_dur, "segments": segs}


def detect_black(path: Path, duration: float, progress: Progress = _noop, cancel: Cancel | None = None) -> dict[str, Any]:
    args = ["-i", str(path), "-an", "-sn", "-vf", "scale=160:-2:flags=fast_bilinear,blackdetect=d=0.3:pix_th=0.10",
            "-f", "null", "-"]
    res = ff.run(args, total_duration=duration, on_progress=progress, cancel=cancel)
    if res.returncode != 0:
        raise ff.FFmpegError("Qora kadr aniqlash muvaffaqiyatsiz", ff.tail(res.stderr))
    segs = [{"start": round(float(a), 3), "end": round(float(b), 3)} for a, b in _BLK.findall(res.stderr)]
    return {"segments": segs}


# ---------------------------------------------------------------- kadr metrikalari (numpy)

FW, FH = 160, 90


def frame_metrics(path: Path, duration: float, sample_fps: float = 2.0, progress: Progress = _noop,
                  cancel: Cancel | None = None) -> dict[str, Any]:
    """Videoni kichik kulrang kadrlar oqimi sifatida o'qiydi (xotirada faqat bitta kadr), har bir kadr uchun:
    yorug'lik, kontrast, o'tkirlik (Laplas dispersiyasi), oldingi kadrga nisbatan harakat va 64-bitli perceptual hash."""
    cmd = [ff.ffmpeg(), "-hide_banner", "-nostdin", "-v", "error", "-i", str(path), "-an", "-sn",
           "-vf", f"fps={sample_fps},scale={FW}:{FH}:flags=area,format=gray", "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    size = FW * FH
    t: list[float] = []
    bright: list[float] = []
    contrast: list[float] = []
    sharp: list[float] = []
    motion: list[float] = []
    hashes: list[int] = []
    prev: np.ndarray | None = None
    idx = 0
    assert proc.stdout is not None
    try:
        while True:
            buf = proc.stdout.read(size)
            if len(buf) < size:
                break
            f = np.frombuffer(buf, dtype=np.uint8).reshape(FH, FW).astype(np.float32)
            t.append(idx / sample_fps)
            bright.append(float(f.mean()))
            contrast.append(float(f.std()))
            lap = 4 * f[1:-1, 1:-1] - f[:-2, 1:-1] - f[2:, 1:-1] - f[1:-1, :-2] - f[1:-1, 2:]
            sharp.append(float(lap.var()))
            motion.append(0.0 if prev is None else float(np.abs(f - prev).mean()))
            blocks = f[:88, :160].reshape(8, 11, 8, 20).mean(axis=(1, 3))
            bits = (blocks > blocks.mean()).flatten()
            hashes.append(int("".join("1" if b else "0" for b in bits), 2))
            prev = f
            idx += 1
            if idx % 50 == 0:
                progress(min(0.99, (idx / sample_fps) / max(duration, 0.1)))
                if cancel is not None and cancel():
                    raise ff.Canceled()
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
    return {"fps": sample_fps, "t": t, "bright": bright, "contrast": contrast, "sharp": sharp, "motion": motion,
            "hash": hashes}


def _hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def _rank_norm(values: list[float]) -> list[float]:
    if not values:
        return []
    arr = np.asarray(values, dtype=np.float64)
    if len(arr) == 1:
        return [0.5]
    order = arr.argsort().argsort()
    return [float(v) / (len(arr) - 1) for v in order]


def score_scenes(scenes: list[dict], metrics: dict[str, Any], silence: list[dict] | None,
                 black: list[dict] | None) -> list[dict]:
    """Har bir sahnaga o'tkirlik, harakat, ekspozitsiya, qora/sukunat ulushi va umumiy `quality` (0..1) beradi.
    Dublikat sahnalar (perceptual hash) belgilanadi."""
    t = np.asarray(metrics["t"], dtype=np.float64)
    out: list[dict] = []
    for i, sc in enumerate(scenes):
        a, b = sc["start"], sc["end"]
        m = (t >= a) & (t < b)
        if not m.any() and len(t):
            nearest = int(np.abs(t - (a + b) / 2).argmin())
            m = np.zeros(len(t), dtype=bool)
            m[nearest] = True
        if len(t) == 0:
            sharp = motion = bright = contrast = 0.0
            best_t = (a + b) / 2
            hsh = 0
        else:
            sharp_arr = np.asarray(metrics["sharp"])[m]
            sharp = float(np.log1p(sharp_arr.mean()))
            motion = float(np.asarray(metrics["motion"])[m].mean())
            bright = float(np.asarray(metrics["bright"])[m].mean())
            contrast = float(np.asarray(metrics["contrast"])[m].mean())
            idxs = np.nonzero(m)[0]
            best_t = float(t[idxs[int(np.asarray(metrics["sharp"])[idxs].argmax())]])
            mid_i = idxs[len(idxs) // 2]
            hsh = int(metrics["hash"][mid_i])
        blk = _overlap_ratio(a, b, black)
        sil = _overlap_ratio(a, b, silence)
        exposure = max(0.0, 1.0 - abs(bright - 118.0) / 118.0)
        out.append({"index": i, "start": a, "end": b, "duration": round(b - a, 3), "sharpness": round(sharp, 3),
                    "motion": round(motion, 3), "brightness": round(bright, 1), "contrast": round(contrast, 1),
                    "exposure": round(exposure, 3), "black_ratio": round(blk, 3), "silence_ratio": round(sil, 3),
                    "best_t": round(best_t, 3), "hash": hsh})
    sharp_n = _rank_norm([s["sharpness"] for s in out])
    motion_n = _rank_norm([s["motion"] for s in out])
    contrast_n = _rank_norm([s["contrast"] for s in out])
    for s, sn, mn, cn in zip(out, sharp_n, motion_n, contrast_n):
        s["motion_rank"] = round(mn, 3)
        s["sharp_rank"] = round(sn, 3)
        s["quality"] = round(max(0.0, 0.45 * sn + 0.30 * s["exposure"] + 0.25 * cn - 0.8 * s["black_ratio"]), 3)
    # dublikatlar
    for i, s in enumerate(out):
        s["dup_of"] = None
        for j in range(i):
            if out[j]["dup_of"] is None and _hamming(s["hash"], out[j]["hash"]) <= 4 and abs(i - j) > 1:
                s["dup_of"] = j
                break
    for s in out:
        s["hash"] = f"{s['hash']:016x}"
    return out


def _overlap_ratio(a: float, b: float, segs: list[dict] | None) -> float:
    if not segs or b <= a:
        return 0.0
    tot = 0.0
    for s in segs:
        tot += max(0.0, min(b, s["end"]) - max(a, s["start"]))
    return min(1.0, tot / (b - a))


# ---------------------------------------------------------------- audio energiya, beat grid (numpy)

SR = 11025
HOP = 256


def audio_energy(path: Path, duration: float, progress: Progress = _noop, cancel: Cancel | None = None) -> dict[str, Any]:
    cmd = [ff.ffmpeg(), "-hide_banner", "-nostdin", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(SR),
           "-f", "s16le", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    env: list[float] = []
    carry = np.zeros(0, dtype=np.float32)
    done = 0
    assert proc.stdout is not None
    try:
        while True:
            chunk = proc.stdout.read(HOP * 2 * 4000)
            if not chunk:
                break
            if len(chunk) % 2:
                chunk = chunk[:-1]
            arr = np.concatenate([carry, np.frombuffer(chunk, dtype=np.int16).astype(np.float32) / 32768.0])
            n = (len(arr) // HOP) * HOP
            if n:
                blocks = arr[:n].reshape(-1, HOP)
                env.extend(np.sqrt((blocks ** 2).mean(axis=1)).tolist())
            carry = arr[n:]
            done += len(chunk) // 2
            progress(min(0.99, done / SR / max(duration, 0.1)))
            if cancel is not None and cancel():
                raise ff.Canceled()
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
    e = np.asarray(env, dtype=np.float64)
    hop_s = HOP / SR
    result: dict[str, Any] = {"hop_seconds": hop_s, "bpm": None, "beats": [], "beat_confidence": 0.0, "peaks": []}
    if len(e) < 20:
        return result
    # Eng baland lahzalar (zarba/ovoz cho'qqilari)
    smooth = np.convolve(e, np.ones(5) / 5, mode="same")
    thr = float(np.percentile(smooth, 95))
    peaks: list[dict[str, float]] = []
    last_t = -10.0
    for i in np.argsort(-smooth)[:400]:
        ti = float(i) * hop_s
        if smooth[i] < thr:
            break
        if all(abs(ti - p["t"]) > 1.0 for p in peaks):
            peaks.append({"t": round(ti, 3), "level": round(float(smooth[i]), 4)})
        if len(peaks) >= 60:
            break
    result["peaks"] = sorted(peaks, key=lambda p: p["t"])
    # Beat grid
    onset = np.maximum(0.0, np.diff(np.log1p(60.0 * e)))
    onset = np.convolve(onset, np.ones(3) / 3, mode="same")
    if onset.std() < 1e-6:
        return result
    onset = (onset - onset.mean()) / (onset.std() + 1e-9)
    lag_min = int(60.0 / 180.0 / hop_s)
    lag_max = int(60.0 / 60.0 / hop_s)
    if len(onset) <= lag_max + 2:
        return result
    # avtokorrelyatsiya (FFT bilan) — uzun fayllar uchun ham tez
    nfft = 1 << (len(onset) * 2 - 1).bit_length()
    spec = np.fft.rfft(onset, nfft)
    ac = np.fft.irfft(spec * np.conj(spec), nfft)[: lag_max + 1]
    ac = ac / (ac[0] + 1e-9)
    lags = np.arange(lag_min, lag_max + 1)
    bpms = 60.0 / (lags * hop_s)
    prior = np.exp(-0.5 * (np.log2(bpms / 120.0) / 0.9) ** 2)  # 120 BPM atrofida ustunlik (ikki barobar xatolarini kamaytiradi)
    weighted = ac[lag_min: lag_max + 1] * prior
    best = int(weighted.argmax())
    lag = float(lags[best])
    # parabolik aniqlashtirish
    if 0 < best < len(lags) - 1:
        y0, y1, y2 = weighted[best - 1], weighted[best], weighted[best + 1]
        den = (y0 - 2 * y1 + y2)
        if abs(den) > 1e-9:
            lag += 0.5 * (y0 - y2) / den
    period = lag * hop_s
    bpm = 60.0 / period
    # fazani tanlash
    nlag = int(round(lag))
    phase_scores = [float(onset[p::nlag].sum()) for p in range(nlag)]
    phase = int(np.argmax(phase_scores))
    beats = []
    k = 0
    while True:
        pos = (phase + k * lag) * hop_s
        if pos > duration:
            break
        # eng yaqin onset cho'qqisiga (±40 ms) tortish
        c = int(round(pos / hop_s))
        w = int(0.04 / hop_s)
        lo, hi = max(0, c - w), min(len(onset), c + w + 1)
        if hi > lo:
            c = lo + int(onset[lo:hi].argmax())
        beats.append(round(c * hop_s, 3))
        k += 1
    conf = float(max(0.0, min(1.0, ac[int(round(lag))] if int(round(lag)) < len(ac) else 0.0)))
    result.update(bpm=round(bpm, 1), beats=beats, beat_confidence=round(conf, 3))
    return result


# ---------------------------------------------------------------- A/V sinxronlik (metadata asosida)

def check_sync(meta: dict[str, Any], has_audio: bool) -> dict[str, Any]:
    if not has_audio:
        return {"checked": False, "reason": "Audio oqimi yo'q"}
    vs, as_ = meta.get("video_start"), meta.get("audio_start")
    vd, ad = meta.get("video_duration"), meta.get("audio_duration")
    offset = (as_ - vs) if (vs is not None and as_ is not None) else None
    dur_diff = abs(vd - ad) if (vd is not None and ad is not None) else None
    warnings = []
    if offset is not None and abs(offset) > 0.1:
        warnings.append(f"Audio va video boshlanish vaqti {offset:+.2f} s farq qiladi")
    if dur_diff is not None and dur_diff > 0.5:
        warnings.append(f"Audio va video davomiyligi {dur_diff:.2f} s farq qiladi")
    return {"checked": True, "method": "metadata (oqim start_time va davomiylik)", "offset_seconds": offset,
            "duration_diff_seconds": dur_diff, "warnings": warnings, "ok": not warnings}
