// Browser-side renderer: same edit, on the user's machine, with WebCodecs.
import { Muxer, ArrayBufferTarget } from './mp4-muxer.mjs';

const $ = (id) => document.getElementById(id);
const state = { clips: [], music: null, cancelled: false, running: false };
const FPS_CHOICES = { 30: 30, 25: 25, 24: 24 };

// ---------------------------------------------------------------- sources ---
$('drop').addEventListener('click', () => $('files').click());
$('files').addEventListener('change', (e) => loadFiles([...e.target.files]));
$('musicDrop').addEventListener('click', () => $('music').click());
$('music').addEventListener('change', (e) => {
  state.music = e.target.files[0] || null;
  $('musicDrop').childNodes[0].textContent = state.music ? state.music.name : 'Choose an audio file (optional)';
});
['dragenter', 'dragover'].forEach((ev) =>
  $('drop').addEventListener(ev, (e) => { e.preventDefault(); $('drop').classList.add('hot'); }));
['dragleave', 'drop'].forEach((ev) =>
  $('drop').addEventListener(ev, (e) => { e.preventDefault(); $('drop').classList.remove('hot'); }));
$('drop').addEventListener('drop', (e) => loadFiles([...e.dataTransfer.files].filter((f) => f.type.startsWith('video'))));

async function probe(url) {
  return new Promise((resolve, reject) => {
    const v = document.createElement('video');
    v.preload = 'metadata';
    v.muted = true;
    v.src = url;
    v.onloadedmetadata = () => resolve({ duration: v.duration, w: v.videoWidth, h: v.videoHeight });
    v.onerror = () => reject(new Error('that file cannot be read by this browser'));
  });
}

async function loadFiles(files) {
  if (!files.length) return;
  $('status').textContent = 'reading files…';
  const clips = [];
  for (const file of files) {
    const url = URL.createObjectURL(file);
    try {
      const meta = await probe(url);
      clips.push({ file, url, ...meta });
    } catch (err) {
      $('status').textContent = `${file.name}: ${err.message}`;
    }
  }
  state.clips = clips;
  const list = $('clips');
  list.innerHTML = clips.map((c, i) =>
    `<div><span>${i + 1}. ${c.file.name}</span><span>${c.duration.toFixed(1)}s · ${c.w}×${c.h}</span></div>`).join('');
  $('trimEnd').placeholder = clips.length ? clips[0].duration.toFixed(1) : 'end';
  $('status').textContent = clips.length ? 'ready' : 'pick a file to start.';
  if (clips.length) drawPoster(clips[0]);
  $('result').style.display = 'none';
}

async function drawPoster(clip) {
  const v = await makeVideo(clip.url);
  try { await seek(v, Math.min(0.1, clip.duration / 2)); } catch (e) { /* first frame is fine */ }
  const { width, height } = outputSize(clip);
  const canvas = $('canvas');
  canvas.width = width; canvas.height = height;
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = '#000'; ctx.fillRect(0, 0, width, height);
  drawCover(ctx, v, width, height);
}

// ---------------------------------------------------------------- helpers ---
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

function outputSize(clip) {
  const choice = $('aspect').value;
  if (choice === '9:16') return { width: 1080, height: 1920 };
  if (choice === '16:9') return { width: 1920, height: 1080 };
  if (choice === '1:1') return { width: 1080, height: 1080 };
  const w = Math.round(clip.w / 2) * 2;
  const h = Math.round(clip.h / 2) * 2;
  const scale = Math.min(1, 1080 / Math.min(w, h));
  return { width: Math.round(w * scale / 2) * 2, height: Math.round(h * scale / 2) * 2 };
}

function makeVideo(url) {
  return new Promise((resolve, reject) => {
    const v = document.createElement('video');
    v.src = url; v.muted = true; v.playsInline = true; v.preload = 'auto';
    v.onloadeddata = () => resolve(v);
    v.onerror = () => reject(new Error('video could not be decoded'));
    v.load();
  });
}

