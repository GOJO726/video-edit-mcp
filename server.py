"""video-edit-mcp: code-driven video editing exposed to ChatGPT and Claude.

Run:  uvicorn server:app --host 0.0.0.0 --port 8000
MCP:  POST /mcp   (Streamable HTTP)
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from starlette.routing import Mount, Route

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from app import captions as captions_mod
from app import config, effects, media, ops
from app.media import ToolError, parse_timecode
from app.store import AssetStore, JobRunner

config.ensure_dirs()

mcp = MCPServer(
    name="video-edit",
    title="Video Edit",
    version=config.VERSION,
    instructions=(
        "Video editing by code. Import a video (URL or upload), then chain edits: trim, split, "
        "join with transitions, captions, text overlays, Ken Burns, music with ducking, speed, "
        "framing, colour, export. Every edit returns a new asset_id and a download_url; pass that "
        "asset_id into the next edit. Heavy renders return a job_id: poll job_status until "
        "status is done. Files expire after a while, so finish the edit in one session."
    ),
)
store = AssetStore()
jobs = JobRunner()


def _j(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


def _queue(label: str, fn, timeout: float | None = None) -> str:
    """Run an edit as a job, blocking briefly so small edits finish inline."""
    job = jobs.submit(label, fn)
    jobs.wait(job, timeout if timeout is not None else config.INLINE_WAIT_SECONDS)
    if job.status == "done":
        return _j({"ok": True, **job.result})
    if job.status == "error":
        detail = job.detail or {}
        return _j({
            "ok": False,
            "status": "error",
            "job_id": job.id,
            "reason": detail.get("reason") or "the edit failed",
            "error": job.error,
            "exit_code": detail.get("exit_code"),
            "stderr_tail": detail.get("stderr_tail"),
            "command": detail.get("command"),
            "hint": ("This is the server's own report, not a guess: the reason line comes from "
                     "ffmpeg's stderr. If it says memory, try browser_editor for this clip."),
        })
    return _j({
        "ok": False,
        "status": job.status,
        "job_id": job.id,
        "progress": round(job.progress, 2),
        "note": ("still rendering on the server; call job_status with this job_id. "
                 "If it keeps failing or the server is too slow, call browser_editor for a "
                 "client-side render of the same asset."),
    })


def _limits_note() -> str:
    return (f"limits: {config.MAX_INPUT_SECONDS:g}s per input clip, "
            f"{config.MAX_HEIGHT}p max height, {config.MAX_DOWNLOAD_MB} MB download cap")


# ------------------------------------------------------------------ tools ---

@mcp.tool()
def server_info() -> str:
    """Show this server's limits, storage use, queue state and the links for uploading
    a file from the user's machine. Call this first if you are unsure what is allowed."""
    return _j({
        "server": config.APP_NAME,
        "version": config.VERSION,
        "base_url": config.PUBLIC_BASE_URL,
        "max_input_seconds": config.MAX_INPUT_SECONDS,
        "max_height": config.MAX_HEIGHT,
        "max_download_mb": config.MAX_DOWNLOAD_MB,
        "max_upload_mb": config.MAX_UPLOAD_MB,
        "asset_ttl_minutes": config.ASSET_TTL_MINUTES,
        "session_note": ("This host keeps no persistent disk. Files exist only until they expire "
                         f"({config.ASSET_TTL_MINUTES} min) or the service restarts/sleeps. Import, "
                         "edit, export and download in one sitting."),
        "disk_used_mb": round(store.disk_mb(), 1),
        "assets": len(store.list()),
        "active_jobs": jobs.active(),
        "upload_page": f"{config.PUBLIC_BASE_URL}/upload",
        "browser_editor": f"{config.PUBLIC_BASE_URL}/editor",
        "tools": ["import_video", "import_audio", "video_info", "edit_clip", "trim_video",
                  "split_video", "join_videos", "set_framing", "add_captions", "add_text",
                  "ken_burns", "add_audio", "change_speed", "color_grade", "export_video",
                  "job_status", "recent_jobs", "list_assets", "delete_asset", "browser_editor"],
    })


