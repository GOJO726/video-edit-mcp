"""End-to-end test: upload, edit, render and verify, all through the MCP protocol.

  python tests/run_scenarios.py http://127.0.0.1:8765 /tmp/media /tmp/out

Measures peak RSS of the server process tree and wall time for every step.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx2 as httpx
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765"
MEDIA = Path(sys.argv[2] if len(sys.argv) > 2 else "/tmp/media")
OUT = Path(sys.argv[3] if len(sys.argv) > 3 else "/tmp/out")
OUT.mkdir(parents=True, exist_ok=True)
SERVER_PID = int(Path("/tmp/server.pid").read_text().strip()) if Path("/tmp/server.pid").exists() else 0


# ------------------------------------------------------------ rss monitor ---
class RssMonitor(threading.Thread):
    def __init__(self, root_pid: int) -> None:
        super().__init__(daemon=True)
        self.root = root_pid
        self.peak = 0
        self.samples = 0
        self._stop_flag = threading.Event()

    @staticmethod
    def _rss_kb(pid: int) -> int:
        try:
            with open(f"/proc/{pid}/status") as fh:
                for line in fh:
                    if line.startswith("VmRSS:"):
                        return int(line.split()[1])
        except OSError:
            pass
        return 0

    @staticmethod
    def _children(pid: int) -> list[int]:
        kids = []
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            try:
                with open(f"/proc/{entry}/stat") as fh:
                    parts = fh.read().split()
                if int(parts[3]) == pid:
                    kids.append(int(entry))
            except (OSError, IndexError, ValueError):
                continue
        return kids

    def total(self) -> int:
        total, queue = 0, [self.root]
        seen = set()
        while queue:
            pid = queue.pop()
            if pid in seen:
                continue
            seen.add(pid)
            total += self._rss_kb(pid)
            queue.extend(self._children(pid))
        return total

    def run(self) -> None:
        while not self._stop_flag.is_set():
            self.peak = max(self.peak, self.total())
            self.samples += 1
            time.sleep(0.05)

    def stop(self) -> float:
        self._stop_flag.set()
        self.join(timeout=1)
        return self.peak / 1024.0


MONITOR = RssMonitor(SERVER_PID) if SERVER_PID else None
if MONITOR:
    MONITOR.start()
PEAK_BY_STEP: dict[str, float] = {}


def peak_now() -> float:
    return (MONITOR.peak / 1024.0) if MONITOR else 0.0


# --------------------------------------------------------------- helpers ---
def upload(path: Path) -> dict:
    with httpx.Client(timeout=120) as client:
        with open(path, "rb") as fh:
            resp = client.post(f"{BASE}/upload", files={"file": (path.name, fh, "video/mp4")})
    resp.raise_for_status()
    return resp.json()


async def call(session: ClientSession, tool: str, args: dict, label: str = "") -> dict:
    label = label or tool
    start = time.time()
    before_peak = peak_now()
    result = await session.call_tool(tool, args)
    text = "\n".join(c.text for c in result.content if getattr(c, "text", None))
    if result.is_error:
        raise RuntimeError(f"{label}: {text}")
    data = json.loads(text) if text.strip().startswith("{") else {"raw": text}
    while data.get("job_id") and not data.get("ok"):
        await asyncio.sleep(1.0)
        status = await session.call_tool("job_status", {"job_id": data["job_id"]})
        payload = json.loads("\n".join(c.text for c in status.content if getattr(c, "text", None)))
        if status.is_error:
            raise RuntimeError(f"{label}: job failed: {payload}")
        if payload.get("status") == "error":
            raise RuntimeError(f"{label}: job failed: {payload.get('error')}")
        if payload.get("status") == "done":
            data = {"ok": True, **(payload.get("result") or {})}
            break
    elapsed = time.time() - start
    PEAK_BY_STEP[label] = round(max(peak_now() - before_peak, 0.0) + before_peak, 1)
    print(f"  {label:<28} {elapsed:6.1f}s  peak {peak_now():6.1f} MB")
    return {**data, "_seconds": round(elapsed, 2), "_peak_mb": round(peak_now(), 1)}


def download(url: str, name: str) -> Path:
    target = OUT / name
    with httpx.Client(timeout=300, follow_redirects=True) as client:
        with client.stream("GET", url) as resp:
            resp.raise_for_status()
            with open(target, "wb") as fh:
                for chunk in resp.iter_bytes(65536):
                    fh.write(chunk)
    return target


def probe(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True).stdout
    data = json.loads(out or "{}")
    streams = data.get("streams", [])
    video = next((s for s in streams if s["codec_type"] == "video"), {})
    audio = next((s for s in streams if s["codec_type"] == "audio"), {})
    return {
        "seconds": round(float(data.get("format", {}).get("duration", 0)), 2),
        "width": video.get("width"),
        "height": video.get("height"),
        "fps": video.get("r_frame_rate"),
        "vcodec": video.get("codec_name"),
        "acodec": audio.get("codec_name"),
        "has_audio": bool(audio),
        "size_mb": round(int(data.get("format", {}).get("size", 0)) / 1e6, 2),
    }


def decode_ok(path: Path) -> tuple[bool, str]:
    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-xerror", "-i", str(path), "-f", "null", "-"],
        capture_output=True, text=True)
    err = (proc.stderr or "").strip().splitlines()
    return proc.returncode == 0 and not err, " | ".join(err[:3])


def frame(path: Path, at: float, name: str) -> Path:
    target = OUT / name
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{at:.2f}", "-i", str(path),
                    "-frames:v", "1", "-q:v", "2", str(target)], check=True)
    return target


# ------------------------------------------------------------- scenarios ---
S1_CAPTIONS = [
    (0.4, 3.2, "This whole edit came from a chat window."),
    (3.4, 6.6, "No timeline. No mouse. Just code."),
    (6.8, 10.2, "Trim, caption, music bed, ducked."),
    (10.4, 13.8, "Every step returns a new asset id."),
    (14.0, 17.4, "The music sits 16 dB under the voice."),
    (17.6, 21.0, "Captions are burned with libass."),
    (21.2, 24.6, "Nine by sixteen, 1080 by 1920."),
    (24.8, 27.6, "Rendered on a free 512 MB box."),
    (27.8, 30.0, "Then exported as H.264 + AAC."),
]


async def main() -> int:
    report: dict = {"base": BASE, "steps": {}, "outputs": {}, "errors": []}
    print(f"uploading test media to {BASE}")
    media_a = upload(MEDIA / "clipA.mp4")
    media_b = upload(MEDIA / "clipB.mp4")
    music = upload(MEDIA / "music.m4a")
    print(f"  clipA {media_a['asset_id']} {media_a['width']}x{media_a['height']} {media_a['seconds']}s")
    print(f"  clipB {media_b['asset_id']} {media_b['width']}x{media_b['height']} {media_b['seconds']}s")
    print(f"  music {music['asset_id']} {music['seconds']}s")
    report["inputs"] = {"clipA": media_a, "clipB": media_b, "music": music}

    async with streamable_http_client(f"{BASE}/mcp") as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            # ---- S1: 30s vertical clip, captions, music with ducking ----------
            print("\nS1  30s 1080x1920 + captions + ducked music")
            s1_trim = await call(session, "trim_video",
                                 {"asset_id": media_a["asset_id"], "start": 0, "end": 30,
                                  "note": "s1-trim"}, "S1 trim 0-30")
            s1_cap = await call(session, "add_captions",
                                {"asset_id": s1_trim["asset_id"],
                                 "lines": [{"start": a, "end": b, "text": t} for a, b, t in S1_CAPTIONS],
                                 "style": {"size": 52, "position": "bottom", "outline": 3,
                                           "color": "#FFFFFF", "outline_color": "#000000"}},
                                "S1 captions x9")
            s1_audio = await call(session, "add_audio",
                                  {"asset_id": s1_cap["asset_id"], "audio": music["asset_id"],
                                   "mode": "mix", "music_db": -16, "duck": True}, "S1 music + duck")
            s1_final = await call(session, "export_video",
                                  {"asset_id": s1_audio["asset_id"], "name": "s1-captions-music"},
                                  "S1 export")
            report["steps"]["s1"] = {"trim": s1_trim, "captions": s1_cap,
                                     "audio": s1_audio, "export": s1_final}
            path = download(s1_final["download_url"], "s1-captions-music.mp4")
            report["outputs"]["s1"] = {**probe(path), "decode_ok": decode_ok(path)[0],
                                       "frames": []}
            for at in (1.5, 8.0, 26.0):
                f = frame(path, at, f"s1-frame-{at}.jpg")
                report["outputs"]["s1"]["frames"].append(str(f))

            # ---- S2: join two clips with a crossfade --------------------------
            print("\nS2  join 6s vertical + 6s horizontal, 1s crossfade")
            a6 = await call(session, "trim_video",
                            {"asset_id": media_a["asset_id"], "start": 2, "end": 8, "note": "s2-a"},
                            "S2 trim A 2-8")
            b6 = await call(session, "trim_video",
                            {"asset_id": media_b["asset_id"], "start": 1, "end": 7, "note": "s2-b"},
                            "S2 trim B 1-7")
            joined = await call(session, "join_videos",
                                {"asset_ids": [a6["asset_id"], b6["asset_id"]],
                                 "transition": "crossfade", "transition_seconds": 1.0,
                                 "note": "s2-join"}, "S2 join crossfade")
            s2_final = await call(session, "export_video",
                                  {"asset_id": joined["asset_id"], "name": "s2-crossfade"}, "S2 export")
            report["steps"]["s2"] = {"a": a6, "b": b6, "join": joined, "export": s2_final}
            path2 = download(s2_final["download_url"], "s2-crossfade.mp4")
            report["outputs"]["s2"] = {**probe(path2), "decode_ok": decode_ok(path2)[0],
                                       "expected_seconds": 11.0, "frames": []}
            for at in (3.0, 5.5, 6.0, 9.0):
                f = frame(path2, at, f"s2-frame-{at}.jpg")
                report["outputs"]["s2"]["frames"].append(str(f))

            # ---- S3: trim + pop text overlay ---------------------------------
            print("\nS3  trim 8s horizontal + pop text overlay")
            t8 = await call(session, "trim_video",
                            {"asset_id": media_b["asset_id"], "start": 0, "end": 8, "note": "s3-trim"},
                            "S3 trim 0-8")
            txt = await call(session, "add_text",
                             {"asset_id": t8["asset_id"], "text": "MADE WITH CODE",
                              "start": 1.0, "end": 6.0, "position": "bottom",
                              "style": {"size": 96, "color": "#FFE000", "outline": 6},
                              "animation": "pop"}, "S3 pop text")
            s3_final = await call(session, "export_video",
                                  {"asset_id": txt["asset_id"], "name": "s3-text"}, "S3 export")
            report["steps"]["s3"] = {"trim": t8, "text": txt, "export": s3_final}
            path3 = download(s3_final["download_url"], "s3-text.mp4")
            report["outputs"]["s3"] = {**probe(path3), "decode_ok": decode_ok(path3)[0], "frames": []}
            for at in (0.5, 1.15, 4.0, 7.5):
                f = frame(path3, at, f"s3-frame-{at}.jpg")
                report["outputs"]["s3"]["frames"].append(str(f))

            # ---- extra coverage: framing, speed, grade, split, ken burns ------
            print("\nX  framing / speed / grade / split / ken burns")
            framed = await call(session, "set_framing",
                                {"asset_id": media_b["asset_id"], "aspect": "9:16", "mode": "pad"},
                                "X framing pad 9:16")
            report["steps"]["framing"] = framed
            sped = await call(session, "change_speed",
                              {"asset_id": t8["asset_id"], "factor": 2.0}, "X speed 2x")
            report["steps"]["speed"] = sped
            graded = await call(session, "color_grade",
                                {"asset_id": t8["asset_id"], "brightness": 0.04,
                                 "contrast": 1.12, "saturation": 1.25}, "X grade")
            report["steps"]["grade"] = graded
            split = await call(session, "split_video",
                               {"asset_id": t8["asset_id"], "at": 3.5}, "X split at 3.5")
            report["steps"]["split"] = split
            kb = await call(session, "ken_burns",
                            {"asset_id": t8["asset_id"], "zoom_from": 1.0, "zoom_to": 1.4,
                             "pan_from": "center", "pan_to": "top-left"}, "X ken burns")
            report["steps"]["kenburns"] = kb

    if MONITOR:
        report["peak_rss_mb"] = round(MONITOR.stop(), 1)
    report["peak_by_step_mb"] = PEAK_BY_STEP
    Path("/tmp/test-report.json").write_text(json.dumps(report, indent=2, default=str))
    print(f"\npeak RSS for the whole run: {report.get('peak_rss_mb')} MB")
    print(f"report: /tmp/test-report.json")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