function seek(video, time) {
  const t = clamp(time, 0, Math.max(0, video.duration - 0.02));
  if (Math.abs(video.currentTime - t) < 0.001) return Promise.resolve();
  return new Promise((resolve) => {
    const done = () => { video.removeEventListener('seeked', done); resolve(); };
    video.addEventListener('seeked', done);
    video.currentTime = t;
  });
}

function drawCover(ctx, video, W, H) {
  const sw = video.videoWidth, sh = video.videoHeight;
  if (!sw || !sh) return;
  const scale = Math.max(W / sw, H / sh);
  const dw = sw * scale, dh = sh * scale;
  ctx.drawImage(video, (W - dw) / 2, (H - dh) / 2, dw, dh);
}

function layout() {
  const speed = clamp(parseFloat($('speed').value) || 1, 0.25, 4);
  const trimStart = Math.max(0, parseFloat($('trimStart').value) || 0);
  const trimEndRaw = parseFloat($('trimEnd').value);
  const xf = Math.max(0, parseFloat($('xfade').value) || 0);
  const fps = FPS_CHOICES[$('fps').value] || 30;
  const segs = [];
  let cursor = 0;
  state.clips.forEach((clip, index) => {
    const start = Math.min(trimStart, Math.max(0, clip.duration - 0.1));
    const end = Number.isFinite(trimEndRaw) ? Math.min(trimEndRaw, clip.duration) : clip.duration;
    const out = Math.max(end, start + 0.05);
    const dur = (out - start) / speed;
    if (index === 0) {
      segs.push({ clip, in: start, out, dur, start: 0, overlap: 0 });
      cursor = dur;
    } else {
      const prev = segs[segs.length - 1];
      const overlap = Math.min(xf, dur * 0.9, prev.dur * 0.9);
      const startT = cursor - overlap;
      segs.push({ clip, in: start, out, dur, start: startT, overlap });
      cursor = startT + dur;
    }
  });
  return { segs, duration: cursor, fps, speed };
}

// --------------------------------------------------------------- captions ---
function parseCaptions(text) {
  const raw = (text || '').trim();
  if (!raw) return [];
  const cues = [];
  if (raw.includes('-->')) {
    raw.split(/\n\s*\n/).forEach((block) => {
      const rows = block.split('\n').filter((r) => r.trim());
      const row = rows.find((r) => r.includes('-->'));
      if (!row) return;
      const [a, b] = row.split('-->');
      const toSec = (s) => {
        const parts = s.trim().replace(',', '.').split(':').map(Number);
        return parts.length === 3 ? parts[0] * 3600 + parts[1] * 60 + parts[2]
          : parts.length === 2 ? parts[0] * 60 + parts[1] : parts[0];
      };
      const body = rows.slice(rows.indexOf(row) + 1).join(' ').trim();
      if (body) cues.push({ start: toSec(a), end: toSec(b), text: body });
    });
  } else {
    raw.split('\n').forEach((line) => {
      const m = line.match(/^\s*([\d:.]+)\s*[-–]\s*([\d:.]+)\s+(.*)$/);
      if (!m) return;
      const toSec = (s) => {
        const parts = s.split(':').map(Number);
        return parts.length === 3 ? parts[0] * 3600 + parts[1] * 60 + parts[2]
          : parts.length === 2 ? parts[0] * 60 + parts[1] : parts[0];
      };
      cues.push({ start: toSec(m[1]), end: toSec(m[2]), text: m[3].trim() });
    });
  }
  return cues;
}

function wrapLines(ctx, text, maxWidth) {
  const words = text.split(/\s+/);
  const lines = [];
  let line = '';
  words.forEach((word) => {
    const test = line ? `${line} ${word}` : word;
    if (ctx.measureText(test).width > maxWidth && line) { lines.push(line); line = word; }
    else line = test;
  });
  if (line) lines.push(line);
  return lines;
}