@mcp.tool()
def import_video(url: str, name: str = "", allow_downscale: bool = False) -> str:
    """Import a video from an https URL and report its properties.

    Returns an asset_id plus duration, width, height, fps and whether it has audio.
    Pass the asset_id into every other edit tool. Files must be directly downloadable
    (mp4/mov/webm/mkv). If the user has a file on their own machine, send them the
    upload link from server_info() and use the asset_id it gives back."""
    def work(job) -> dict:
        asset = _import_media(url, name=name, kind="video", allow_downscale=allow_downscale)
        return asset.to_dict()
    return _queue(f"import {url[:60]}", work)


@mcp.tool()
def import_audio(url: str, name: str = "") -> str:
    """Import an audio file (music bed, voiceover) from an https URL. Returns an
    asset_id you can pass to add_audio."""
    def work(job) -> dict:
        return _import_media(url, name=name, kind="audio").to_dict()
    return _queue(f"import audio {url[:60]}", work)


@mcp.tool()
def video_info(source: str) -> str:
    """Report properties of a video: pass an asset_id, or an https URL to probe one
    without importing it. Gives duration, resolution, fps, codecs and audio presence."""
    try:
        if str(source).startswith(("http://", "https://")):
            work = media.workdir()
            try:
                path = media.download(source, work / "probe.src")
                info = media.probe(path)
            finally:
                media.cleanup(work)
            return _j({"ok": True, "source": source, **info})
        asset = store.get(source)
        return _j({"ok": True, **asset.to_dict()})
    except ToolError as exc:
        return _j({"ok": False, "reason": str(exc), "detail": getattr(exc, "detail", None)})


@mcp.tool()
def trim_video(asset_id: str, start: float | str = 0, end: float | str | None = None,
               note: str = "trim") -> str:
    """Cut a clip to the window from `start` to `end` (seconds like 12.5, or mm:ss).
    Leave `end` empty to run to the end of the clip. Returns a new asset_id."""
    return _queue("trim", lambda job: ops.op_trim(store, job.progress_cb, asset_id, start, end, note))


@mcp.tool()
def split_video(asset_id: str, at: float | str, note: str = "split") -> str:
    """Split a clip into two at the given time. Returns two asset_ids: parts[0] before
    the cut, parts[1] after."""
    return _queue("split", lambda job: ops.op_split(store, job.progress_cb, asset_id, at, note))


@mcp.tool()
def join_videos(asset_ids: list[str], transition: str = "cut",
                transition_seconds: float = 0.6, note: str = "join") -> str:
    """Join two or more clips in the given order. transition is cut, crossfade,
    dip_to_black, dip_white, wipeleft or slideleft; transition_seconds is the overlap
    for anything other than cut. Clips are scaled to the first clip's frame."""
    return _queue("join", lambda job: ops.op_join(
        store, job.progress_cb, asset_ids, transition, transition_seconds, note=note))


@mcp.tool()
def set_framing(asset_id: str, aspect: str = "9:16", mode: str = "crop",
                note: str = "framed") -> str:
    """Reframe a clip to 9:16 (1080x1920), 16:9 (1920x1080), 1:1, 4:5 or WxH.
    mode: crop (fill the frame, cut the edges), pad (fit inside, add black bars),
    or fit (scale only, keeps the source aspect)."""
    return _queue("framing", lambda job: ops.op_framing(store, job.progress_cb, asset_id, aspect, mode, note))


@mcp.tool()
def add_captions(asset_id: str, srt: str = "", lines: list[dict] | None = None,
                 style: dict | None = None, note: str = "captioned") -> str:
    """Burn captions into the video. Send either `srt` (full SRT/WebVTT text) or
    `lines`, a list of {"start": seconds, "end": seconds, "text": "..."}.
    style keys: size (px), color ("#FFFFFF"), outline_color, outline (px),
    position ("bottom"|"middle"|"top"), margin_v, box (true for a filled box)."""
    return _queue("captions", lambda job: ops.op_captions(
        store, job.progress_cb, asset_id, srt=srt or None, lines=lines, style=style, note=note))


