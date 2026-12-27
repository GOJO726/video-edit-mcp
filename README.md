# video-edit-mcp

Edit video from ChatGPT or Claude, by code. One Streamable-HTTP MCP server: import a clip,
trim it, caption it, duck music under the voice, reframe to 9:16, export an MP4 with a
download link. No account for the person using it.

Runs on a free 512 MB host (Render free plan) because no media ever enters Python memory:
every operation is an ffmpeg subprocess reading and writing files on disk, one job at a time.

---

## What it exposes

| Tool | What it does |
| --- | --- |
| `server_info` | limits, storage use, queue, upload link |
| `import_video` | import from https URL, report duration / resolution / fps / audio |
| `import_audio` | import a music bed or voiceover from a URL |
| `video_info` | probe an asset or a URL without importing |
| `edit_clip` | trim + framing + grade + Ken Burns + text + captions in **one** ffmpeg pass |
| `trim_video` | cut to a window (`start`, `end`) |
| `split_video` | cut into two clips at a time |
| `join_videos` | join clips with cut, crossfade, dip to black/white, wipe, slide |
| `set_framing` | 9:16 / 16:9 / 1:1 / 4:5 / WxH, crop, pad or fit |
| `add_captions` | burn captions from SRT or timed lines (size, colour, outline, position, box) |
| `add_text` | text overlay with fade, slide or pop animation |
| `ken_burns` | zoom and pan across a clip |
| `add_audio` | music bed, replace or mix, ducked under the voice, fades |
| `change_speed` | 0.1x–10x, pitch preserved or not |
| `color_grade` | brightness, contrast, saturation, gamma, `.cube` LUT |
| `export_video` | normalise to MP4 (H.264 + AAC, faststart), return a download link |
| `job_status` | poll a render that did not finish inline; failures carry the ffmpeg exit code, stderr tail and a plain reason |
| `recent_jobs` | the last few jobs with the same failure detail |
| `list_assets`, `delete_asset` | housekeeping |
| `browser_editor` | link to the WebCodecs page for a client-side render |

Every edit returns a new `asset_id` plus a `download_url`. Chain them: the output of one
tool is the input of the next.

---

## Live instance

https://video-edit-mcp.onrender.com — Render free plan, Singapore, Docker.
Health: `/health` · MCP: `/mcp` · Upload: `/upload` · Browser editor: `/editor`.

Free-plan behaviour that shapes the tool contract: the disk is ephemeral (files vanish on
redeploy, restart or after the TTL), the CPU share is 0.1 core (renders take seconds to
minutes), and an idle service takes about a minute to wake. So: upload, edit, export and
download in one sitting; every export response carries an expiry warning; and each edit
returns `job_id` immediately so a slow render never hangs the chat.

## Connect it

Use `https://<your-host>` in both places (the live URL above).

### ChatGPT

1. Settings → **Connectors** → **Advanced** → **Developer mode** (needed for custom connectors).
2. **Create** a custom connector.
3. Name: `Video Edit`. MCP server URL: `https://<your-host>/mcp`.
4. Authentication: **No authentication**.
5. In a chat, enable the connector from the tools menu, then ask it to call `server_info`
   to confirm the link works. If the tool list looks stale after a redeploy, use
   "Refresh tools" on the connector.

### Claude

1. Settings → **Connectors** → **Add custom connector**.
2. Name: `Video Edit`. Remote MCP server URL: `https://<your-host>/mcp`.
3. Leave OAuth/client ID fields empty (the server runs with no auth).
4. In a conversation, enable the connector, then call `server_info`.

### Optional shared key

Set `API_KEY=<something long>` on the host. Then connect with
`https://<your-host>/mcp?key=<something long>` in both clients, and the upload page as
`https://<your-host>/upload?key=<something long>`. Without it, anyone with the URL can use
the server's free capacity.

---

## A local file on the user's machine

MCP tools cannot carry a 100 MB upload, so the server also serves a plain upload page:

- `https://<your-host>/upload` — drag a file in, it returns an `asset_id` and a line to
  paste back into the chat ("use asset_id v_ab12cd34ef56 …").
- The assistant can then run every edit tool on that asset.

---

## Browser fallback (WebCodecs)

`https://<your-host>/editor` is a standalone editor that renders on the user's own machine:
pick one or more files, trim, crossfade, captions, a text overlay, music, framing, speed,
then **Render MP4** — the file is produced in the tab and downloaded from a blob URL.
Nothing is uploaded. `browser_editor` returns this link with an asset preloaded
(`/editor?asset=<id>`), which is the answer when a server render is too slow or the clip is
too big for the free box.

What the browser page does and does not do: it covers trim, join with crossfade, captions,
text overlay (fade / slide / pop), 9:16 / 16:9 / 1:1 framing, speed, music with fades, and
H.264 + AAC output. It does not do dip-to-black, wipes, LUTs, Ken Burns, or ducking under a
voice (the music level is a fixed gain). Those stay server-side.

