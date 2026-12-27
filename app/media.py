"""ffmpeg / ffprobe plumbing. Media never passes through Python memory: every
operation is a subprocess reading and writing files on disk."""
from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import urlparse

from . import config


class ToolError(Exception):
    """A problem the caller can fix. Rendered to the model as a clean message."""

    def __init__(self, message: str, detail: dict | None = None) -> None:
        super().__init__(message)
        self.detail = detail or {}


def _failure(stderr: str, returncode: int | None, cmd: list[str] | None) -> ToolError:
    tail = _tail(stderr, lines=12)
    reason = _reason(tail)
    detail = {
        "exit_code": returncode,
        "reason": reason,
        "stderr_tail": tail,
        "command": " ".join(cmd or [])[:600],
    }
    return ToolError(f"{reason} ({tail})", detail)


def _reason(tail: str) -> str:
    """One plain sentence a person can act on, from ffmpeg's own words."""
    low = tail.lower()
    table = [
        ("3d lut is empty", "the LUT file is not a usable .cube"),
        ("lut3d", "the LUT could not be applied"),
        ("no such file", "a source file or font was missing inside the container"),
        ("cannot allocate memory", "the render ran out of memory on this instance"),
        ("killed", "the render was killed, most likely out of memory"),
        ("invalid data found", "that file is not a video this build can decode"),
        ("does not contain any stream", "that file has no usable video stream"),
        ("fontconfig error", "no usable font inside the container"),
        ("unable to find a suitable output format", "the output container was rejected"),
        ("error opening filters", "the filter graph was rejected by this ffmpeg build"),
        ("unrecognized option", "this ffmpeg build does not support one of the options used"),
        ("error while opening encoder", "the video encoder could not start"),
        ("conversion failed", "ffmpeg could not finish this edit"),
    ]
    for needle, sentence in table:
        if needle in low:
            return sentence
    return "ffmpeg failed on this edit"


# ---------------------------------------------------------------- process ---

def run(cmd: list[str], timeout: int | None = None) -> tuple[str, str]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout or config.FFMPEG_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise ToolError(
            f"ffmpeg ran past {timeout or config.FFMPEG_TIMEOUT}s and was stopped. "
            "Try a shorter clip, a lower resolution, or the browser renderer."
        )
    if proc.returncode != 0:
        raise _failure(proc.stderr, proc.returncode, cmd)
    return proc.stdout, proc.stderr


def _tail(text: str, lines: int = 6) -> str:
    rows = [r.strip() for r in (text or "").strip().splitlines() if r.strip()]
    return " | ".join(rows[-lines:])[:1200]


def run_progress(
    cmd: list[str],
    duration: float | None,
    on_progress: Callable[[float], None] | None = None,
    timeout: int | None = None,
) -> None:
    """Run ffmpeg with `-progress pipe:1` and report 0..1 progress."""
    full = [cmd[0], "-hide_banner", "-nostdin", "-progress", "pipe:1", "-loglevel", "error"] + cmd[1:]
    # stderr goes to a file, not a pipe: an undrained pipe fills at 64 KB and blocks ffmpeg,
    # which used to turn a real ffmpeg error into a generic timeout with no message
    err_file = tempfile.TemporaryFile()
    proc = subprocess.Popen(full, stdout=subprocess.PIPE, stderr=err_file, text=True)
    deadline = time.time() + (timeout or config.FFMPEG_TIMEOUT)
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            if time.time() > deadline:
                proc.kill()
                err_file.seek(0)
                partial = err_file.read().decode("utf-8", "replace")
                raise ToolError(
                    "the render ran past the time limit and was stopped",
                    {"reason": "this edit needs more CPU time than the instance allows",
                     "stderr_tail": _tail(partial, lines=8), "exit_code": None,
                     "command": " ".join(cmd)[:600]},
                )
            if line.startswith("out_time_ms=") and duration and on_progress:
                raw = line.split("=", 1)[1].strip()
                if raw.isdigit():
                    on_progress(min(1.0, (int(raw) / 1_000_000) / max(duration, 0.01)))
            elif line.startswith("out_time_us=") and duration and on_progress:
                raw = line.split("=", 1)[1].strip()
                if raw.isdigit():
                    on_progress(min(1.0, (int(raw) / 1_000_000) / max(duration, 0.01)))
        proc.wait(timeout=max(1, deadline - time.time()))
    finally:
        if proc.poll() is None:
            proc.kill()
    err_file.seek(0)
    stderr_text = err_file.read().decode("utf-8", "replace")
    err_file.close()
    if proc.returncode not in (0, None):
        raise _failure(stderr_text, proc.returncode, cmd)
    if on_progress:
        on_progress(1.0)