@mcp.tool()
def add_text(asset_id: str, text: str, start: float | str = 0, end: float | str | None = None,
             position: str = "bottom", style: dict | None = None,
             animation: str = "fade", note: str = "text") -> str:
    """Draw a text overlay for a time window. position is top, center, bottom,
    top-left, top-right, bottom-left, bottom-right, or set style x/y as fractions
    (0-1). animation: none, fade, slide or pop. style keys: size (px), color,
    outline, outline_color, box, box_color, max_width (fraction of frame width)."""
    return _queue("text", lambda job: effects.op_text(
        store, job.progress_cb, asset_id, text, start, end, position, style, animation, note))


@mcp.tool()
def ken_burns(asset_id: str, zoom_from: float = 1.0, zoom_to: float = 1.25,
              pan_from: str = "center", pan_to: str = "center", note: str = "kenburns") -> str:
    """Slow zoom/pan across a clip (Ken Burns). zoom_from/zoom_to are 1.0-3.0;
    pan_from/pan_to are center, left, right, top, bottom or a corner like top-left."""
    return _queue("ken burns", lambda job: effects.op_ken_burns(
        store, job.progress_cb, asset_id, zoom_from, zoom_to, pan_from, pan_to, note))


@mcp.tool()
def add_audio(asset_id: str, audio: str, mode: str = "mix", music_db: float = -16,
              duck: bool = True, fade_in: float = 0.6, fade_out: float = 1.2,
              loop: bool = True, note: str = "audio") -> str:
    """Add a music bed. `audio` is an asset_id from import_audio or an https URL.
    mode=mix keeps the original voice and ducks the music under it (duck=true);
    mode=replace drops the original audio and uses only the music. music_db sets the
    music level relative to the voice (-16 dB is a safe bed)."""
    return _queue("audio", lambda job: effects.op_audio(
        store, job.progress_cb, asset_id, audio, mode, music_db, duck, 8.0,
        fade_in, fade_out, loop, note))


@mcp.tool()
def change_speed(asset_id: str, factor: float = 2.0, preserve_pitch: bool = True,
                 note: str = "speed") -> str:
    """Speed a clip up (factor 2 = twice as fast) or down (0.5 = half speed).
    preserve_pitch keeps the voice natural; false gives the chipmunk/slowdown effect."""
    return _queue("speed", lambda job: effects.op_speed(
        store, job.progress_cb, asset_id, factor, preserve_pitch, note))


@mcp.tool()
def color_grade(asset_id: str, brightness: float = 0.0, contrast: float = 1.0,
                saturation: float = 1.0, gamma: float = 1.0, lut: str = "",
                note: str = "graded") -> str:
    """Basic grade. brightness -1..1, contrast 0..3, saturation 0..3, gamma 0.1..3,
    and optionally an https URL to a .cube LUT."""
    return _queue("grade", lambda job: effects.op_grade(
        store, job.progress_cb, asset_id, brightness, contrast, saturation, gamma,
        lut or None, note))


