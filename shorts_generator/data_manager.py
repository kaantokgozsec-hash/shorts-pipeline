"""Persistent Data and Settings Manager.

Ensures:
1. API keys (OpenCode/DeepSeek, Gemini) and pipeline configs are permanently saved to disk (JSON & .env).
2. All jobs, logs, progress states, and output video paths are permanently stored.
3. State survives browser refresh (F5), server restarts, or background GPU execution.
"""

import json
import os
import threading
import time
import uuid

from .storage import atomic_write_text, read_json, write_json
from pathlib import Path
from typing import Any, Dict, List, Optional

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SETTINGS_FILE = DATA_DIR / "settings.json"
JOBS_FILE = DATA_DIR / "jobs.json"
ENV_FILE = Path(__file__).resolve().parent.parent / ".env"

_lock = threading.RLock()

DEFAULT_SETTINGS: Dict[str, Any] = {
    "llm_provider": "deepseek",
    "deepseek_api_key": "",
    "deepseek_model": "deepseek-4.1-flash",
    "deepseek_base_url": "https://api.deepseek.com",
    "gemini_api_key": "",
    "gemini_model": "gemini-2.5-flash",
    "openai_api_key": "",
    "openai_model": "gpt-4o-mini",
    "whisper_model": "base",
    "whisper_device": "cuda",
    "smoothing_factor": 0.08,
    "default_aspect_ratio": "9:16",
    "default_num_clips": 3,
    # Fixed screen overlay(s) ("on the glass"), applied to every finished output.
    "overlays": [],
    # Legacy single-overlay slot (still honoured if "overlays" is empty).
    "overlay": {
        "enabled": False,
        "image": "",
        "cx": 0.5,
        "cy": 0.5,
        "width": 0.30,
        "rotation": 0,
        "opacity": 1.0,
    },
}