---

## Deploy on Render (free)

The repo has `Dockerfile` and `render.yaml`.

1. Push this folder to a GitHub repo.
2. Render → **New** → **Web Service** → connect the repo → Render reads `render.yaml`
   (Docker runtime, free plan, health check `/health`).
3. Deploy. First boot takes a few minutes (ffmpeg + Python image).
4. Open `https://<your-host>/health` — expect `{"ok":true,...}`.
5. Add the connector in ChatGPT and Claude as above.

Free-plan behaviour to expect: the service sleeps after ~15 minutes idle (the first request
after that takes ~30–50 s), disk is ephemeral (files vanish on redeploy or restart), and the
CPU share is small — a 30 s 1080p render takes minutes, not seconds. The job queue exists
for exactly that: a tool call returns `job_id` and the model polls `job_status`.

### Environment variables

| Variable | Default | Meaning |
| --- | --- | --- |
| `DATA_DIR` | `/tmp/video-edit` | asset store and temp dir |
| `MAX_INPUT_SECONDS` | `180` | longest single input clip |
| `MAX_HEIGHT` | `1080` | cap on the **shorter** side, so 1080x1920 passes |
| `MAX_UPLOAD_MB` / `MAX_DOWNLOAD_MB` | `200` / `150` | transfer caps |
| `MAX_DISK_MB` | `3072` | asset-store budget before old files are dropped |
| `ASSET_TTL_MINUTES` | `120` | per-asset lifetime |
| `INLINE_WAIT_SECONDS` | `40` | how long a tool call blocks before returning a job id |
| `X264_PRESET` / `X264_CRF` | `veryfast` / `24` | encoder settings |
| `FFMPEG_THREADS` | `1` | keeps ffmpeg inside a 512 MB container |
| `API_KEY` | empty | optional shared key (`?key=`) |
| `PUBLIC_BASE_URL` | Render's URL | used to build download links |
| `ALLOW_PRIVATE_HOSTS` | unset | local testing only: allow importing from localhost |

---

## Run it locally

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
# ffmpeg must be on PATH (or set FFMPEG / FFPROBE)
PUBLIC_BASE_URL=http://127.0.0.1:8000 uvicorn server:app --port 8000
```

- `http://127.0.0.1:8000/health`
- `http://127.0.0.1:8000/editor`
- MCP endpoint: `http://127.0.0.1:8000/mcp`

Tests (need ffmpeg + ffprobe):

```bash
tests/make_media.sh /tmp/media                      # 9:16, 16:9 and music fixtures
python tests/mcp_client.py http://127.0.0.1:8000/mcp list
python tests/run_scenarios.py http://127.0.0.1:8000 /tmp/media /tmp/out
```

`run_scenarios.py` drives the real MCP endpoint, uploads fixtures, runs the edits, samples
the server process tree's RSS every 50 ms, downloads the results and probes them.

---

## Design notes

- **Nothing is buffered in memory.** Downloads stream to disk with a byte cap; ffmpeg reads
  and writes files; the HTTP layer only serves finished files (with Range support).
- **One encoder at a time.** A single worker thread runs the job queue, so two renders never
  compete for 512 MB.
- **Progress, not hanging.** ffmpeg runs with `-progress pipe:1`, and the queue records
  `progress` for `job_status`.
- **Caps fail loudly.** Over-long clips, over-tall frames and oversized transfers return a
  clear message naming the limit and the way out (`allow_downscale`, `browser_editor`).
- **Cleanup.** Assets expire after `ASSET_TTL_MINUTES`; a background loop sweeps every five
  minutes, and the store drops the oldest unpinned assets when the disk budget is reached.
- **Text is drawn with Pillow**, not `drawtext`, so escaping and wrapping are predictable and
  the same code path renders the browser overlay. Captions are burned by libass from
  generated ASS, which gives real control over size, outline, colour and position.
- **Transitions** use `xfade` + `acrossfade` with normalised inputs (scale, pad, setsar, fps),
  so a 16:9 clip can join a 9:16 clip without breaking the frame.

## Speed on the free tier

Measured on the deployed free instance (0.1 CPU), 1080x1920 source, 6 s window, 9:16 +
grade + text: **one `edit_clip` pass 48.2 s vs 124.1 s for the four separate tools**
(2.6x). The same 16.5 s 1080p text overlay went from 198 s to 83 s after the encoder was
switched to a low-lookahead profile. Rule of thumb: chain steps with `edit_clip`, and send
anything long to the browser editor.

## Known limits

- Server renders are CPU-bound; on Render free a 30 s 1080p export takes minutes. Use
  `browser_editor` when that matters.
- The browser page cannot duck music under a voice or do wipes/LUTs (see above).
- Jobs live in process memory: a restart loses `job_id`s and asset links.
- No YouTube/Instagram link support — only direct file URLs or uploads.