@mcp.tool()
def edit_clip(asset_id: str, start: float | str = 0, end: float | str | None = None,
              framing: str = "", framing_mode: str = "crop",
              brightness: float = 0.0, contrast: float = 1.0, saturation: float = 1.0,
              gamma: float = 1.0, lut: str = "",
              zoom_from: float = 1.0, zoom_to: float = 1.0,
              pan_from: str = "center", pan_to: str = "center",
              text: str = "", text_start: float | str = 0, text_end: float | str | None = None,
              text_position: str = "bottom", text_style: dict | None = None,
              text_animation: str = "fade", srt: str = "", lines: list[dict] | None = None,
              caption_style: dict | None = None, note: str = "edit") -> str:
    """Do a whole multi-step edit in ONE render pass: trim, reframe, colour grade,
    Ken Burns, a text overlay and captions, in that order, from one source clip.

    Use this instead of chaining trim_video -> set_framing -> color_grade -> add_text
    when the edit is a straight line: each of those is its own full re-encode, and on a
    free instance that is minutes of CPU for one clip. Times in `text_start`/`text_end`
    are relative to the trimmed clip. Empty arguments are skipped."""
    return _queue("edit", lambda job: effects.op_edit(
        store, job.progress_cb, asset_id, start, end, framing, framing_mode,
        brightness, contrast, saturation, gamma, lut or None,
        zoom_from, zoom_to, pan_from, pan_to,
        text, text_start, text_end, text_position, text_style, text_animation,
        srt or None, lines, caption_style, note))


@mcp.tool()
def export_video(asset_id: str, name: str = "") -> str:
    """Finish an edit: normalise to MP4 (H.264 + AAC, faststart) and return the
    download_url.

    The link is temporary: files sit on the host's ephemeral disk and are deleted after
    the asset TTL, and they vanish on restart or idle sleep. Tell the user to download the
    file in this session, and always show them the warning field that comes back."""
    return _queue("export", lambda job: effects.op_export(store, job.progress_cb, asset_id, name or None))


@mcp.tool()
def recent_jobs(limit: int = 10) -> str:
    """List the most recent jobs with their status, and for failures the ffmpeg exit code,
    stderr tail and a one-line reason. Use this to see what broke after a failed edit."""
    return _j({"jobs": jobs.recent(limit)})


@mcp.tool()
def job_status(job_id: str) -> str:
    """Check a render that did not finish inline. Poll this until status is done
    (then use result.download_url) or error. Progress is real ffmpeg output time, not a
    guess; long renders on a free host can take several minutes and may outlive the
    conversation, in which case use browser_editor for the same clip."""
    job = jobs.get(job_id)
    data = job.to_dict()
    if job.status in ("queued", "running"):
        elapsed = round(time.time() - (job.started or job.created), 1)
        data["seconds_elapsed"] = elapsed
        if job.progress > 0.02 and elapsed > 3:
            remaining = max(0.0, elapsed * (1 - job.progress) / job.progress)
            data["estimated_seconds_left"] = round(remaining, 0)
        data["note"] = (
            "Still rendering. This host has a fraction of one CPU, so a long 1080p edit can take "
            "minutes; keep polling, or call browser_editor to render the same clip on the user's "
            "own machine instead."
        )
        if elapsed > 240:
            data["warning"] = (
                f"This job has been running {elapsed:.0f}s. It may outlive the session; the user "
                "should expect the link to arrive only if it finishes while the chat is open. "
                "browser_editor is the reliable path for clips this heavy."
            )
    return _j(data)


@mcp.tool()
def list_assets() -> str:
    """List the videos and audio currently on the server, newest first."""
    return _j({"count": len(store.list()), "assets": [a.to_dict() for a in store.list()[:40]]})


@mcp.tool()
def delete_asset(asset_id: str) -> str:
    """Delete an asset and its file from the server."""
    return _j({"ok": True, "deleted": store.delete(asset_id), "asset_id": asset_id})


@mcp.tool()
def browser_editor(asset_id: str = "") -> str:
    """Get a link to the in-browser editor. Use this when a server render is too slow
    or the clip is too big for the free server: the same edit runs on the user's own
    machine with WebCodecs and downloads the MP4 from their browser. With an
    asset_id the page preloads that clip."""
    url = f"{config.PUBLIC_BASE_URL}/editor"
    if asset_id:
        try:
            store.get(asset_id)  # answer clearly if it expired
        except ToolError as exc:
            return _j({"ok": False, "reason": str(exc),
                       "browser_editor_url": url})
        url += f"?asset={asset_id}"
    return _j({"browser_editor_url": url,
               "note": "open it in a browser, pick the clip, set the edit, press Render."})


