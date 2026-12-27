"""Live test against the deployed free instance: upload, trim, caption, text, export.

  python tests/live_test.py https://video-edit-mcp.onrender.com /tmp/live-clip.mp4 /tmp/out/live.mp4
"""
import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

import httpx2 as httpx
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

BASE = sys.argv[1].rstrip("/")
SRC = Path(sys.argv[2])
DEST = Path(sys.argv[3])


async def call(session, tool, args, label):
    started = time.time()
    result = await session.call_tool(tool, args)
    text = "\n".join(c.text for c in result.content if getattr(c, "text", None))
    if result.is_error:
        raise RuntimeError(f"{label}: {text[:600]}")
    data = json.loads(text)
    polls = 0
    while data.get("job_id") and not data.get("ok"):
        polls += 1
        await asyncio.sleep(4)
        status = await session.call_tool("job_status", {"job_id": data["job_id"]})
        payload = json.loads("\n".join(c.text for c in status.content if getattr(c, "text", None)))
        print(f"    poll {polls}: {payload.get('status')} {payload.get('progress')} "
              f"elapsed={payload.get('seconds_elapsed')}s left={payload.get('estimated_seconds_left')}")
        if payload.get("status") == "error":
            raise RuntimeError(f"{label}: {payload.get('error')}")
        if payload.get("status") == "done":
            data = {"ok": True, **(payload.get("result") or {})}
            break
    print(f"  {label:<22} {time.time() - started:6.1f}s  -> {data.get('asset_id')}")
    return data


async def main():
    print(f"uploading {SRC.name} to {BASE}")
    with httpx.Client(timeout=180) as client:
        with open(SRC, "rb") as fh:
            resp = client.post(f"{BASE}/upload", files={"file": (SRC.name, fh, "video/mp4")})
    resp.raise_for_status()
    up = resp.json()
    print(f"  asset {up['asset_id']} {up['width']}x{up['height']} {up['seconds']}s")

    async with streamable_http_client(f"{BASE}/mcp") as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            print(f"  mcp: {init.server_info.name} v{init.server_info.version} "
                  f"protocol {init.protocol_version}")
            tools = await session.list_tools()
            print(f"  tools: {len(tools.tools)}")
            info = await call(session, "server_info", {}, "server_info")
            print(f"  server says: ttl={info.get('asset_ttl_minutes')}min "
                  f"inline_wait={info.get('max_input_seconds')}s max input")
            trimmed = await call(session, "trim_video",
                                 {"asset_id": up["asset_id"], "start": 0, "end": 5}, "trim 0-5s")
            capped = await call(session, "add_captions",
                                {"asset_id": trimmed["asset_id"],
                                 "lines": [{"start": 0.3, "end": 2.4, "text": "Live on the free plan"},
                                           {"start": 2.6, "end": 4.8, "text": "Trim, caption, text, export"}],
                                 "style": {"size": 30, "position": "bottom"}}, "captions x2")
            texted = await call(session, "add_text",
                                {"asset_id": capped["asset_id"], "text": "LIVE TEST",
                                 "start": 0.5, "end": 4.5, "position": "top",
                                 "style": {"size": 40, "color": "#FFE000"},
                                 "animation": "pop"}, "text overlay")
            final = await call(session, "export_video",
                               {"asset_id": texted["asset_id"], "name": "live-test"}, "export")
    print(f"  download: {final['download_url']}")
    print(f"  warning: {final.get('warning', '')[:160]}")
    with httpx.Client(timeout=300, follow_redirects=True) as client:
        with client.stream("GET", final["download_url"]) as resp:
            resp.raise_for_status()
            DEST.parent.mkdir(parents=True, exist_ok=True)
            with open(DEST, "wb") as fh:
                for chunk in resp.iter_bytes(65536):
                    fh.write(chunk)
    probe = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json",
                            "-show_format", "-show_streams", str(DEST)],
                           capture_output=True, text=True).stdout
    data = json.loads(probe)
    streams = data.get("streams", [])
    video = next((s for s in streams if s["codec_type"] == "video"), {})
    audio = next((s for s in streams if s["codec_type"] == "audio"), {})
    decode = subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", str(DEST), "-f", "null", "-"],
                            capture_output=True, text=True)
    print(f"  saved {DEST} {Path(DEST).stat().st_size / 1e6:.2f} MB")
    print(f"  probe: {data['format']['duration']}s {video.get('width')}x{video.get('height')} "
          f"{video.get('codec_name')}+{audio.get('codec_name')}")
    print(f"  decode clean: {decode.returncode == 0 and not decode.stderr.strip()}")


asyncio.run(main())