function drawCaption(ctx, text, W, H, size, colour) {
  ctx.save();
  ctx.font = `700 ${size}px -apple-system,"Segoe UI",Roboto,sans-serif`;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'alphabetic';
  ctx.lineJoin = 'round';
  ctx.strokeStyle = 'rgba(0,0,0,0.92)';
  ctx.lineWidth = Math.max(3, size * 0.14);
  ctx.fillStyle = colour;
  const lines = wrapLines(ctx, text, W * 0.86);
  const lineHeight = size * 1.24;
  const baseY = H - Math.round(H * 0.085) - (lines.length - 1) * lineHeight;
  lines.forEach((line, i) => {
    ctx.strokeText(line, W / 2, baseY + i * lineHeight, W * 0.9);
    ctx.fillText(line, W / 2, baseY + i * lineHeight, W * 0.9);
  });
  ctx.restore();
}

function drawOverlay(ctx, spec, t, W, H) {
  if (t < spec.start || t > spec.end) return;
  const age = t - spec.start;
  const tail = spec.end - t;
  let alpha = 1;
  let scale = 1;
  let offset = 0;
  if (spec.anim === 'fade') alpha = Math.min(1, age / 0.3, tail / 0.3);
  if (spec.anim === 'slide') { alpha = Math.min(1, age / 0.15); offset = (1 - Math.min(1, age / 0.35)) * H * 0.06; }
  if (spec.anim === 'pop') {
    const p = Math.min(1, age / 0.28);
    scale = 0.72 + 0.28 * (1 - Math.pow(1 - p, 3));
    alpha = Math.min(1, age / 0.12);
  }
  ctx.save();
  ctx.globalAlpha = Math.max(0, alpha);
  ctx.translate(W / 2, spec.y * H + offset);
  ctx.scale(scale, scale);
  ctx.font = `800 ${spec.size}px -apple-system,"Segoe UI",Roboto,sans-serif`;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.lineJoin = 'round';
  ctx.strokeStyle = 'rgba(0,0,0,0.92)';
  ctx.lineWidth = Math.max(4, spec.size * 0.14);
  ctx.fillStyle = spec.color;
  const lines = wrapLines(ctx, spec.text, W * 0.86);
  const lh = spec.size * 1.2;
  lines.forEach((line, i) => {
    const y = (i - (lines.length - 1) / 2) * lh;
    ctx.strokeText(line, 0, y, W * 0.9);
    ctx.fillText(line, 0, y, W * 0.9);
  });
  ctx.restore();
}

// ------------------------------------------------------------------ audio ---
async function buildAudio(plan) {
  if (!state.music && !plan.segs.some((s) => s.clip)) return null;
  const sr = 48000;
  const frames = Math.max(1, Math.ceil(plan.duration * sr));
  const actx = new OfflineAudioContext(2, frames, sr);
  let any = false;
  const decoded = new Map();

  for (const seg of plan.segs) {
    try {
      let buf = decoded.get(seg.clip.url);
      if (!buf) {
        const bytes = await seg.clip.file.arrayBuffer();
        buf = await actx.decodeAudioData(bytes.slice(0));
        decoded.set(seg.clip.url, buf);
      }
      const src = actx.createBufferSource();
      src.buffer = buf;
      src.playbackRate.value = plan.speed;
      const gain = actx.createGain();
      const fadeIn = Math.min(0.15, seg.dur / 3);
      gain.gain.setValueAtTime(0, seg.start);
      gain.gain.linearRampToValueAtTime(1, seg.start + fadeIn);
      src.connect(gain).connect(actx.destination);
      src.start(seg.start, seg.in, Math.min(seg.out - seg.in, seg.dur * plan.speed + 0.05));
      any = true;
    } catch (e) { /* clip has no audio track */ }
  }

  if (state.music) {
    try {
      const bytes = await state.music.arrayBuffer();
      const buf = await actx.decodeAudioData(bytes.slice(0));
      const src = actx.createBufferSource();
      src.buffer = buf;
      src.loop = true;
      const gain = actx.createGain();
      const level = clamp(parseFloat($('musicLevel').value) || 0.22, 0, 2);
      const fadeOut = Math.max(0, parseFloat($('fadeOut').value) || 0);
      gain.gain.setValueAtTime(0, 0);
      gain.gain.linearRampToValueAtTime(level, Math.min(0.4, plan.duration / 4));
      if (fadeOut > 0 && plan.duration > fadeOut) {
        gain.gain.setValueAtTime(level, plan.duration - fadeOut);
        gain.gain.linearRampToValueAtTime(0.0001, plan.duration);
      }
      src.connect(gain).connect(actx.destination);
      src.start(0);
      any = true;
    } catch (e) {
      $('status').textContent = 'music file could not be decoded, rendering video only';
    }
  }
  if (!any) return null;
  const rendered = await actx.startRendering();
  return rendered;
}

