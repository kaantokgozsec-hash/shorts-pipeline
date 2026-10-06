"""One-shot overlay jobs: exact video in, overlay preset composited, same video out.

No captions, no crop, no music, no loudness pass:
  * no active overlay -> the uploaded file is copied byte-for-byte;
  * active overlay(s) -> the video is re-encoded only to composite the images
    (audio is stream-copied; duration/framing stay identical).
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Dict, List, Optional

from .concurrency import MEDIA_QUEUE, JobCancelled, check_cancelled
from .storage import read_json, write_json

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data" / "overlay_video"
UPLOAD_DIR = DATA_DIR / "uploads"
OUTPUT_DIR = ROOT / "output" / "overlay"
JOBS_FILE = DATA_DIR / "jobs.json"
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
_lock = threading.RLock()
ACTIVE = {"queued", "processing", "cancelling"}


def init_storage():
    for directory in (DATA_DIR, UPLOAD_DIR, OUTPUT_DIR):
        directory.mkdir(parents=True, exist_ok=True)
    with _lock:
        if not JOBS_FILE.exists():
            write_json(JOBS_FILE, [])


def load_jobs() -> List[Dict]:
    init_storage()
    with _lock:
        return read_json(JOBS_FILE, list)


def get_job(job_id: str) -> Optional[Dict]:
    return next((j for j in load_jobs() if j.get("id") == job_id), None)


def update_job(job_id: str, **fields) -> Optional[Dict]:
    with _lock:
        jobs = load_jobs()
        job = next((j for j in jobs if j.get("id") == job_id), None)
        if not job:
            return None
        if job.get("status") == "cancelled" and fields.get("status") in {"processing", "completed"}:
            return job
        log = fields.pop("log_line", None)
        job.update(fields, updated_at=time.strftime("%Y-%m-%d %H:%M:%S"))
        if log:
            job.setdefault("logs", []).append(f"[{time.strftime('%H:%M:%S')}] {log}")
            job["logs"] = job["logs"][-100:]
        write_json(JOBS_FILE, jobs)
        return job


def probe_media(path: str) -> Dict:
    response = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    if response.returncode:
        raise ValueError("That file could not be read as a video.")
    data = json.loads(response.stdout)
    duration = float(data.get("format", {}).get("duration") or 0)
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("The video must have a valid duration.")
    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), {})
    return {"duration": duration,
            "has_audio": any(s.get("codec_type") == "audio" for s in data.get("streams", [])),
            "width": int(video.get("width") or 0), "height": int(video.get("height") or 0),
            "video_codec": video.get("codec_name")}


def validate_source(path: str) -> Dict:
    source = Path(str(path).strip().strip('"')).expanduser().resolve()
    if not source.is_file() or source.suffix.lower() not in VIDEO_EXTS:
        raise ValueError("Choose an existing video file (mp4, mov, mkv, webm, avi).")
    return probe_media(str(source))


def _active_specs(specs) -> List[Dict]:
    return [s for s in (specs or []) if isinstance(s, dict) and s.get("enabled") is not False and s.get("image")]


def public(job: Dict) -> Dict:
    return {k: v for k, v in job.items() if k not in {"source_path", "logs"}}


def create_job(source_path: str, source_name: str, specs: List[Dict], media: Dict) -> Dict:
    init_storage()
    job_id = "ovl_" + uuid.uuid4().hex
    stem = re.sub(r"[^A-Za-z0-9._ -]", "", Path(source_name or "video").stem)[:40].strip() or "video"
    suffix = Path(source_name or "").suffix.lower()
    if suffix not in VIDEO_EXTS:
        suffix = ".mp4"
    job = {"id": job_id, "title": source_name or Path(source_path).name,
           "status": "queued", "progress": 0,
           "current_stage": "Queued...", "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
           "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
           "source_path": str(source_path), "specs": list(specs or []), "media": media,
           "overlay_count": len(_active_specs(specs)),
           "filename": f"{stem}_overlay_{uuid.uuid4().hex[:8]}{suffix}",
           "result": None, "error": None, "logs": []}
    with _lock:
        jobs = load_jobs()
        jobs.insert(0, job)
        write_json(JOBS_FILE, jobs)
    return job


def _copy_exact(source: str, destination: Path) -> None:
    temporary = destination.with_suffix(destination.suffix + ".pending")
    shutil.copy2(source, temporary)
    os.replace(temporary, destination)


def _execute(job_id: str) -> None:
    job = get_job(job_id)
    if not job:
        return
    try:
        update_job(job_id, status="processing", progress=10, error=None,
                   current_stage="Preparing the overlay preset...")
        check_cancelled(sys.modules[__name__], job_id)
        source = job["source_path"]
        if not Path(source).is_file():
            raise RuntimeError("The uploaded video is no longer available. Upload it again.")
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        specs = _active_specs(job.get("specs"))
        filename = job["filename"]
        if specs and Path(filename).suffix.lower() not in {".mp4", ".mov"}:
            filename = str(Path(filename).with_suffix(".mp4"))
            update_job(job_id, filename=filename)
        destination = OUTPUT_DIR / filename

        if not specs:
            update_job(job_id, progress=50,
                       current_stage="No overlay is active - returning the video unchanged",
                       log_line="No active overlay; copied the source bytes (nothing re-encoded).")
            _copy_exact(source, destination)
            update_job(job_id, status="completed", progress=100, result="copy",
                       current_stage="Done - unchanged video (no overlay set)")
        else:
            update_job(job_id, progress=30,
                       current_stage=f"Applying {len(specs)} overlay(s) - video re-encoded, audio untouched...",
                       log_line=f"Compositing {len(specs)} overlay(s); no captions, no crop, audio stream-copied.")
            check_cancelled(sys.modules[__name__], job_id)
            from . import overlay
            overlay.apply_overlay(source, str(destination), specs, verbose=False)
            update_job(job_id, status="completed", progress=100, result="overlay",
                       current_stage="Done - overlays applied (video otherwise untouched)")
    except JobCancelled:
        update_job(job_id, status="cancelled", current_stage="Cancelled. No output was published.",
                   log_line="Cancelled safely.")
    except Exception as error:  # noqa: BLE001
        update_job(job_id, status="failed", error=str(error), current_stage=f"Failed: {error}",
                   log_line=f"ERROR: {error}")


def launch(job_id: str) -> None:
    MEDIA_QUEUE.submit(sys.modules[__name__], job_id, _execute)


def recover_orphan_jobs() -> int:
    count = 0
    with _lock:
        for job in load_jobs():
            if job.get("status") in ACTIVE:
                update_job(job["id"], status="failed", error="Interrupted by a server restart.",
                           current_stage="Interrupted - upload the video again or retry")
                count += 1
    return count


def discard(job_id: str) -> None:
    """Remove the job record plus its private upload copy (the output is kept)."""
    with _lock:
        job = get_job(job_id)
        if not job:
            return
        upload = Path(job.get("source_path") or "")
        try:
            if upload.parent.resolve() == UPLOAD_DIR.resolve():
                upload.unlink(missing_ok=True)
        except OSError:
            pass
        jobs = [j for j in load_jobs() if j.get("id") != job_id]
        write_json(JOBS_FILE, jobs)


__all__ = ["init_storage", "load_jobs", "get_job", "update_job", "validate_source",
           "create_job", "launch", "recover_orphan_jobs", "discard", "public",
           "VIDEO_EXTS", "UPLOAD_DIR", "OUTPUT_DIR", "ACTIVE"]