# ------------------------------------------------------------------ probe ---

def probe(path: str | Path) -> dict:
    out, _ = run(
        [
            config.FFPROBE, "-v", "error", "-print_format", "json",
            "-show_format", "-show_streams", str(path),
        ],
        timeout=60,
    )
    data = json.loads(out or "{}")
    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    duration = 0.0
    for candidate in (fmt.get("duration"), (video or {}).get("duration"), (audio or {}).get("duration")):
        try:
            duration = float(candidate)
            break
        except (TypeError, ValueError):
            continue
    fps = 0.0
    if video:
        rate = video.get("avg_frame_rate") or video.get("r_frame_rate") or "0/1"
        try:
            num, den = rate.split("/")
            fps = float(num) / float(den) if float(den) else 0.0
        except (ValueError, ZeroDivisionError):
            fps = 0.0
    rotation = 0
    if video:
        for side in video.get("side_data_list") or []:
            if "rotation" in side:
                try:
                    rotation = int(float(side["rotation"]))
                except (TypeError, ValueError):
                    rotation = 0
    width = int((video or {}).get("width") or 0)
    height = int((video or {}).get("height") or 0)
    if rotation % 180 == 90:
        width, height = height, width
    return {
        "duration": round(duration, 3),
        "width": width,
        "height": height,
        "fps": round(fps, 3),
        "video_codec": (video or {}).get("codec_name"),
        "audio_codec": (audio or {}).get("codec_name"),
        "has_audio": audio is not None,
        "pix_fmt": (video or {}).get("pix_fmt"),
        "bitrate_kbps": int(int(fmt.get("bit_rate") or 0) / 1000),
        "size_bytes": int(fmt.get("size") or 0),
        "container": fmt.get("format_name"),
    }


def require_video(path: str | Path) -> dict:
    info = probe(path)
    if not info["width"] or not info["height"]:
        raise ToolError("that file has no video stream; import a video file, not audio or an image")
    if info["duration"] <= 0:
        raise ToolError("could not read a duration from that file; it may be corrupt")
    return info


# --------------------------------------------------------------- download ---

_PRIVATE_HOST_SUFFIXES = (".local", ".internal", ".localhost")


def _check_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ToolError("only http(s) URLs can be imported")
    host = parsed.hostname or ""
    if not host:
        raise ToolError("that URL has no host")
    if host.lower().endswith(_PRIVATE_HOST_SUFFIXES) or host.lower() == "localhost":
        raise ToolError("local addresses are not allowed")
    if os.environ.get("ALLOW_PRIVATE_HOSTS") == "1":   # local self-host testing only
        return url
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        raise ToolError(f"could not resolve {host}")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            raise ToolError("that URL points to a private address and is not allowed")
    return url


