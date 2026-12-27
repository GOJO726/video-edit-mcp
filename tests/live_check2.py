"""Live checks on the deployed instance: add_text on a 1080x1920 clip, one-pass
edit_clip vs the step-by-step path, and a forced ffmpeg failure to prove the error
detail comes back through job_status.

  python tests/live_check2.py https://video-edit-mcp.onrender.com /tmp/clip165.mp4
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
OUT = Path("/tmp/out")


async def call(session, tool, args, label, expect_error=False):
    started = time.time()
    result = await session.call_tool(tool, args)
    text = "\n".join(c.text for c in result.content if getattr(c, "text", None))
    data = json.loads(text) if text.strip().startswith("{") else {"raw": text}
    while data.get("job_id") and data.get("status") != "error" and not data.get("ok"):
        await asyncio.sleep(4)
        st = await session.call_tool("job_status", {"job_id": data["job_id"]})
        payload = json.loads("\n".join(c.text for c in st.content if getattr(c, "text", None)))
        if payload.get("status") == "done":
            data = {"ok": True, **(payload.get("result") or {})}
            break
        if payload.get("status") == "error":
            data = {"ok": False, **payload}
            break
    elapsed = round(time.time() - started, 1)
    flag = "ok" if data.get("ok") else "FAILED"
    print(f"  {label:<34} {elapsed:6.1f}s  {flag}")
    if not data.get("ok") or expect_error:
        print(f"     reason: {data.get('reason')}")
        if data.get("stderr_tail"):
            print(f"     stderr: {str(data['stderr_tail'])[:220]}")
        if data.get("exit_code") is not None:
            print(f"     exit: {data['exit_code']}")
    return {**data, "_seconds": elapsed}


async def main():
    print(f"uploading {SRC.name} ({SRC.stat().st_size/1e6:.1f} MB)")
    with httpx.Client(timeout=300) as client:
        with open(SRC, "rb") as fh:
            resp = client.post(f"{BASE}/upload", files={"file": (SRC.name, fh, "video/mp4")})
    resp.raise_for_status()
    up = resp.json()
    print(f"  asset {up['asset_id']} {up['width']}x{up['height']} {up['seconds']}s")
    report = {"upload": up}

    async with streamable_http_client(f"{BASE}/mcp") as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            listed = await session.list_tools()
            print(f"  tools: {len(listed.tools)} ({'edit_clip' in [t.name for t in listed.tools] and 'edit_clip present' or 'edit_clip MISSING'})")

            # 1. the call that failed for him: text overlay on a 1080x1920 clip
            print("\n1. add_text on 1080x1920 (his failing case)")
            txt = await call(session, "add_text",
                             {"asset_id": up["asset_id"], "text": "ASAD DRIVES",
                              "start": 1, "end": 5, "position": "bottom",
                              "style": {"size": 64, "color": "#FFE000"}, "animation": "pop"},
                             "add_text pop 1080x1920")
            report["add_text"] = txt
            if txt.get("ok"):
                with httpx.Client(timeout=300, follow_redirects=True) as client:
                    r = client.get(txt["download_url"])
                    (OUT / "live-text.mp4").write_bytes(r.content)
                probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                                        "format=duration:stream=width,height,codec_name",
                                        "-of", "default=nw=1", str(OUT / "live-text.mp4")],
                                       capture_output=True, text=True).stdout
                print("     downloaded:", " ".join(probe.split()))

            # 2. one-pass vs step-by-step on the same window
            print("\n2. one pass vs four passes, trim 2-8 s, 9:16, grade, text")
            one = await call(session, "edit_clip",
                             {"asset_id": up["asset_id"], "start": 2, "end": 8,
                              "framing": "9:16", "brightness": 0.04, "contrast": 1.12,
                              "saturation": 1.2, "text": "ONE PASS", "text_start": 0.5,
                              "text_end": 4.5, "text_position": "bottom",
                              "text_style": {"size": 56}, "text_animation": "pop"},
                             "edit_clip (1 pass)")
            report["one_pass"] = one
            t0 = time.time()
            t = await call(session, "trim_video",
                           {"asset_id": up["asset_id"], "start": 2, "end": 8}, "  step trim")
            f = await call(session, "set_framing",
                           {"asset_id": t["asset_id"], "aspect": "9:16", "mode": "crop"},
                           "  step framing")
            g = await call(session, "color_grade",
                           {"asset_id": f["asset_id"], "brightness": 0.04, "contrast": 1.12,
                            "saturation": 1.2}, "  step grade")
            x = await call(session, "add_text",
                           {"asset_id": g["asset_id"], "text": "FOUR PASSES", "start": 0.5,
                            "end": 4.5, "position": "bottom", "style": {"size": 56},
                            "animation": "pop"}, "  step text")
            multi = round(time.time() - t0, 1)
            report["multi_pass"] = {"seconds": multi, "final": x.get("asset_id")}
            print(f"     four passes total {multi}s vs one pass {one['_seconds']}s "
                  f"({multi / max(one['_seconds'], 0.1):.2f}x)")
            if x.get("ok"):
                with httpx.Client(timeout=300, follow_redirects=True) as client:
                    r = client.get(x["download_url"])
                    (OUT / "live-fourpass.mp4").write_bytes(r.content)
            if one.get("ok"):
                with httpx.Client(timeout=300, follow_redirects=True) as client:
                    r = client.get(one["download_url"])
                    (OUT / "live-onepass.mp4").write_bytes(r.content)

            # 3. force a real ffmpeg failure and read the detail back
            print("\n3. forced failure (bad LUT) and the detail job_status returns")
            bad = await call(session, "color_grade",
                             {"asset_id": up["asset_id"], "lut": "https://example.com/nope.cube"},
                             "grade with bad LUT", expect_error=True)
            report["forced_failure"] = bad
            jobs = await session.call_tool("recent_jobs", {"limit": 3})
            print("     recent_jobs:", "\n".join(c.text for c in jobs.content
                                                 if getattr(c, "text", None))[:400])

    for name in ("live-onepass.mp4", "live-fourpass.mp4", "live-text.mp4"):
        p = OUT / name
        if p.exists():
            probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                                    "format=duration:stream=width,height,codec_name",
                                    "-of", "default=nw=1", str(p)],
                                   capture_output=True, text=True).stdout
            dec = subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", str(p),
                                  "-f", "null", "-"], capture_output=True, text=True)
            print(f"  {name}: {' '.join(probe.split())} decode_clean={dec.returncode == 0 and not dec.stderr.strip()}")
    Path("/tmp/live2.json").write_text(json.dumps(report, indent=2, default=str))


asyncio.run(main())
