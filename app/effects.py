"""Look-and-feel edits: text overlays, Ken Burns, audio, speed, colour, export."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from . import config, media
from .media import ToolError, even, parse_timecode, video_encode_args, audio_encode_args
from .ops import _finish
from .store import AssetStore

POSITIONS = ("top", "center", "bottom", "top-left", "top-right",
             "bottom-left", "bottom-right", "left", "right")


# ------------------------------------------------------------------- text ---

def _wrap(draw, text: str, font, max_width: int) -> list[str]:
    lines: list[str] = []
    for paragraph in text.split("\n"):
        words = paragraph.split()
        if not words:
            lines.append("")
            continue
        line = words[0]
        for word in words[1:]:
            candidate = f"{line} {word}"
            if draw.textlength(candidate, font=font) <= max_width:
                line = candidate
            else:
                lines.append(line)
                line = word
        lines.append(line)
    return lines or [""]


def _hex(value: str | None, default=(255, 255, 255, 255)) -> tuple[int, int, int, int]:
    if not value:
        return default
    text = str(value).strip()
    named = {
        "white": (255, 255, 255, 255), "black": (0, 0, 0, 255), "yellow": (255, 224, 0, 255),
        "red": (255, 60, 60, 255), "green": (80, 220, 120, 255), "blue": (90, 150, 255, 255),
        "orange": (255, 150, 40, 255), "cyan": (90, 230, 230, 255), "magenta": (240, 90, 200, 255),
    }
    if text.lower() in named:
        return named[text.lower()]
    if text.startswith("#"):
        h = text[1:]
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        if len(h) == 6:
            return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 255)
    return default


def _text_png(text: str, width: int, height: int, style: dict, path: Path) -> tuple[Path, int, int]:
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:  # pragma: no cover
        raise ToolError("text overlays need Pillow on the server; install it with `pip install pillow`") from exc
    if not config.FONT_FILE:
        raise ToolError(
            f"cannot render text {text[:60]!r}: no usable font file on the server (set FONT_FILE)",
            {"reason": "the container has no font installed",
             "text_input": {"text": text[:120], "frame": f"{width}x{height}",
                            "size": style.get("size"), "position": style.get("position")}},
        )
    size = int(style.get("size") or max(20, round(height * 0.058)))
    font = ImageFont.truetype(config.FONT_FILE, size)
    probe_img = Image.new("RGBA", (10, 10))
    probe_draw = ImageDraw.Draw(probe_img)
    max_text_width = int(width * float(style.get("max_width", 0.86)))
    lines = _wrap(probe_draw, text, font, max_text_width)
    stroke = int(style.get("outline", max(2, round(size * 0.09))))
    line_height = int(size * 1.22)
    text_w = max(int(probe_draw.textlength(line, font=font)) for line in lines)
    text_h = line_height * len(lines)
    pad = stroke + int(size * 0.28)
    box_w, box_h = text_w + pad * 2, text_h + pad * 2
    img = Image.new("RGBA", (box_w, box_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    if style.get("box"):
        draw.rounded_rectangle(
            [(0, 0), (box_w - 1, box_h - 1)], radius=int(size * 0.22),
            fill=_hex(style.get("box_color"), (0, 0, 0, 170)),
        )
    colour = _hex(style.get("color"), (255, 255, 255, 255))
    outline_colour = _hex(style.get("outline_color"), (0, 0, 0, 255))
    for index, line in enumerate(lines):
        line_w = probe_draw.textlength(line, font=font)
        draw.text(
            ((box_w - line_w) / 2, pad + index * line_height), line, font=font, fill=colour,
            stroke_width=stroke, stroke_fill=outline_colour,
        )
    img.save(path)
    return path, box_w, box_h


def _anchor(position: str, width: int, height: int, style: dict) -> tuple[int, int]:
    margin = int(style.get("margin") or round(height * 0.09))
    x_in = style.get("x")
    y_in = style.get("y")
    cx = width // 2
    cy = height // 2
    key = (position or "bottom").lower().replace("_", "-")
    if x_in is not None:
        cx = int(float(x_in) * width) if float(x_in) <= 1 else int(float(x_in))
    elif key.endswith("left"):
        cx = margin
    elif key.endswith("right"):
        cx = width - margin
    if y_in is not None:
        cy = int(float(y_in) * height) if float(y_in) <= 1 else int(float(y_in))
    elif key.startswith("top"):
        cy = margin
    elif key.startswith("bottom"):
        cy = height - margin
    return cx, cy


def op_text(store: AssetStore, progress: Callable[[float], None], src_id: str, text: str,
            start=0.0, end=None, position: str = "bottom", style: dict | None = None,
            animation: str = "fade", note: str = "text") -> dict:
    src = store.get(src_id)
    style = style or {}
    if not (text or "").strip():
        raise ToolError("give the text to draw")
    width, height = int(src.info["width"]), int(src.info["height"])
    duration = float(src.info.get("duration") or 0)
    s = max(0.0, parse_timecode(start, 0.0))
    e = min(duration, parse_timecode(end, min(duration, s + 3.0)))
    if e - s < 0.2:
        raise ToolError(f"text window {s:.2f}s to {e:.2f}s is too short or outside the clip")
    animation = (animation or "fade").lower()
    if animation not in ("none", "fade", "slide", "pop"):
        raise ToolError("animation must be none, fade, slide or pop")
    work = media.workdir()
    png, png_w, png_h = _text_png(text, width, height, style, work / "text.png")
    cx, cy = _anchor(position, width, height, style)
    fade = min(0.35, max(0.08, (e - s) / 3))
    fps = int(src.info.get("fps") or config.DEFAULT_FPS)

    inputs = ["-i", src.path]
    chains: list[str] = []
    current = "0:v"

    def add_overlay(index: int, img_w: int, img_h: int, window: tuple[float, float],
                    pre: str = "", label: str | None = None) -> str:
        """Overlay one still for a time window; returns the new output label."""
        out_label = label or f"v{index}"
        src_label = f"ov{index}"
        chain = f"[{index}:v]format=rgba"
        if pre:
            chain += "," + pre
        chain += f"[{src_label}]"
        chains.append(chain)
        x = cx - img_w // 2
        y = cy - img_h // 2
        if animation == "slide":
            y_expr = f"{y} + (1-min(max((t-{window[0]:.3f})/0.35,0),1))*{int(height * 0.06)}"
        elif animation == "pop":
            y_expr = f"{y} + (1-min(max((t-{window[0]:.3f})/0.18,0),1))*{int(height * 0.02)}"
        else:
            y_expr = str(y)
        chains.append(
            f"[{current}][{src_label}]overlay=x={x}:y='{y_expr}':eval=frame:"
            f"enable='between(t,{window[0]:.3f},{window[1]:.3f})':format=yuv420[{out_label}]"
        )
        return out_label

    if True:
        inputs += ["-loop", "1", "-framerate", str(fps), "-t", f"{duration + 1:.3f}", "-i", str(png)]
        if animation == "fade":
            pre = f"fade=t=in:st={s:.3f}:d={fade:.3f}:alpha=1,fade=t=out:st={e - fade:.3f}:d={fade:.3f}:alpha=1"
        elif animation in ("slide", "pop"):
            pre = f"fade=t=in:st={s:.3f}:d={fade / 2:.3f}:alpha=1"
        else:
            pre = ""
        current = add_overlay(1, png_w, png_h, (s, e), pre=pre, label="vout")

    filter_complex = ";".join(chains)
    out = work / "out.mp4"
    cmd = [config.FFMPEG, "-y", *inputs,
           "-filter_complex", filter_complex, "-map", f"[{current}]", "-map", "0:a?",
           "-t", f"{duration:.3f}", *video_encode_args(), "-c:a", "copy",
           "-movflags", "+faststart", str(out)]
    try:
        media.run_progress(cmd, duration, progress)
    except ToolError as exc:
        detail = dict(getattr(exc, "detail", None) or {})
        detail["text_input"] = {
            "text": text[:120], "animation": animation, "position": position,
            "size": style.get("size"), "window": [round(s, 2), round(e, 2)],
            "frame": f"{width}x{height}",
        }
        raise ToolError(
            f"text overlay could not be rendered ({detail.get('reason', 'ffmpeg failed')}) for "
            f"text={text[:60]!r} animation={animation} size={style.get('size')} "
            f"position={position} on a {width}x{height} frame",
            detail,
        ) from exc
    result = _finish(store, out, work, f"{note}.mp4", src.id)
    result["text_window"] = [round(s, 2), round(e, 2)]
    return result


# ------------------------------------------------------------- ken burns ---

def op_ken_burns(store: AssetStore, progress: Callable[[float], None], src_id: str,
                 zoom_from: float = 1.0, zoom_to: float = 1.25,
                 pan_from: str = "center", pan_to: str = "center",
                 note: str = "kenburns") -> dict:
    src = store.get(src_id)
    width, height = even(int(src.info["width"])), even(int(src.info["height"]))
    duration = float(src.info.get("duration") or 0)
    fps = int(src.info.get("fps") or config.DEFAULT_FPS)
    z0 = max(1.0, min(3.0, float(zoom_from)))
    z1 = max(1.0, min(3.0, float(zoom_to)))
    if abs(z1 - z0) < 0.001 and pan_from == pan_to:
        raise ToolError("ken burns needs a zoom change or a pan; both are static")

    def pan_xy(name: str) -> tuple[float, float]:
        table = {"center": (0.5, 0.5), "left": (0.0, 0.5), "right": (1.0, 0.5),
                 "top": (0.5, 0.0), "bottom": (0.5, 1.0), "top-left": (0.0, 0.0),
                 "top-right": (1.0, 0.0), "bottom-left": (0.0, 1.0), "bottom-right": (1.0, 1.0)}
        key = (name or "center").lower().replace("_", "-")
        if key not in table:
            raise ToolError(f"unknown pan {name!r}; use {', '.join(table)}")
        return table[key]

    px0, py0 = pan_xy(pan_from)
    px1, py1 = pan_xy(pan_to)
    frames = max(2, int(round(duration * fps)))
    # 2x pre-scale keeps zoompan's integer crop from jittering
    vf = (
        f"scale={width * 2}:{height * 2}:force_original_aspect_ratio=increase,"
        f"crop={width * 2}:{height * 2},"
        f"zoompan=z='{z0:.4f}+({z1:.4f}-{z0:.4f})*on/{frames - 1}':"
        f"x='(iw-iw/zoom)*({px0:.4f}+({px1:.4f}-{px0:.4f})*on/{frames - 1})':"
        f"y='(ih-ih/zoom)*({py0:.4f}+({py1:.4f}-{py0:.4f})*on/{frames - 1})':"
        f"d=1:s={width}x{height}:fps={fps},format=yuv420p"
    )
    work = media.workdir()
    out = work / "out.mp4"
    cmd = [config.FFMPEG, "-y", "-i", src.path, "-map", "0:v:0", "-map", "0:a?",
           "-vf", vf, "-t", f"{duration:.3f}", *video_encode_args(), "-c:a", "copy",
           "-movflags", "+faststart", str(out)]
    media.run_progress(cmd, duration, progress)
    return _finish(store, out, work, f"{note}.mp4", src.id)


# ------------------------------------------------------------------ audio ---

def op_audio(store: AssetStore, progress: Callable[[float], None], src_id: str,
             audio: str, mode: str = "mix", music_db: float = -16.0, duck: bool = True,
             duck_ratio: float = 8.0, fade_in: float = 0.6, fade_out: float = 1.2,
             loop: bool = True, note: str = "audio") -> dict:
    src = store.get(src_id)
    duration = float(src.info.get("duration") or 0)
    mode = (mode or "mix").lower()
    if mode not in ("mix", "replace"):
        raise ToolError("mode must be mix (keep the voice) or replace (music only)")
    work = media.workdir()
    music_path: Path
    if str(audio).startswith(("http://", "https://")):
        music_path = media.download(audio, work / "music.src", max_mb=config.MAX_DOWNLOAD_MB)
    else:
        asset = store.get(audio)
        music_path = Path(asset.path)
    music_info = media.probe(music_path)
    if not music_info.get("audio_codec"):
        raise ToolError("that file has no audio track")

    inputs = ["-i", src.path]
    if loop:
        inputs += ["-stream_loop", "-1"]
    inputs += ["-i", str(music_path)]

    music_chain = f"[1:a]volume={music_db}dB"
    if fade_in > 0:
        music_chain += f",afade=t=in:st=0:d={fade_in}"
    if fade_out > 0:
        music_chain += f",afade=t=out:st={max(0.0, duration - fade_out):.3f}:d={fade_out}"
    music_chain += ",aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[m]"

    has_voice = bool(src.info.get("has_audio")) and mode == "mix"
    if not has_voice:
        filter_complex = music_chain
        map_audio = "[m]"
    elif duck:
        filter_complex = ";".join([
            music_chain,
            "[0:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,asplit=2[voice][sc]",
            f"[m][sc]sidechaincompress=threshold=0.035:ratio={duck_ratio}:attack=12:release=380[duck]",
            "[voice][duck]amix=inputs=2:duration=first:normalize=0[aout]",
        ])
        map_audio = "[aout]"
    else:
        filter_complex = ";".join([
            music_chain,
            "[0:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[voice]",
            "[voice][m]amix=inputs=2:duration=first:normalize=0[aout]",
        ])
        map_audio = "[aout]"

    out = work / "out.mp4"
    cmd = [config.FFMPEG, "-y", *inputs, "-filter_complex", filter_complex,
           "-map", "0:v:0", "-map", map_audio, "-t", f"{duration:.3f}",
           "-c:v", "copy", *audio_encode_args(), "-movflags", "+faststart", str(out)]
    media.run_progress(cmd, duration, progress)
    result = _finish(store, out, work, f"{note}.mp4", src.id)
    result["mode"] = mode
    result["ducked"] = bool(duck and has_voice)
    return result


# ------------------------------------------------------------------ speed ---

def _atempo_chain(factor: float) -> str:
    parts = []
    remaining = factor
    while remaining > 2.0:
        parts.append("atempo=2.0")
        remaining /= 2.0
    while remaining < 0.5:
        parts.append("atempo=0.5")
        remaining /= 0.5
    parts.append(f"atempo={remaining:.4f}")
    return ",".join(parts)


def op_speed(store: AssetStore, progress: Callable[[float], None], src_id: str,
             factor: float = 2.0, preserve_pitch: bool = True, note: str = "speed") -> dict:
    src = store.get(src_id)
    try:
        factor = float(factor)
    except (TypeError, ValueError):
        raise ToolError("factor must be a number, e.g. 2 for double speed or 0.5 for half")
    if not 0.1 <= factor <= 10:
        raise ToolError("factor must be between 0.1 and 10")
    duration = float(src.info.get("duration") or 0)
    expected = duration / factor
    work = media.workdir()
    out = work / "out.mp4"
    fps = int(round(float(src.info.get("fps") or config.DEFAULT_FPS))) or config.DEFAULT_FPS
    # setpts alone reinterprets the timebase, which doubled the reported frame rate;
    # pin the frame rate back to the source and force constant frame rate output
    vf = f"setpts=PTS/{factor:.6f},fps={fps}"
    cmd = [config.FFMPEG, "-y", "-i", src.path, "-map", "0:v:0"]
    if src.info.get("has_audio"):
        if preserve_pitch:
            af = _atempo_chain(factor)
        else:
            af = f"asetrate=48000*{factor:.6f},aresample=48000,atempo={1 / factor:.6f}"
        cmd += ["-map", "0:a:0", "-vf", vf, "-af", af]
    else:
        cmd += ["-vf", vf]
    cmd += ["-r", str(fps), "-fps_mode", "cfr",
            *video_encode_args(), *audio_encode_args(), "-movflags", "+faststart", str(out)]
    media.run_progress(cmd, expected, progress)
    result = _finish(store, out, work, f"{note}.mp4", src.id)
    result["expected_seconds"] = round(expected, 3)
    return result


# ----------------------------------------------------------------- colour ---

def op_grade(store: AssetStore, progress: Callable[[float], None], src_id: str,
             brightness: float = 0.0, contrast: float = 1.0, saturation: float = 1.0,
             gamma: float = 1.0, lut: str | None = None, note: str = "graded") -> dict:
    src = store.get(src_id)
    duration = float(src.info.get("duration") or 0)
    work = media.workdir()
    chain = [f"eq=brightness={max(-1.0, min(1.0, float(brightness))):.3f}"
             f":contrast={max(0.0, min(3.0, float(contrast))):.3f}"
             f":saturation={max(0.0, min(3.0, float(saturation))):.3f}"
             f":gamma={max(0.1, min(3.0, float(gamma))):.3f}"]
    if lut:
        if str(lut).startswith(("http://", "https://")):
            lut_path = media.download(lut, work / "look.cube")
        else:
            raise ToolError("pass the LUT as an https URL to a .cube file")
        chain.append(f"lut3d=file={media.filter_path(lut_path)}")
    out = work / "out.mp4"
    cmd = [config.FFMPEG, "-y", "-i", src.path, "-map", "0:v:0", "-map", "0:a?",
           "-vf", ",".join(chain), *video_encode_args(), "-c:a", "copy",
           "-movflags", "+faststart", str(out)]
    media.run_progress(cmd, duration, progress)
    return _finish(store, out, work, f"{note}.mp4", src.id)


# ----------------------------------------------------------------- export ---

def op_export(store: AssetStore, progress: Callable[[float], None], src_id: str,
              name: str | None = None) -> dict:
    src = store.get(src_id)
    info = src.info
    duration = float(info.get("duration") or 0)
    already_mp4 = (info.get("container") or "").find("mp4") >= 0
    good_codecs = info.get("video_codec") == "h264" and (
        not info.get("has_audio") or info.get("audio_codec") == "aac"
    )
    work = media.workdir()
    out = work / "out.mp4"
    if already_mp4 and good_codecs:
        cmd = [config.FFMPEG, "-y", "-i", src.path, "-map", "0", "-c", "copy",
               "-movflags", "+faststart", str(out)]
        media.run_progress(cmd, duration, progress)
    else:
        cmd = [config.FFMPEG, "-y", "-i", src.path, "-map", "0:v:0", "-map", "0:a?",
               *video_encode_args(), *audio_encode_args(),
               "-movflags", "+faststart", str(out)]
        media.run_progress(cmd, duration, progress)
    filename = f"{name}.mp4" if name else "final.mp4"
    asset = store.add(out, kind="video", info=media.require_video(out), filename=filename,
                      note=name or "export", parent=src.id)
    media.cleanup(work)
    data = asset.to_dict()
    data["streamable"] = True
    data["verified"] = {k: asset.info.get(k) for k in ("duration", "width", "height", "fps", "has_audio")}
    data["expires_in_minutes"] = config.ASSET_TTL_MINUTES
    data["warning"] = (
        f"Download this now: the file lives on the server's temporary disk and is deleted after "
        f"{config.ASSET_TTL_MINUTES} minutes, and it disappears immediately if the host restarts or "
        "sleeps (free hosting keeps no persistent disk). Save it locally before ending the session."
    )
    return data


# ------------------------------------------------------- one-pass edit ---

def op_edit(store: AssetStore, progress: Callable[[float], None], src_id: str,
            start=0, end=None, framing: str = "", framing_mode: str = "crop",
            brightness: float = 0.0, contrast: float = 1.0, saturation: float = 1.0,
            gamma: float = 1.0, lut: str | None = None,
            zoom_from: float = 1.0, zoom_to: float = 1.0,
            pan_from: str = "center", pan_to: str = "center",
            text: str = "", text_start=0, text_end=None, text_position: str = "bottom",
            text_style: dict | None = None, text_animation: str = "fade",
            srt: str | None = None, lines: list[dict] | None = None,
            caption_style: dict | None = None, note: str = "edit") -> dict:
    """Trim, frame, grade, Ken Burns, text and captions in a single ffmpeg pass."""
    from . import captions as captions_mod
    from .ops import _bounds, _finish

    src = store.get(src_id)
    s, e = _bounds(src, start, end)
    duration = round(e - s, 3)
    work = media.workdir()
    out = work / "out.mp4"
    fps = int(src.info.get("fps") or config.DEFAULT_FPS)
    src_w, src_h = even(int(src.info["width"])), even(int(src.info["height"]))

    target = media.aspect_from(framing) if framing else (src_w, src_h)
    width, height = even(int(target[0])), even(int(target[1]))
    mode = (framing_mode or "crop").lower()

    chain: list[str] = []
    if mode == "pad":
        chain.append(f"scale={width}:{height}:force_original_aspect_ratio=decrease")
        chain.append(f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black")
    elif mode == "fit":
        chain.append(f"scale={width}:{height}:force_original_aspect_ratio=decrease")
    else:
        chain.append(f"scale={width}:{height}:force_original_aspect_ratio=increase")
        chain.append(f"crop={width}:{height}")
    chain.append("setsar=1")

    if any(abs(v - 1.0) > 1e-3 for v in (brightness, contrast, saturation, gamma)):
        chain.append(
            f"eq=brightness={max(-1.0, min(1.0, float(brightness))):.3f}"
            f":contrast={max(0.0, min(3.0, float(contrast))):.3f}"
            f":saturation={max(0.0, min(3.0, float(saturation))):.3f}"
            f":gamma={max(0.1, min(3.0, float(gamma))):.3f}"
        )
    if lut:
        lut_path = media.download(lut, work / "look.cube") if str(lut).startswith(("http://", "https://")) else None
        if lut_path is None:
            raise ToolError("pass the LUT as an https URL to a .cube file")
        chain.append(f"lut3d=file={media.filter_path(lut_path)}")

    z0 = max(1.0, min(3.0, float(zoom_from)))
    z1 = max(1.0, min(3.0, float(zoom_to)))
    if abs(z1 - z0) > 1e-3 or pan_from != pan_to:
        table = {"center": (0.5, 0.5), "left": (0.0, 0.5), "right": (1.0, 0.5),
                 "top": (0.5, 0.0), "bottom": (0.5, 1.0), "top-left": (0.0, 0.0),
                 "top-right": (1.0, 0.0), "bottom-left": (0.0, 1.0), "bottom-right": (1.0, 1.0)}
        p0 = table.get((pan_from or "center").lower(), (0.5, 0.5))
        p1 = table.get((pan_to or "center").lower(), (0.5, 0.5))
        frames = max(2, int(round(duration * fps)))
        chain.append(f"scale={width * 2}:{height * 2}:force_original_aspect_ratio=increase")
        chain.append(f"crop={width * 2}:{height * 2}")
        chain.append(
            f"zoompan=z='{z0:.4f}+({z1:.4f}-{z0:.4f})*on/{frames - 1}':"
            f"x='(iw-iw/zoom)*({p0[0]:.4f}+({p1[0]:.4f}-{p0[0]:.4f})*on/{frames - 1})':"
            f"y='(ih-ih/zoom)*({p0[1]:.4f}+({p1[1]:.4f}-{p0[1]:.4f})*on/{frames - 1})':"
            f"d=1:s={width}x{height}:fps={fps}"
        )
    chain.append("format=yuv420p")

    inputs = ["-ss", f"{s:.3f}", "-to", f"{e:.3f}", "-i", src.path]
    filter_parts = ["[0:v]" + ",".join(chain) + "[base]"]
    current = "base"

    style = text_style or {}
    if (text or "").strip():
        ts = max(0.0, parse_timecode(text_start, 0.0))
        te = min(duration, parse_timecode(text_end, min(duration, ts + 3.0)))
        if te - ts < 0.2:
            raise ToolError("the text window is empty after the trim; widen text_end")
        png, png_w, png_h = _text_png(text, width, height, style, work / "text.png")
        cx, cy = _anchor(text_position, width, height, style)
        fade = min(0.35, max(0.08, (te - ts) / 3))
        inputs += ["-loop", "1", "-framerate", str(fps), "-t", f"{duration + 1:.3f}", "-i", str(png)]
        pre = ""
        if text_animation == "fade":
            pre = (f",fade=t=in:st={ts:.3f}:d={fade:.3f}:alpha=1"
                   f",fade=t=out:st={te - fade:.3f}:d={fade:.3f}:alpha=1")
        elif text_animation in ("slide", "pop"):
            pre = f",fade=t=in:st={ts:.3f}:d={fade / 2:.3f}:alpha=1"
        filter_parts.append(f"[1:v]format=rgba{pre}[ov]")
        y = cy - png_h // 2
        if text_animation == "slide":
            y_expr = f"{y} + (1-min(max((t-{ts:.3f})/0.35,0),1))*{int(height * 0.06)}"
        elif text_animation == "pop":
            y_expr = f"{y} + (1-min(max((t-{ts:.3f})/0.18,0),1))*{int(height * 0.02)}"
        else:
            y_expr = str(y)
        filter_parts.append(
            f"[{current}][ov]overlay=x={cx - png_w // 2}:y='{y_expr}':eval=frame:"
            f"enable='between(t,{ts:.3f},{te:.3f})':format=auto[vtext]"
        )
        current = "vtext"

    if srt or lines:
        cues = captions_mod.cues_from(srt, lines)
        ass_path = captions_mod.write_ass(cues, width, height, caption_style or {}, work / "subs.ass")
        filter_parts.append(f"[{current}]subtitles=filename={media.filter_path(ass_path)}[vsub]")
        current = "vsub"

    cmd = [config.FFMPEG, "-y", *inputs, "-filter_complex_threads", "1",
           "-filter_complex", ";".join(filter_parts), "-map", f"[{current}]", "-map", "0:a?",
           "-t", f"{duration:.3f}", *video_encode_args(), *audio_encode_args(),
           "-movflags", "+faststart", str(out)]
    media.run_progress(cmd, duration, progress)
    result = _finish(store, out, work, f"{note}.mp4", src.id)
    result["one_pass"] = True
    result["passes"] = 1
    return result