# ---------------------------------------------------------------- imports ---

def _over_cap(info: dict) -> bool:
    """1080p class means the SHORTER side is <= MAX_HEIGHT, so 1080x1920 vertical passes."""
    return min(int(info.get("width") or 0), int(info.get("height") or 0)) > config.MAX_HEIGHT


def _downscale_filter(info: dict) -> str:
    if int(info["width"]) >= int(info["height"]):
        return f"scale=-2:{config.MAX_HEIGHT}:flags=lanczos"
    return f"scale={config.MAX_HEIGHT}:-2:flags=lanczos"


def _import_media(url: str, name: str, kind: str, allow_downscale: bool = False):
    work = media.workdir()
    try:
        path = media.download(url, work / ("source" + Path(url.split("?")[0]).suffix or ".mp4"))
        info = media.probe(path)
        if kind == "video":
            if not info["width"]:
                raise ToolError("that URL is not a video file (no video stream)")
            if info["duration"] > config.MAX_INPUT_SECONDS + 0.5:
                raise ToolError(
                    f"that clip is {info['duration']:.0f}s; this server caps input at "
                    f"{config.MAX_INPUT_SECONDS:.0f}s. Trim it first, or use browser_editor.")
            if _over_cap(info) and not allow_downscale:
                raise ToolError(
                    f"that clip is {info['width']}x{info['height']}; the cap is {config.MAX_HEIGHT}p "
                    "(shorter side). Call again with allow_downscale=true to shrink it, "
                    "or use browser_editor.")
            if _over_cap(info):
                scaled = work / "scaled.mp4"
                media.run_progress(
                    [config.FFMPEG, "-y", "-i", str(path), "-map", "0:v:0", "-map", "0:a?",
                     "-vf", _downscale_filter(info),
                     *media.video_encode_args(), *media.audio_encode_args(),
                     "-movflags", "+faststart", str(scaled)], info["duration"])
                path = scaled
                info = media.probe(path)
        else:
            if not info.get("audio_codec"):
                raise ToolError("that URL has no audio track")
            if info["duration"] > 900:
                raise ToolError("audio longer than 15 minutes is not accepted")
        filename = (name or Path(url.split("?")[0]).stem or "import") + (
            ".m4a" if kind == "audio" else ".mp4")
        return store.add(path, kind=kind, info=info, filename=filename, note=name or "import")
    finally:
        media.cleanup(work)


# ----------------------------------------------------------------- routes ---

def _authorised(request) -> bool:
    if not config.API_KEY:
        return True
    if request.query_params.get("key") == config.API_KEY:
        return True
    return request.headers.get("x-api-key") == config.API_KEY


async def health(request):
    return JSONResponse({
        "ok": True,
        "version": config.VERSION,
        "assets": len(store.list()),
        "disk_mb": round(store.disk_mb(), 1),
        "active_jobs": len(jobs.active()),
    })


async def upload(request):
    if not _authorised(request):
        return JSONResponse({"error": "bad or missing key"}, status_code=401)
    if request.method == "GET":
        return HTMLResponse((config.STATIC_DIR / "upload.html").read_text())
    form = await request.form()
    upload_file = form.get("file")
    if upload_file is None or not getattr(upload_file, "filename", ""):
        return JSONResponse({"error": "send the file in a multipart field named 'file'"}, status_code=400)
    cap = config.MAX_UPLOAD_MB * 1024 * 1024
    work = media.workdir()
    dest = work / (Path(upload_file.filename).name or "upload.bin")
    written = 0
    try:
        with open(dest, "wb") as fh:
            while True:
                chunk = await upload_file.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > cap:
                    raise ToolError(f"file is bigger than the {config.MAX_UPLOAD_MB} MB upload cap")
                fh.write(chunk)
        info = media.probe(dest)
        kind = "video" if info["width"] else ("audio" if info["audio_codec"] else "other")
        if kind == "other":
            raise ToolError("that file has neither a video nor an audio stream")
        if kind == "video" and _over_cap(info):
            scaled = work / "scaled.mp4"
            media.run_progress(
                [config.FFMPEG, "-y", "-i", str(dest), "-map", "0:v:0", "-map", "0:a?",
                 "-vf", _downscale_filter(info),
                 *media.video_encode_args(), *media.audio_encode_args(),
                 "-movflags", "+faststart", str(scaled)], info["duration"])
            dest = scaled
            info = media.probe(dest)
        asset = store.add(dest, kind=kind, info=info, filename=upload_file.filename,
                          note="upload")
        payload = asset.to_dict()
        payload["use_in_chat"] = (
            f'Imported. Now tell the assistant: use asset_id {asset.id} '
            f'({asset.info.get("duration", 0):.1f}s, {asset.info.get("width")}x{asset.info.get("height")}).'
        )
        return JSONResponse(payload)
    except ToolError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    finally:
        media.cleanup(work)


