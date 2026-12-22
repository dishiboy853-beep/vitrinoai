"""Subtitr: SRT / VTT eksport va ASS (burn-in uchun) generatsiya."""
from __future__ import annotations

from typing import Any

from ..timeline import DEFAULT_SUB_STYLE


def cues_from_clips(clips: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for c in clips:
        if c["kind"] == "subtitle":
            out.append({"id": c["id"], "start": c["tl_start"], "end": c["tl_start"] + c["tl_duration"],
                        "text": c["content"].get("text", ""), "style": c["content"].get("style") or {}})
    out.sort(key=lambda z: z["start"])
    return out


def _ts(sec: float, sep: str) -> str:
    sec = max(0.0, sec)
    ms = int(round(sec * 1000))
    h, ms = divmod(ms, 3600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def to_srt(cues: list[dict[str, Any]]) -> str:
    lines = []
    for i, c in enumerate(cues, 1):
        lines += [str(i), f"{_ts(c['start'], ',')} --> {_ts(c['end'], ',')}", c["text"], ""]
    return "\n".join(lines)


def to_vtt(cues: list[dict[str, Any]]) -> str:
    lines = ["WEBVTT", ""]
    for c in cues:
        lines += [f"{_ts(c['start'], '.')} --> {_ts(c['end'], '.')}", c["text"], ""]
    return "\n".join(lines)


def _ass_time(sec: float) -> str:
    cs = int(round(max(0.0, sec) * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _ass_color(hex_color: str, alpha: int = 0) -> str:
    r, g, b = hex_color[1:3], hex_color[3:5], hex_color[5:7]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def _esc(text: str) -> str:
    return text.replace("\\", "/").replace("{", "(").replace("}", ")").replace("\r", "").replace("\n", "\\N")


def build_ass(items: list[dict[str, Any]], width: int, height: int, window: tuple[float, float] | None = None) -> str | None:
    """items: matn/subtitr clip'lari. window=(a,b): faqat shu oraliq, vaqt a ga nisbatan siljitiladi. Bo'sh bo'lsa None."""
    a, b = window if window else (0.0, 1e12)
    scale = height / 1080.0
    styles: dict[tuple, str] = {}
    style_lines: list[str] = []
    events: list[str] = []
    align = {"bottom": 2, "middle": 5, "top": 8}
    for c in sorted(items, key=lambda z: z["tl_start"]):
        s0, e0 = c["tl_start"], c["tl_start"] + c["tl_duration"]
        if e0 <= a or s0 >= b:
            continue
        s, e = max(s0, a) - a, min(e0, b) - a
        st = {**DEFAULT_SUB_STYLE, **(c["content"].get("style") or {})}
        key = (st["font"], st["size"], st["color"], st["bg"], st["bg_opacity"], st["position"], st["bold"], st["outline"],
               c["kind"])
        if key not in styles:
            name = f"S{len(styles)}"
            styles[key] = name
            boxed = st["bg_opacity"] > 0.01
            alpha = int(round((1 - st["bg_opacity"]) * 255))
            size = max(8, int(round(st["size"] * scale)))
            margin_v = int(round((60 if c["kind"] == "subtitle" else 80) * scale))
            if boxed:
                border_style, outline, outline_col = 3, max(1, int(round(8 * scale))), _ass_color(st["bg"], alpha)
            else:
                border_style, outline, outline_col = 1, int(round(st["outline"] * scale)), _ass_color("#000000", 0)
            style_lines.append(
                f"Style: {name},{st['font']},{size},{_ass_color(st['color'])},&H000000FF,{outline_col},&H00000000,"
                f"{-1 if st['bold'] else 0},0,0,0,100,100,0,0,{border_style},{outline},0,{align[st['position']]},"
                f"{int(60 * scale)},{int(60 * scale)},{margin_v},1")
        anim = st.get("animation", "none")
        prefix = ""
        if anim == "fade":
            prefix = "{\\fad(150,150)}"
        elif anim == "pop":
            prefix = "{\\fscx85\\fscy85\\t(0,160,\\fscx100\\fscy100)\\fad(80,80)}"
        events.append(f"Dialogue: 0,{_ass_time(s)},{_ass_time(e)},{styles[key]},,0,0,0,,{prefix}{_esc(c['content'].get('text', ''))}")
    if not events:
        return None
    header = (
        "[Script Info]\nScriptType: v4.00+\nWrapStyle: 0\nScaledBorderAndShadow: yes\n"
        f"PlayResX: {width}\nPlayResY: {height}\n\n"
        "[V4+ Styles]\nFormat: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,"
        "Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding\n"
        + "\n".join(style_lines) + "\n\n[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n"
    )
    return header + "\n".join(events) + "\n"
