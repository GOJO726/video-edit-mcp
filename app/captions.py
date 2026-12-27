"""Subtitle handling: SRT/plain lines in, styled ASS out (burned by libass)."""
from __future__ import annotations

import re
from dataclasses import dataclass

from . import config, media


@dataclass
class Cue:
    start: float
    end: float
    text: str


def _parse_timestamp(text: str) -> float:
    text = text.strip().replace(",", ".")
    parts = text.split(":")
    if len(parts) == 3:
        h, m, s = parts
        return int(h) * 3600 + int(m) * 60 + float(s)
    if len(parts) == 2:
        m, s = parts
        return int(m) * 60 + float(s)
    return float(text)


def parse_srt(raw: str) -> list[Cue]:
    """Accepts SRT, WebVTT or bare 'mm:ss --> mm:ss' blocks."""
    text = (raw or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []
    text = re.sub(r"^WEBVTT.*?\n\n", "", text, flags=re.S)
    cues: list[Cue] = []
    blocks = re.split(r"\n\s*\n", text)
    for block in blocks:
        rows = [r for r in block.split("\n") if r.strip() != ""]
        if not rows:
            continue
        time_row = next((r for r in rows if "-->" in r), None)
        if not time_row:
            continue
        left, _, right = time_row.partition("-->")
        right = right.strip().split(" ")[0]
        try:
            start, end = _parse_timestamp(left), _parse_timestamp(right)
        except ValueError:
            continue
        body_rows = rows[rows.index(time_row) + 1:]
        body = "\n".join(body_rows).strip()
        body = re.sub(r"<[^>]+>", "", body)  # strip <i>, <font> tags
        if body:
            cues.append(Cue(start=start, end=max(end, start + 0.2), text=body))
    return cues


def parse_lines(lines: list[dict]) -> list[Cue]:
    cues = []
    for row in lines or []:
        text = str(row.get("text", "")).strip()
        if not text:
            continue
        start = media.parse_timecode(row.get("start"), 0.0)
        end = media.parse_timecode(row.get("end"), start + 2.5)
        cues.append(Cue(start=start, end=max(end, start + 0.2), text=text))
    return cues


def cues_from(srt: str | None, lines: list[dict] | None) -> list[Cue]:
    cues = parse_srt(srt or "") if srt else []
    if not cues and lines:
        cues = parse_lines(lines)
    if not cues:
        raise media.ToolError("no captions found: send `srt` text or a `lines` list of {start,end,text}")
    cues.sort(key=lambda c: c.start)
    return cues


# ------------------------------------------------------------------- ASS ---

def _ass_colour(value: str | None, default: str = "&H00FFFFFF") -> str:
    """Accept '#RRGGBB', 'white', or an &HAABBGGRR literal. ASS is BGR + alpha."""
    if not value:
        return default
    text = str(value).strip()
    named = {
        "white": "&H00FFFFFF", "black": "&H00000000", "yellow": "&H0000FFFF",
        "red": "&H000000FF", "green": "&H0000FF00", "blue": "&H00FF0000",
        "orange": "&H000080FF", "cyan": "&H00FFFF00", "magenta": "&H00FF00FF",
        "grey": "&H00808080", "gray": "&H00808080",
    }
    if text.lower() in named:
        return named[text.lower()]
    if text.startswith("&H") or text.startswith("&h"):
        return "&H" + text[2:].upper().rjust(8, "0")
    if text.startswith("#"):
        hexv = text[1:]
        if len(hexv) == 3:
            hexv = "".join(c * 2 for c in hexv)
        if len(hexv) == 6:
            r, g, b = hexv[0:2], hexv[2:4], hexv[4:6]
            return f"&H00{b}{g}{r}".upper()
    return default


def _ass_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _ass_text(text: str) -> str:
    """Escape for ASS: braces start override blocks, backslashes start tags."""
    out = text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")
    return out.replace("\n", "\\N")


ALIGN = {"bottom": 2, "middle": 5, "center": 5, "top": 8,
         "bottom-left": 1, "bottom-right": 3, "top-left": 7, "top-right": 9}


def build_ass(cues: list[Cue], width: int, height: int, style: dict) -> str:
    size = int(style.get("size") or max(18, round(height * 0.052)))
    colour = _ass_colour(style.get("color") or style.get("colour"), "&H00FFFFFF")
    outline_colour = _ass_colour(style.get("outline_color"), "&H00000000")
    outline = float(style.get("outline", 2.4))
    shadow = float(style.get("shadow", 0.6))
    bold = -1 if style.get("bold", True) else 0
    align_key = str(style.get("position") or "bottom").lower().replace("_", "-")
    align = ALIGN.get(align_key, 2)
    margin_v = int(style.get("margin_v") or max(24, round(height * 0.06)))
    margin_h = int(style.get("margin_h") or max(24, round(width * 0.06)))
    font = style.get("font") or config.FONT_NAME
    back = _ass_colour(style.get("back_color"), "&H80000000") if style.get("box") else "&H00000000"
    border_style = 3 if style.get("box") else 1

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font},{size},{colour},&H000000FF,{outline_colour},{back},{bold},0,0,0,100,100,0,0,{border_style},{outline},{shadow},{align},{margin_h},{margin_h},{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    rows = [header]
    for cue in cues:
        rows.append(
            f"Dialogue: 0,{_ass_time(cue.start)},{_ass_time(cue.end)},Default,,0,0,0,,{_ass_text(cue.text)}"
        )
    return "\n".join(rows) + "\n"


def write_ass(cues: list[Cue], width: int, height: int, style: dict, path) -> str:
    path.write_text(build_ass(cues, width, height, style), encoding="utf-8")
    return str(path)
