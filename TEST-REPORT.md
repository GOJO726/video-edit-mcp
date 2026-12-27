# Test report — video-edit-mcp

Everything below was run on this machine (1 vCPU, 2 GB RAM, ffmpeg 8.1.3) against the
server started with `uvicorn server:app`, driven through the **real MCP Streamable-HTTP
endpoint** with the official `mcp` Python client — the same protocol ChatGPT and Claude use.
Fixtures: `clipA` 1080x1920 30 fps 40 s, `clipB` 1920x1080 30 fps 20 s, `music.m4a` 60 s.

Peak memory is the summed RSS of the server process **and its ffmpeg children**, sampled
every 50 ms during the whole run.

## Scenario 1 — 30 s vertical clip, 9 captions, ducked music bed

| Step | Tool | Wall time | Peak RSS |
| --- | --- | --- | --- |
| trim 0–30 s | `trim_video` | 15.9 s | 274 MB |
| 9 caption cues burned | `add_captions` | 14.8 s | 300 MB |
| music mix + duck | `add_audio` | 0.8 s | 300 MB |
| export | `export_video` | 0.1 s | 300 MB |

Output `s1-captions-music.mp4`: **30.000 s, 1080x1920, 30/1 fps, h264 + aac, 14.3 MB**.
Full decode with `-xerror`: clean, no corrupt frames. Frame at t=8.0 shows the caption
"Trim, caption, music bed, ducked." burned at the bottom, white with a black outline.

## Scenario 2 — join 6 s 9:16 clip + 6 s 16:9 clip, 1 s crossfade

| Step | Tool | Wall time | Peak RSS |
| --- | --- | --- | --- |
| trim A 2–8 | `trim_video` | 3.4 s | 300 MB |
| trim B 1–7 | `trim_video` | 1.5 s | 300 MB |
| crossfade join | `join_videos` | 7.1 s | **472 MB** |
| export | `export_video` | 0.1 s | 472 MB |

Output `s2-crossfade.mp4`: **11.03 s** (expected 11.0), 1080x1920, h264 + aac.
The frame at t=5.5 shows both clips blended at ~50 % with both timecodes legible — a real
crossfade, not a hard cut. The 16:9 clip is padded into the 9:16 frame, as designed.

`join_videos` is the memory high-water mark: two decoded streams plus `xfade` frame queues.
472 MB on this box means the free 512 MB plan is the real ceiling, which is why the job
queue runs one render at a time and why `MAX_HEIGHT` defaults to 1080.

## Scenario 3 — trim + pop text overlay

| Step | Tool | Wall time |
| --- | --- | --- |
| trim 0–8 s | `trim_video` | 2.0 s |
| pop text 1–6 s | `add_text` | 3.8 s |
| export | `export_video` | 0.1 s |

Output verified: 8.0 s, 1920x1080, text "MADE WITH CODE" in yellow with a black outline,
scaling in from 72 % over the first 280 ms, gone by 6 s.

## Extra coverage

| Tool | Wall time | Result |
| --- | --- | --- |
| `set_framing` 9:16 pad | 2.5 s | 1080x1920, bars preserved |
| `change_speed` 2x | 3.1 s | 8 s clip → 4.0 s output, pitch preserved |
| `color_grade` | 2.0 s | eq filter applied, audio copied |
| `split_video` at 3.5 s | 2.3 s | two assets, 3.5 s + 4.5 s |
| `ken_burns` 1.0→1.4 + pan | 6.7 s | 8 s clip, smooth zoom to top-left |

## Browser fallback (WebCodecs)

Driven with headless Google Chrome via puppeteer-core: open `/editor`, upload `clipB.mp4`,
trim 0–6 s, frame 9:16, 30 fps, two caption cues, a pop text overlay, music at 0.25 with a
1 s fade out, press **Render MP4**.

- **180 frames rendered in 31.6 s**, MP4 assembled in the tab and downloaded from a blob URL.
- Output `browser-render.mp4`: **6.000 s, 1080x1920, 30 fps, h264 + aac (2 ch), 1.04 MB**,
  decodes clean. Frame check shows the cropped 9:16 frame, the pop text and the caption.
- Nothing was uploaded: the page read the file from the local file input.

## Limits exercised

- Upload of a 26 MB 1080x1920 clip: accepted as 1080x1920 (the cap is on the shorter side,
  so vertical 1080p passes; a 4K file is downscaled or refused with a clear message).
- Over-long input: refused with the cap in the message and `allow_downscale` / `browser_editor`
  named as the way out (checked with `MAX_INPUT_SECONDS` lowered in a second instance).
- Heavy renders: any tool that does not finish inside `INLINE_WAIT_SECONDS` returns
  `job_id` + `progress`, and `job_status` reports `done` with the finished asset.

## Caveat on these numbers

This box has a full CPU core. Render's free plan gives a fraction of one, so expect server
renders there to be several times slower — a 30 s 1080p export can take minutes. That is
what `job_status` and the browser editor are for.

---

# Deployed instance (Render free plan, Singapore)

Live: https://video-edit-mcp.onrender.com — service `srv-dcocgovb9u1s73eg9qqg`, Docker, Free
instance (0.1 CPU, 512 MB), health check `/health`, repo `GOJO726/video-edit-mcp`.

Measured on the deployed instance, 2026-12-27, real MCP client against the live `/mcp`:

| Step | Tool | Wall time |
| --- | --- | --- |
| upload 540x960 8 s clip | `POST /upload` | 12 s |
| trim 0–5 s | `trim_video` | 13.0 s |
| 2 caption cues | `add_captions` | 12.5 s |
| pop text overlay | `add_text` | 16.8 s |
| export | `export_video` | 1.7 s |

Downloaded result: 0.52 MB, **5.000 s, 540x960, h264 + aac**, full decode clean. The export
response carried the expiry warning.

Two findings from the deployed box that changed the code:

1. **Inline waiting had to drop.** With `INLINE_WAIT_SECONDS=40` a call could outlive the
   connection and the client saw the SSE stream end without a response. The service now runs
   with `INLINE_WAIT_SECONDS=8`: every edit returns `job_id` fast and `job_status` reports
   real progress plus an ETA. Polling `trim` and `captions` each finished on the first poll.
2. **Pop text as a six-still ladder killed the container.** The first pop implementation
   overlaid six pre-scaled stills; on the 512 MB instance that crashed the service (502 for
   about a minute). It is now a single-input overlay: a short rise plus a quick alpha fade,
   which every animation path uses. Verified locally for pop, slide and fade, and live for
   pop.

Also confirmed on the deployed instance: the disk is wiped by a redeploy (asset count went
back to 0), which is why every export response carries the expiry warning.