async def files(request):
    asset_id = request.path_params["asset_id"]
    try:
        asset = store.get(asset_id)
    except ToolError:
        return JSONResponse({"error": "not found or expired"}, status_code=404)
    return FileResponse(asset.path, media_type="video/mp4" if asset.kind == "video" else "audio/mp4",
                        filename=asset.filename)


async def editor_page(request):
    return HTMLResponse((config.STATIC_DIR / "editor.html").read_text())


async def upload_page(request):
    return HTMLResponse((config.STATIC_DIR / "upload.html").read_text())


async def landing(request):
    return HTMLResponse((config.STATIC_DIR / "index.html").read_text())


async def editor_js(request):
    return FileResponse(config.STATIC_DIR / "editor.js", media_type="text/javascript")


async def muxer_js(request):
    return FileResponse(config.STATIC_DIR / "mp4-muxer.mjs", media_type="text/javascript")


async def editor_spec(request):
    asset_id = request.path_params["asset_id"]
    try:
        asset = store.get(asset_id)
    except ToolError:
        return JSONResponse({"error": "asset not found or expired"}, status_code=404)
    return JSONResponse({
        "asset_id": asset.id,
        "filename": asset.filename,
        "url": f"{config.PUBLIC_BASE_URL}/files/{asset.id}/{asset.filename}",
        "width": asset.info.get("width"),
        "height": asset.info.get("height"),
        "duration": asset.info.get("duration"),
        "fps": asset.info.get("fps"),
        "has_audio": asset.info.get("has_audio"),
        "fps_default": config.DEFAULT_FPS,
    })


async def assets_api(request):
    return JSONResponse({"assets": [a.to_dict() for a in store.list()[:40]]})


async def cleanup_loop():
    import asyncio
    while True:
        try:
            removed = store.cleanup()
            if removed:
                print(f"[cleanup] removed {removed} expired assets", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[cleanup] {exc}", flush=True)
        await asyncio.sleep(300)


def build_app() -> Starlette:
    import asyncio
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(app):
        # the mounted MCP app's own lifespan is not run by Starlette, so the
        # streamable-HTTP session manager is started here explicitly
        async with mcp._lowlevel_server.session_manager.run():
            task = asyncio.create_task(cleanup_loop())
            try:
                yield
            finally:
                task.cancel()

    mcp_app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=False,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        max_request_body_size=4 * 1024 * 1024,
    )
    routes = [
        Route("/", landing),
        Route("/health", health),
        Route("/upload", upload, methods=["GET", "POST"]),
        Route("/editor", editor_page),
        Route("/editor.js", editor_js),
        Route("/mp4-muxer.mjs", muxer_js),
        Route("/editor/spec/{asset_id}", editor_spec),
        Route("/api/assets", assets_api),
        Route("/files/{asset_id}/{name}", files),
        Mount("/", app=mcp_app),
    ]
    app = Starlette(routes=routes, lifespan=lifespan)
    return app


app = build_app()
