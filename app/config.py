"""Configuration and limits. Everything is env-overridable so the same image runs
locally and on a 512 MB free host."""
from __future__ import annotations

import os
import shutil
from pathlib import Path

APP_NAME = "video-edit-mcp"
VERSION = "1.0.0"


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


# --- paths -----------------------------------------------------------------
DATA_DIR = Path(os.environ.get("DATA_DIR", "/tmp/video-edit"))
ASSET_DIR = DATA_DIR / "assets"
TMP_DIR = DATA_DIR / "tmp"
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

# --- binaries --------------------------------------------------------------
def _find(binary: str) -> str:
    env = os.environ.get(binary.upper())
    if env:
        return env
    found = shutil.which(binary)
    if found:
        return found
    # this box keeps its ffmpeg build outside PATH
    for guess in (f"/opt/instinct/media/bin/{binary}", f"/usr/local/bin/{binary}"):
        if Path(guess).exists():
            return guess
    return binary


FFMPEG = _find("ffmpeg")
FFPROBE = _find("ffprobe")

# --- limits ----------------------------------------------------------------
MAX_INPUT_SECONDS = _float("MAX_INPUT_SECONDS", 180)      # longest single input clip
MAX_OUTPUT_SECONDS = _float("MAX_OUTPUT_SECONDS", 300)    # longest finished timeline
MAX_HEIGHT = _int("MAX_HEIGHT", 1080)                     # tallest input frame
MAX_UPLOAD_MB = _int("MAX_UPLOAD_MB", 200)
MAX_DOWNLOAD_MB = _int("MAX_DOWNLOAD_MB", 150)
MAX_DISK_MB = _int("MAX_DISK_MB", 3072)                   # asset store budget
ASSET_TTL_MINUTES = _int("ASSET_TTL_MINUTES", 120)        # per-asset lifetime
MAX_ASSETS = _int("MAX_ASSETS", 120)

INLINE_WAIT_SECONDS = _float("INLINE_WAIT_SECONDS", 40)   # how long a tool call blocks
FFMPEG_TIMEOUT = _int("FFMPEG_TIMEOUT", 900)
DOWNLOAD_TIMEOUT = _int("DOWNLOAD_TIMEOUT", 120)

DEFAULT_FPS = _int("DEFAULT_FPS", 30)
DEFAULT_WIDTH = _int("DEFAULT_WIDTH", 1080)
DEFAULT_HEIGHT = _int("DEFAULT_HEIGHT", 1920)
X264_PRESET = os.environ.get("X264_PRESET", "veryfast")
X264_CRF = _int("X264_CRF", 24)
AUDIO_BITRATE = os.environ.get("AUDIO_BITRATE", "128k")
# one encoder thread keeps ffmpeg well inside a 512 MB container
FFMPEG_THREADS = _int("FFMPEG_THREADS", 1)

# --- access ----------------------------------------------------------------
# Optional shared key. When set, /mcp and /upload require ?key=... or X-API-Key.
API_KEY = os.environ.get("API_KEY", "").strip()

PUBLIC_BASE_URL = (
    os.environ.get("PUBLIC_BASE_URL")
    or os.environ.get("RENDER_EXTERNAL_URL")
    or "http://127.0.0.1:8000"
).rstrip("/")

# --- fonts -----------------------------------------------------------------
FONT_CANDIDATES = [
    os.environ.get("FONT_FILE", ""),
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
]
FONT_FILE = next((f for f in FONT_CANDIDATES if f and Path(f).exists()), "")
FONT_NAME = "DejaVu Sans"


def ensure_dirs() -> None:
    ASSET_DIR.mkdir(parents=True, exist_ok=True)
    TMP_DIR.mkdir(parents=True, exist_ok=True)