async function encodeAudio(buffer, muxer) {
  if (!buffer) return;
  if (typeof AudioEncoder === 'undefined') return;
  const support = await AudioEncoder.isConfigSupported({
    codec: 'mp4a.40.2', sampleRate: 48000, numberOfChannels: 2, bitrate: 128000,
  }).catch(() => ({ supported: false }));
  if (!support.supported) return;
  const encoder = new AudioEncoder({
    output: (chunk, meta) => muxer.addAudioChunk(chunk, meta),
    error: (e) => console.error('audio encode', e),
  });
  encoder.configure({ codec: 'mp4a.40.2', sampleRate: 48000, numberOfChannels: 2, bitrate: 128000 });
  const left = buffer.getChannelData(0);
  const right = buffer.numberOfChannels > 1 ? buffer.getChannelData(1) : left;
  const CHUNK = 1024;
  for (let offset = 0; offset < buffer.length; offset += CHUNK) {
    const n = Math.min(CHUNK, buffer.length - offset);
    const data = new Float32Array(n * 2);
    data.set(left.subarray(offset, offset + n), 0);
    data.set(right.subarray(offset, offset + n), n);
    const audioData = new AudioData({
      format: 'f32-planar', sampleRate: 48000, numberOfFrames: n,
      numberOfChannels: 2, timestamp: Math.round((offset / 48000) * 1e6), data,
    });
    encoder.encode(audioData);
    audioData.close();
  }
  await encoder.flush();
  encoder.close();
}

// ----------------------------------------------------------------- render ---
$('cancel').addEventListener('click', () => { state.cancelled = true; });

