"""On-disk asset store and a single-worker job queue.

Assets are directories: DATA_DIR/assets/<id>/media.<ext> + meta.json.
Jobs run one at a time on one thread so a 512 MB box never has two encoders up.
"""
from __future__ import annotations

import json
import secrets
import shutil
import threading
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import config, media


def new_id(prefix: str = "v") -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


@dataclass
class Asset:
    id: str
    kind: str                 # video | audio
    path: str
    filename: str
    info: dict
    note: str = ""
    parent: str | None = None
    created: float = field(default_factory=time.time)
    pinned: bool = False      # a browser-render job holds it

    def to_dict(self) -> dict:
        base = {
            "asset_id": self.id,
            "kind": self.kind,
            "filename": self.filename,
            "note": self.note,
            "seconds": self.info.get("duration"),
            "width": self.info.get("width"),
            "height": self.info.get("height"),
            "fps": self.info.get("fps"),
            "has_audio": self.info.get("has_audio"),
            "size_mb": round((self.info.get("size_bytes") or 0) / 1e6, 2),
            "download_url": f"{config.PUBLIC_BASE_URL}/files/{self.id}/{self.filename}",
            "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.created)),
        }
        if self.parent:
            base["from_asset"] = self.parent
        return base


class AssetStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        config.ensure_dirs()

    # ------------------------------------------------------------- paths ---
    def _dir(self, asset_id: str) -> Path:
        return config.ASSET_DIR / asset_id

    def _meta(self, asset_id: str) -> Path:
        return self._dir(asset_id) / "meta.json"

    # ------------------------------------------------------------ create ---
    def add(self, src: Path, kind: str, info: dict, filename: str, note: str = "",
            parent: str | None = None, ext: str | None = None) -> Asset:
        asset_id = new_id("a" if kind == "audio" else "v")
        target_dir = self._dir(asset_id)
        target_dir.mkdir(parents=True, exist_ok=True)
        suffix = ext or Path(filename).suffix or (".m4a" if kind == "audio" else ".mp4")
        dest = target_dir / f"media{suffix}"
        if src.resolve() != dest.resolve():
            shutil.move(str(src), str(dest))
        asset = Asset(id=asset_id, kind=kind, path=str(dest), filename=_safe_name(filename, suffix),
                      info=info, note=note, parent=parent)
        self._write(asset)
        self._enforce_caps()
        return asset

    def _write(self, asset: Asset) -> None:
        with self._lock:
            self._meta(asset.id).write_text(json.dumps(asset.__dict__, indent=2))

    def get(self, asset_id: str) -> Asset:
        meta = self._meta(asset_id)
        if not meta.exists():
            raise media.ToolError(
                f"asset {asset_id!r} is gone. Files are deleted after {config.ASSET_TTL_MINUTES} "
                "minutes, so re-import the video and redo the edit."
            )
        data = json.loads(meta.read_text())
        asset = Asset(**data)
        if not Path(asset.path).exists():
            raise media.ToolError(f"asset {asset_id!r} has no media file left; re-import it")
        return asset

    def list(self) -> list[Asset]:
        out = []
        for meta in sorted(config.ASSET_DIR.glob("*/meta.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                out.append(Asset(**json.loads(meta.read_text())))
            except Exception:
                continue
        return out

    def delete(self, asset_id: str) -> bool:
        with self._lock:
            target = self._dir(asset_id)
            if not target.exists():
                return False
            shutil.rmtree(target, ignore_errors=True)
            return True

    def disk_mb(self) -> float:
        total = 0
        for path in config.ASSET_DIR.rglob("*"):
            try:
                if path.is_file():
                    total += path.stat().st_size
            except OSError:
                continue
        return total / 1e6

    def _enforce_caps(self) -> None:
        assets = self.list()
        if len(assets) <= config.MAX_ASSETS and self.disk_mb() <= config.MAX_DISK_MB:
            return
        for asset in reversed(assets):
            if asset.pinned:
                continue
            if len(self.list()) <= max(10, config.MAX_ASSETS // 2) and self.disk_mb() <= config.MAX_DISK_MB:
                break
            self.delete(asset.id)

    def cleanup(self) -> int:
        cutoff = time.time() - config.ASSET_TTL_MINUTES * 60
        removed = 0
        for asset in self.list():
            if asset.pinned:
                continue
            if asset.created < cutoff:
                if self.delete(asset.id):
                    removed += 1
        for leftover in config.TMP_DIR.glob("*"):
            try:
                if leftover.stat().st_mtime < time.time() - 3600:
                    shutil.rmtree(leftover, ignore_errors=True)
            except OSError:
                continue
        return removed


def label_of(job: "Job") -> str:
    return job.label


_ILLEGAL = set('/\\:*?"<>|\0')


def _safe_name(name: str, suffix: str) -> str:
    """Keep the name the caller asked for; strip only what a path cannot hold."""
    raw = Path(str(name or "video")).name          # drop any directory part
    if raw.lower().endswith(suffix.lower()):
        raw = raw[: -len(suffix)]
    cleaned = "".join(c for c in raw if c not in _ILLEGAL and ord(c) >= 32).strip()
    cleaned = cleaned[:120].strip(" .")
    return f"{cleaned or 'video'}{suffix}"


# ------------------------------------------------------------------ jobs ---

@dataclass
class Job:
    id: str
    label: str
    status: str = "queued"        # queued | running | done | error
    progress: float = 0.0
    result: dict | None = None
    error: str | None = None
    detail: dict | None = None
    created: float = field(default_factory=time.time)
    started: float | None = None
    finished: float | None = None
    fn: Callable[[Job], dict] | None = field(default=None, repr=False)
    _done: threading.Event = field(default_factory=threading.Event)

    def to_dict(self) -> dict:
        data: dict[str, Any] = {
            "job_id": self.id,
            "label": self.label,
            "status": self.status,
            "progress": round(self.progress, 3),
        }
        if self.started:
            data["seconds_running"] = round((self.finished or time.time()) - self.started, 1)
        if self.result is not None:
            data["result"] = self.result
        if self.error:
            data["error"] = self.error
        if self.detail:
            data["detail"] = self.detail
        return data


class JobRunner:
    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._queue: list[Job] = []
        self._cv = threading.Condition(self._lock)
        self._thread = threading.Thread(target=self._loop, daemon=True, name="job-worker")
        self._thread.start()

    def submit(self, label: str, fn: Callable[[Job], dict]) -> Job:
        job = Job(id=new_id("j"), label=label, fn=fn)
        with self._cv:
            self._jobs[job.id] = job
            self._queue.append(job)
            self._cv.notify()
        return job

    def get(self, job_id: str) -> Job:
        with self._lock:
            job = self._jobs.get(job_id)
        if not job:
            raise media.ToolError(f"no job {job_id!r}; jobs are kept only while the server is up")
        return job

    def wait(self, job: Job, timeout: float) -> Job:
        job._done.wait(timeout=max(0.0, timeout))
        return job

    def _loop(self) -> None:
        while True:
            with self._cv:
                while not self._queue:
                    self._cv.wait()
                job = self._queue.pop(0)
            job.status = "running"
            job.started = time.time()

            def progress(value: float, _job: Job = job) -> None:
                _job.progress = max(_job.progress, min(0.999, value))

            job.progress_cb = progress  # type: ignore[attr-defined]
            try:
                assert job.fn is not None
                job.result = job.fn(job)
                job.progress = 1.0
                job.status = "done"
            except media.ToolError as exc:
                job.error = str(exc)
                job.detail = getattr(exc, "detail", None) or {}
                job.status = "error"
                print(f"[job {job.id}] {label_of(job)} failed: {exc} :: {job.detail}", flush=True)
            except Exception as exc:  # noqa: BLE001
                job.error = f"{type(exc).__name__}: {exc}"
                job.detail = {"reason": "the edit hit an internal error", "exception": type(exc).__name__}
                job.status = "error"
                traceback.print_exc()
            finally:
                job.finished = time.time()
                job._done.set()

    def recent(self, limit: int = 10) -> list[dict]:
        with self._lock:
            ordered = sorted(self._jobs.values(), key=lambda j: j.created, reverse=True)
        return [j.to_dict() for j in ordered[:max(1, min(50, limit))]]

    def active(self) -> list[dict]:
        with self._lock:
            return [j.to_dict() for j in self._jobs.values() if j.status in ("queued", "running")]