def init_storage():
    """Ensure data directory and persistent store files exist."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _lock:
        if not SETTINGS_FILE.exists():
            write_json(SETTINGS_FILE, {**DEFAULT_SETTINGS, **{field: os.environ[key] for field, key in ENV_FIELDS.items() if key in os.environ}})
        if not JOBS_FILE.exists():
            write_json(JOBS_FILE, [])


def load_settings() -> Dict[str, Any]:
    """Load settings from disk and sync into os.environ."""
    init_storage()
    with _lock:
        data = read_json(SETTINGS_FILE, dict)
        inherited = {field: os.environ[key] for field, key in ENV_FIELDS.items()
                     if field not in data and key in os.environ}
        settings = {**DEFAULT_SETTINGS, **inherited, **data}
        _sync_to_env_runtime(settings)
        return settings


ENV_FIELDS = {
    "llm_provider": "LLM_PROVIDER",
    "deepseek_api_key": "DEEPSEEK_API_KEY",
    "deepseek_model": "DEEPSEEK_MODEL",
    "deepseek_base_url": "DEEPSEEK_BASE_URL",
    "gemini_api_key": "GEMINI_API_KEY",
    "gemini_model": "GEMINI_MODEL",
    "openai_api_key": "OPENAI_API_KEY",
    "openai_model": "OPENAI_MODEL",
    "whisper_model": "LOCAL_WHISPER_MODEL",
    "whisper_device": "LOCAL_WHISPER_DEVICE",
    "smoothing_factor": "SMOOTHING_FACTOR",
}


def save_settings(new_settings: Dict[str, Any]) -> Dict[str, Any]:
    """Merge partial edits atomically, preserving unrelated .env configuration."""
    init_storage()
    with _lock:
        current = load_settings()
        updated = {**current, **{k: v for k, v in new_settings.items() if v is not None}}
        _write_env_file(updated)
        write_json(SETTINGS_FILE, updated)
        _sync_to_env_runtime(updated, clear_empty=True)
        return updated


def _sync_to_env_runtime(settings: Dict[str, Any], clear_empty=False):
    for field, env_key in ENV_FIELDS.items():
        value = settings.get(field)
        if value is not None and (value != "" or clear_empty):
            os.environ[env_key] = str(value)


def _write_env_file(settings: Dict[str, Any]):
    import re
    values = {env_key: json.dumps(str(settings[field]), ensure_ascii=False)
              for field, env_key in ENV_FIELDS.items() if settings.get(field) is not None}
    existing = ENV_FILE.read_text(encoding="utf-8") if ENV_FILE.exists() else ""
    lines = []
    seen = set()
    for line in existing.splitlines():
        match = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
        key = match.group(1) if match else None
        if key in values:
            if key not in seen:
                lines.append(f"{key}={values[key]}")
                seen.add(key)
        else:
            lines.append(line)
    lines.extend(f"{key}={value}" for key, value in values.items() if key not in seen)
    atomic_write_text(ENV_FILE, "\n".join(lines) + "\n")


def load_jobs() -> List[Dict[str, Any]]:
    """Load all jobs list from disk."""
    init_storage()
    with _lock:
        return read_json(JOBS_FILE, list)


def get_job(job_id: str) -> Optional[Dict[str, Any]]:
    """Get single job by ID."""
    jobs = load_jobs()
    for j in jobs:
        if j.get("id") == job_id:
            return j
    return None


def create_job(
    url: str,
    num_clips: int,
    aspect_ratio: str,
    font_name: str = "The Bold Font",
    bgm_type: str = "snowfall_ambient",
    bgm_volume: float = 0.07,
    bgm_start: float = 0.0,
    bgm_fade: float = 0.6,
    voice_name: str = "en-US-AndrewMultilingualNeural",
    layout_mode: str = "auto",
    caption_preset: str = "classic",
    caption_size: int = 72,
    caption_color: str = "#FFFFFF",
    highlight_color: str = "#FFE600",
    punch_in: bool = True,
    smoothing_factor: Optional[float] = None,
    force_analysis: bool = False,
    direct_clip: bool = False,
    caption_pos: Optional[float] = None,
    headline_text: Optional[str] = None,
    hook_text: Optional[str] = None,
    review_captions: bool = False,
) -> Dict[str, Any]:
    """Create and persist a new job in queued state."""
    init_storage()
    job_id = f"job_{int(time.time())}_{uuid.uuid4().hex[:12]}"
    job = {
        "id": job_id,
        "url": url,
        "title": f"Clipping: {url[:45]}...",
        "status": "queued", # queued | processing | completed | failed
        "progress": 0,
        "current_stage": "Queued in background...",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "num_clips": num_clips,
        "aspect_ratio": aspect_ratio,
        "font_name": font_name,
        "bgm_type": bgm_type,
        "bgm_volume": bgm_volume,
        "bgm_start": bgm_start,
        "bgm_fade": bgm_fade,
        "voice_name": voice_name,
        "layout_mode": layout_mode,
        "caption_preset": caption_preset,
        "caption_size": caption_size,
        "caption_color": caption_color,
        "highlight_color": highlight_color,
        "punch_in": punch_in,
        "smoothing_factor": smoothing_factor,
        "force_analysis": force_analysis,
        "direct_clip": direct_clip,
        "caption_pos": caption_pos,
        "headline_text": headline_text,
        "hook_text": hook_text,
        "review_captions": review_captions,
        "shorts": [],
        "logs": ["[system] Job registered. Queued for GPU execution."],
        "error": None,
    }

    with _lock:
        jobs = load_jobs()
        jobs.insert(0, job)
        write_json(JOBS_FILE, jobs)

    return job


def update_job(
    job_id: str,
    status: Optional[str] = None,
    progress: Optional[int] = None,
    stage: Optional[str] = None,
    log_line: Optional[str] = None,
    shorts: Optional[List[Dict[str, Any]]] = None,
    error: Optional[str] = None,
    title: Optional[str] = None,
    **extra: Any,
) -> Optional[Dict[str, Any]]:
    """Update job state permanently on disk.

    ``extra`` stores additional job fields (e.g. ``captions_approved``).
    """
    init_storage()
    with _lock:
        jobs = load_jobs()
        target = None
        for j in jobs:
            if j.get("id") == job_id:
                target = j
                break

        if not target:
            return None

        if target.get("status") == "cancelled":
            return target
        if target.get("status") == "cancelling" and status == "completed":
            status = "cancelled"
            stage = "Cancelled. Finished clips were kept."
        if target.get("status") == "cancelling" and status in ("queued", "processing"):
            status = None
        if status is not None:
            target["status"] = status
        if progress is not None:
            target["progress"] = progress
        if stage is not None:
            target["current_stage"] = stage
        if title is not None:
            target["title"] = title
        if error is not None:
            target["error"] = error
        if shorts is not None:
            target["shorts"] = shorts
        for key, value in extra.items():
            target[key] = value
        if log_line:
            target.setdefault("logs", []).append(f"[{time.strftime('%H:%M:%S')}] {log_line}")

        target["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        write_json(JOBS_FILE, jobs)
        return target


def delete_job(job_id: str) -> bool:
    """Remove a job from persistent storage."""
    init_storage()
    with _lock:
        jobs = load_jobs()
        new_jobs = [j for j in jobs if j.get("id") != job_id]
        if len(new_jobs) != len(jobs):
            write_json(JOBS_FILE, new_jobs)
            return True
        return False


def recover_orphan_jobs() -> int:
    """Mark jobs left 'processing'/'queued' by a dead process as interrupted.

    Worker threads do not survive a restart, so without this the UI would show
    a job stuck at its last percentage forever.
    """
    init_storage()
    changed = 0
    with _lock:
        jobs = load_jobs()
        for j in jobs:
            if j.get("status") in ("processing", "queued", "cancelling"):
                j["status"] = "failed"
                j["error"] = "Interrupted: the server stopped while this job was running."
                j["current_stage"] = "Interrupted - the server stopped. Re-run this job."
                j.setdefault("logs", []).append(
                    f"[{time.strftime('%H:%M:%S')}] Interrupted by a server restart."
                )
                j["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                changed += 1
        if changed:
            write_json(JOBS_FILE, jobs)
    return changed