$('render').addEventListener('click', async () => {
  if (state.running) return;
  if (!state.clips.length) { $('status').textContent = 'pick a video first'; return; }
  if (typeof VideoEncoder === 'undefined') {
    $('status').className = 'err';
    $('status').textContent = 'this browser has no WebCodecs video encoder. Use Chrome or Edge on desktop.';
    return;
  }
  state.running = true;
  state.cancelled = false;
  $('render').disabled = true;
  $('cancel').style.display = 'inline-block';
  $('result').style.display = 'none';
  $('status').className = '';
  const started = performance.now();

  try {
    const plan = layout();
    const { width, height } = outputSize(state.clips[0]);
    const canvas = $('canvas');
    canvas.width = width; canvas.height = height;
    const ctx = canvas.getContext('2d', { alpha: false });

    const videos = [];
    for (const clip of state.clips) videos.push(await makeVideo(clip.url));
    const cues = parseCaptions($('captions').value);
    const overlayText = $('text').value.trim();
    const overlay = overlayText ? {
      text: overlayText,
      start: parseFloat($('textStart').value) || 0,
      end: parseFloat($('textEnd').value) || plan.duration,
      anim: $('textAnim').value,
      pos: $('textPos').value,
      size: Math.round(height * 0.075),
      color: '#FFFFFF',
      y: $('textPos').value === 'top' ? 0.16 : $('textPos').value === 'center' ? 0.5 : 0.78,
    } : null;

    const muxer = new Muxer({
      target: new ArrayBufferTarget(),
      fastStart: 'in-memory',
      video: { codec: 'avc', width, height, frameRate: plan.fps },
      audio: { codec: 'aac', sampleRate: 48000, numberOfChannels: 2 },
    });

    const config = {
      codec: 'avc1.4d0028', width, height, bitrate: 6_000_000,
      framerate: plan.fps, avc: { format: 'avc' },
    };
    const support = await VideoEncoder.isConfigSupported(config);
    if (!support.supported) throw new Error('this browser cannot encode H.264 at that size');
    const encoder = new VideoEncoder({
      output: (chunk, meta) => muxer.addVideoChunk(chunk, meta),
      error: (e) => { throw new Error('video encoder: ' + e.message); },
    });
    encoder.configure(config);

    const total = Math.max(1, Math.round(plan.duration * plan.fps));
    const frameDur = 1e6 / plan.fps;
    for (let i = 0; i < total; i++) {
      if (state.cancelled) break;
      const t = i / plan.fps;
      const active = plan.segs.filter((s) => t >= s.start - 1e-6 && t < s.start + s.dur + 1e-6);
      ctx.fillStyle = '#000';
      ctx.fillRect(0, 0, width, height);
      for (let k = 0; k < active.length; k++) {
        const seg = active[k];
        const video = videos[state.clips.indexOf(seg.clip)];
        const local = seg.in + (t - seg.start) * plan.speed;
        await seek(video, local);
        let alpha = 1;
        if (active.length > 1 && k === 0 && seg.overlap > 0) {
          alpha = clamp((seg.start + seg.dur - t) / seg.overlap, 0, 1);
        }
        ctx.globalAlpha = alpha;
        drawCover(ctx, video, width, height);
        ctx.globalAlpha = 1;
      }
      const cue = cues.find((c) => t >= c.start && t < c.end);
      if (cue) drawCaption(ctx, cue.text, width, height,
        parseInt($('capSize').value) || 48, $('capColor').value || '#FFFFFF');
      if (overlay) drawOverlay(ctx, overlay, t, width, height);

      const frame = new VideoFrame(canvas, {
        timestamp: Math.round(i * frameDur), duration: Math.round(frameDur),
      });
      encoder.encode(frame, { keyFrame: i % (plan.fps * 2) === 0 });
      frame.close();
      if (i % 5 === 0) {
        const pct = Math.round((i / total) * 100);
        $('fill').style.width = pct + '%';
        const per = (performance.now() - started) / (i + 1);
        $('status').textContent = `frame ${i + 1} / ${total} · ${pct}% · about ${Math.round(per * (total - i) / 1000)}s left`;
        await new Promise((r) => setTimeout(r, 0));
      }
    }
    if (state.cancelled) {
      encoder.close();
      $('status').textContent = 'cancelled';
      return;
    }
    await encoder.flush();
    encoder.close();

    $('status').textContent = 'mixing audio…';
    const audioBuffer = await buildAudio(plan);
    await encodeAudio(audioBuffer, muxer);

    muxer.finalize();
    const blob = new Blob([muxer.target.buffer], { type: 'video/mp4' });
    const url = URL.createObjectURL(blob);
    const link = $('download');
    link.href = url;
    link.download = 'edited.mp4';
    link.textContent = `Download MP4 · ${(blob.size / 1e6).toFixed(1)} MB`;
    $('result').style.display = 'block';
    $('fill').style.width = '100%';
    $('status').textContent = `done in ${((performance.now() - started) / 1000).toFixed(1)}s · ${total} frames`;
  } catch (err) {
    console.error(err);
    $('status').className = 'err';
    $('status').textContent = err.message || String(err);
  } finally {
    state.running = false;
    $('render').disabled = false;
    $('cancel').style.display = 'none';
  }
});

// load a server-side asset when opened as /editor?asset=<id>
const assetId = new URLSearchParams(location.search).get('asset');
if (assetId) {
  (async () => {
    try {
      const spec = await (await fetch(`/editor/spec/${assetId}`)).json();
      if (spec.error) throw new Error(spec.error);
      const resp = await fetch(spec.url);
      const blob = await resp.blob();
      const file = new File([blob], spec.filename || 'clip.mp4', { type: 'video/mp4' });
      await loadFiles([file]);
      $('status').textContent = `loaded ${spec.filename} (${spec.duration}s)`;
    } catch (err) {
      $('status').className = 'err';
      $('status').textContent = 'could not load that asset: ' + err.message;
    }
  })();
}
