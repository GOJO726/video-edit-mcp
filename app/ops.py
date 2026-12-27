"""Structural edits: trim, split, join, framing, captions."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from . import captions, config, media
from .media import ToolError, even, filter_path, parse_timecode, video_encode_args, audio_encode_args
from .store import Asset, AssetStore


# ---------------------------------------------------------------- helpers ---

def _finish(store: AssetStore, out: Path, work: Path, note: str, parent: str | None,
            kind: str = "video") -> dict:
    if not out.exists() or out.stat().st_size == 0:
        raise ToolError("the edit produced an empty file; nothing was saved")
    info = media.require_video(out) if kind == "video" else media.probe(out)
    if kind == "video" and info["duration"] < 0.05:
        raise ToolError("the edit produced a clip shorter than a frame; check the trim points")
    asset = store.add(out, kind=kind, info=info, filename=note, note=note, parent=parent)
    media.cleanup(work)
    return asset.to_dict()


def _bounds(src: Asset, start, end) -> tuple[float, float]:
    duration = float(src.info.get("duration") or 0)
    s = max(0.0, min(parse_timecode(start, 0.0), duration))
    e = parse_timecode(end, duration)
    if e <= 0 or e > duration + 0.05:
        e = duration
    if e - s < 0.1:
        raise ToolError(f"trim window {s:.2f}s to {e:.2f}s is empty; the clip is {duration:.2f}s long")
    return round(s, 3), round(e, 3)


def _vf_chain(*parts: str) -> str:
    return ",".join(p for p in parts if p)


# ------------------------------------------------------------------ trim ---

def op_trim(store: AssetStore, progress: Callable[[float], None], src_id: str, start, end,
            note: str = "trim") -> dict:
    src = store.get(src_id)
    s, e = _bounds(src, start, end)
    work = media.workdir()
    out = work / "out.mp4"
    cmd = [
        config.FFMPEG, "-y", "-ss", f"{s:.3f}", "-to", f"{e:.3f}", "-i", src.path,
        "-map", "0:v:0", "-map", "0:a?",
        *video_encode_args(), *audio_encode_args(),
        "-movflags", "+faststart", str(out),
    ]
    media.run_progress(cmd, e - s, progress)
    return _finish(store, out, work, f"{note}-{s:.1f}s-{e:.1f}s.mp4", src.id)


def op_split(store: AssetStore, progress: Callable[[float], None], src_id: str, at,
             note: str = "split") -> dict:
    src = store.get(src_id)
    duration = float(src.info.get("duration") or 0)
    point = parse_timecode(at, duration / 2)
    if not (0.2 < point < duration - 0.2):
        raise ToolError(f"split point {point:.2f}s is outside the clip (0.2s to {duration - 0.2:.2f}s)")
    first = op_trim(store, progress, src_id, 0, point, note=f"{note}-a")
    second = op_trim(store, progress, src_id, point, duration, note=f"{note}-b")
    return {"parts": [first, second], "split_at": round(point, 3)}


# ------------------------------------------------------------------ join ---

def _audio_src(index: int, dur: float, has_audio: bool) -> str:
    if has_audio:
        return f"[{index}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[a{index}]"
    return f"anullsrc=r=48000:cl=stereo,atrim=0:{dur:.3f},aformat=sample_fmts=fltp:channel_layouts=stereo[a{index}]"


def op_join(store: AssetStore, progress: Callable[[float], None], ids: list[str],
            transition: str = "cut", transition_seconds: float = 0.6,
            fps: int | None = None, note: str = "join") -> dict:
    if not ids or len(ids) < 2:
        raise ToolError("join needs at least two asset ids in the order you want them")
    assets = [store.get(i) for i in ids]
    base = assets[0]
    width = even(int(base.info["width"]))
    height = even(int(base.info["height"]))
    out_fps = int(fps or base.info.get("fps") or config.DEFAULT_FPS)
    transition = (transition or "cut").lower().replace("-", "_")
    if transition not in ("cut", "crossfade", "dip_to_black", "dip_white", "wipeleft", "slideleft"):
        raise ToolError("transition must be cut, crossfade, dip_to_black, dip_white, wipeleft or slideleft")
    durations = [float(a.info.get("duration") or 0) for a in assets]
    total = sum(durations)
    work = media.workdir()
    out = work / "out.mp4"

    parts: list[str] = []
    inputs: list[str] = []
    for index, asset in enumerate(assets):
        inputs += ["-threads", str(config.FFMPEG_THREADS), "-i", asset.path]
        parts.append(
            f"[{index}:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={out_fps},format=yuv420p[v{index}]"
        )
        parts.append(_audio_src(index, durations[index], bool(asset.info.get("has_audio"))))

    if transition == "cut":
        chain = "".join(f"[v{i}][a{i}]" for i in range(len(assets)))
        parts.append(f"{chain}concat=n={len(assets)}:v=1:a=1[vout][aout]")
        expected = total
    else:
        overlap = max(0.1, min(float(transition_seconds), min(durations) * 0.8))
        xfade_name = {"crossfade": "fade", "dip_to_black": "fadeblack",
                      "dip_white": "fadewhite", "wipeleft": "wipeleft",
                      "slideleft": "slideleft"}[transition]
        current_v, current_a = "v0", "a0"
        offset = durations[0]
        for index in range(1, len(assets)):
            last = index == len(assets) - 1
            next_v = "vout" if last else f"vx{index}"
            next_a = "aout" if last else f"ax{index}"
            parts.append(
                f"[{current_v}][v{index}]xfade=transition={xfade_name}:"
                f"duration={overlap:.3f}:offset={max(0.0, offset - overlap):.3f}[{next_v}]"
            )
            parts.append(f"[{current_a}][a{index}]acrossfade=d={overlap:.3f}:c1=tri:c2=tri[{next_a}]")
            current_v, current_a = next_v, next_a
            offset = offset + durations[index] - overlap
        expected = total - overlap * (len(assets) - 1)

    filter_complex = ";".join(parts)
    cmd = [config.FFMPEG, "-y", *inputs, "-filter_complex_threads", "1",
           "-filter_complex", filter_complex, "-map", "[vout]", "-map", "[aout]",
           *video_encode_args(), *audio_encode_args(),
           "-movflags", "+faststart", str(out)]
    media.run_progress(cmd, expected, progress)
    result = _finish(store, out, work, f"{note}-{len(assets)}clips.mp4", base.id)
    result["expected_seconds"] = round(expected, 3)
    result["transition"] = transition
    return result


# -------------------------------------------------------------- framing ---

def op_framing(store: AssetStore, progress: Callable[[float], None], src_id: str,
               aspect: str = "9:16", mode: str = "crop", note: str = "framed") -> dict:
    src = store.get(src_id)
    target = media.aspect_from(aspect)
    if not target:
        raise ToolError("give a framing: 9:16, 16:9, 1:1, 4:5 or WxH")
    width, height = even(target[0]), even(target[1])
    mode = (mode or "crop").lower()
    duration = float(src.info.get("duration") or 0)
    work = media.workdir()
    out = work / "out.mp4"
    if mode == "crop":
        vf = (
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1"
        )
    elif mode == "pad":
        vf = (
            f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1"
        )
    elif mode == "fit":
        vf = f"scale={width}:{height}:force_original_aspect_ratio=decrease,setsar=1"
    else:
        raise ToolError("mode must be crop (fill and cut), pad (fit with bars) or fit (scale only)")
    cmd = [config.FFMPEG, "-y", "-i", src.path, "-map", "0:v:0", "-map", "0:a?",
           "-vf", vf, *video_encode_args(), *audio_encode_args(),
           "-movflags", "+faststart", str(out)]
    media.run_progress(cmd, duration, progress)
    return _finish(store, out, work, f"{note}-{width}x{height}.mp4", src.id)


# ------------------------------------------------------------- captions ---

def op_captions(store: AssetStore, progress: Callable[[float], None], src_id: str,
                srt: str | None = None, lines: list[dict] | None = None,
                style: dict | None = None, note: str = "captioned") -> dict:
    src = store.get(src_id)
    style = style or {}
    cues = captions.cues_from(srt, lines)
    width = int(src.info["width"])
    height = int(src.info["height"])
    duration = float(src.info.get("duration") or 0)
    work = media.workdir()
    ass_path = captions.write_ass(cues, width, height, style, work / "subs.ass")
    out = work / "out.mp4"
    vf = f"subtitles=filename={filter_path(ass_path)}"
    cmd = [config.FFMPEG, "-y", "-i", src.path, "-map", "0:v:0", "-map", "0:a?",
           "-vf", vf, *video_encode_args(), "-c:a", "copy",
           "-movflags", "+faststart", str(out)]
    media.run_progress(cmd, duration, progress)
    result = _finish(store, out, work, f"{note}-{len(cues)}lines.mp4", src.id)
    result["caption_count"] = len(cues)
    result["first_caption_at"] = round(cues[0].start, 2)
    return result