def download(url: str, dest: Path, max_mb: int | None = None) -> Path:
    """Stream a URL to disk with a hard byte cap. Never buffers the body."""
    import httpx2 as httpx  # the mcp SDK ships httpx2; it speaks normal HTTP

    max_bytes = (max_mb or config.MAX_DOWNLOAD_MB) * 1024 * 1024
    _check_url(url)
    dest.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with httpx.Client(follow_redirects=True, timeout=config.DOWNLOAD_TIMEOUT) as client:
        with client.stream("GET", url) as resp:
            if resp.status_code >= 400:
                raise ToolError(f"download failed: HTTP {resp.status_code} from {url}")
            declared = resp.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > max_bytes:
                raise ToolError(
                    f"that file is {int(declared) / 1e6:.0f} MB; the cap is {max_bytes / 1e6:.0f} MB"
                )
            with open(dest, "wb") as fh:
                for chunk in resp.iter_bytes(65536):
                    written += len(chunk)
                    if written > max_bytes:
                        fh.close()
                        dest.unlink(missing_ok=True)
                        raise ToolError(
                            f"download went past the {max_bytes / 1e6:.0f} MB cap and was stopped"
                        )
                    fh.write(chunk)
    if written == 0:
        dest.unlink(missing_ok=True)
        raise ToolError("the download was empty")
    return dest


# --------------------------------------------------------------- escaping ---

def filter_path(path: str | Path) -> str:
    """Escape a filesystem path for use as a filter argument value."""
    text = str(path)
    text = text.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")
    text = text.replace("[", "\\[").replace("]", "\\]").replace(",", "\\,")
    return text


def drawtext_escape(text: str) -> str:
    """Escaping for drawtext when text is passed inline (kept for short strings)."""
    for ch in ("\\", ":", "'", "%", "[", "]", ",", ";"):
        text = text.replace(ch, "\\" + ch)
    return text


# ------------------------------------------------------------- utilities ---

def workdir() -> Path:
    path = Path(tempfile.mkdtemp(dir=str(config.TMP_DIR)))
    return path


def cleanup(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


def parse_timecode(value: str | float | int | None, default: float = 0.0) -> float:
    """Accept 12.5, '12.5', '00:00:12.500', '1:02'."""
    if value is None or value == "":
        return default
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if re.fullmatch(r"-?\d+(\.\d+)?", text):
        return float(text)
    parts = text.split(":")
    if not all(re.fullmatch(r"\d+(\.\d+)?", p) for p in parts):
        raise ToolError(f"could not read the time {value!r}; use seconds (12.5) or mm:ss (1:02.5)")
    total = 0.0
    for part in parts:
        total = total * 60 + float(part)
    return total


def aspect_from(value: str | None) -> tuple[int, int] | None:
    if not value:
        return None
    text = str(value).strip().lower()
    presets = {
        "9:16": (1080, 1920), "vertical": (1080, 1920), "portrait": (1080, 1920),
        "16:9": (1920, 1080), "horizontal": (1920, 1080), "landscape": (1920, 1080),
        "1:1": (1080, 1080), "square": (1080, 1080),
        "4:5": (1080, 1350), "4:3": (1440, 1080),
    }
    if text in presets:
        return presets[text]
    match = re.fullmatch(r"(\d{2,5})\s*[x×]\s*(\d{2,5})", text)
    if match:
        return int(match.group(1)), int(match.group(2))
    raise ToolError(f"unknown framing {value!r}; use 9:16, 16:9, 1:1, 4:5 or WxH")


def even(value: int) -> int:
    return value if value % 2 == 0 else value + 1


def video_encode_args(crf: int | None = None) -> list[str]:
    return [
        "-c:v", "libx264",
        "-preset", config.X264_PRESET,
        "-crf", str(crf or config.X264_CRF),
        "-pix_fmt", "yuv420p",
        "-threads", str(config.FFMPEG_THREADS),
        # cheap encoder state: the free instance has no CPU to spare and little RAM
        "-x264-params", "rc-lookahead=0:ref=1:bframes=0:weightp=0",
        "-profile:v", "high",
        "-level", "4.2",
    ]


def audio_encode_args() -> list[str]:
    return ["-c:a", "aac", "-b:a", config.AUDIO_BITRATE, "-ac", "2", "-ar", "48000"]
