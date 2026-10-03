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
            SETTINGS_FILE.write_text(json.dumps(DEFAULT_SETTINGS, indent=2), encoding="utf-8")
        if not JOBS_FILE.exists():
            JOBS_FILE.write_text(json.dumps([], indent=2), encoding="utf-8")


def load_settings() -> Dict[str, Any]:
    """Load settings from disk and sync into os.environ."""
    init_storage()
    with _lock:
        try:
            data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            settings = {**DEFAULT_SETTINGS, **data}
        except Exception:
            settings = DEFAULT_SETTINGS.copy()

    # Sync into runtime environment
    _sync_to_env_runtime(settings)
    return settings


def save_settings(new_settings: Dict[str, Any]) -> Dict[str, Any]:
    """Persist settings to disk and update .env file permanently."""
    init_storage()
    current = load_settings()
    updated = {**current, **new_settings}

    with _lock:
        SETTINGS_FILE.write_text(json.dumps(updated, indent=2), encoding="utf-8")
        _write_env_file(updated)

    _sync_to_env_runtime(updated)
    return updated


def _sync_to_env_runtime(settings: Dict[str, Any]):
    """Apply settings directly to os.environ so all submodules see them instantly."""
    if settings.get("llm_provider"):
        os.environ["LLM_PROVIDER"] = str(settings["llm_provider"])
    if settings.get("deepseek_api_key"):
        os.environ["DEEPSEEK_API_KEY"] = str(settings["deepseek_api_key"])
    if settings.get("deepseek_model"):
        os.environ["DEEPSEEK_MODEL"] = str(settings["deepseek_model"])
    if settings.get("deepseek_base_url"):
        os.environ["DEEPSEEK_BASE_URL"] = str(settings["deepseek_base_url"])
    if settings.get("gemini_api_key"):
        os.environ["GEMINI_API_KEY"] = str(settings["gemini_api_key"])
    if settings.get("whisper_model"):
        os.environ["LOCAL_WHISPER_MODEL"] = str(settings["whisper_model"])
    if settings.get("whisper_device"):
        os.environ["LOCAL_WHISPER_DEVICE"] = str(settings["whisper_device"])
    if settings.get("smoothing_factor") is not None:
        os.environ["SMOOTHING_FACTOR"] = str(settings["smoothing_factor"])


def _write_env_file(settings: Dict[str, Any]):
    """Write settings to .env file permanently."""
    lines = [
        f"LLM_PROVIDER={settings.get('llm_provider', 'deepseek')}",
        f"DEEPSEEK_API_KEY={settings.get('deepseek_api_key', '')}",
        f"DEEPSEEK_MODEL={settings.get('deepseek_model', 'deepseek-4.1-flash')}",
        f"DEEPSEEK_BASE_URL={settings.get('deepseek_base_url', 'https://api.deepseek.com')}",
        f"GEMINI_API_KEY={settings.get('gemini_api_key', '')}",
        f"GEMINI_MODEL={settings.get('gemini_model', 'gemini-2.5-flash')}",
        f"LOCAL_WHISPER_MODEL={settings.get('whisper_model', 'base')}",
        f"LOCAL_WHISPER_DEVICE={settings.get('whisper_device', 'cuda')}",
        f"SMOOTHING_FACTOR={settings.get('smoothing_factor', 0.08)}",
        "LOCAL_OUTPUT_DIR=output",
    ]
    try:
        ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except Exception as e:
        print(f"[data_manager] Failed to write .env: {e}")


def load_jobs() -> List[Dict[str, Any]]:
    """Load all jobs list from disk."""
    init_storage()
    with _lock:
        try:
            return json.loads(JOBS_FILE.read_text(encoding="utf-8"))
        except Exception:
            return []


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
) -> Dict[str, Any]:
    """Create and persist a new job in queued state."""
    init_storage()
    job_id = f"job_{int(time.time())}_{os.urandom(2).hex()}"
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
        "shorts": [],
        "logs": ["[system] Job registered. Queued for GPU execution."],
        "error": None,
    }

    with _lock:
        jobs = load_jobs()
        jobs.insert(0, job)
        JOBS_FILE.write_text(json.dumps(jobs, indent=2), encoding="utf-8")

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
) -> Optional[Dict[str, Any]]:
    """Update job state permanently on disk."""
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
        if log_line:
            target.setdefault("logs", []).append(f"[{time.strftime('%H:%M:%S')}] {log_line}")

        target["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        JOBS_FILE.write_text(json.dumps(jobs, indent=2), encoding="utf-8")
        return target


def delete_job(job_id: str) -> bool:
    """Remove a job from persistent storage."""
    init_storage()
    with _lock:
        jobs = load_jobs()
        new_jobs = [j for j in jobs if j.get("id") != job_id]
        if len(new_jobs) != len(jobs):
            JOBS_FILE.write_text(json.dumps(new_jobs, indent=2), encoding="utf-8")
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
            if j.get("status") in ("processing", "queued"):
                j["status"] = "failed"
                j["error"] = "Interrupted: the server stopped while this job was running."
                j["current_stage"] = "Interrupted - the server stopped. Re-run this job."
                j.setdefault("logs", []).append(
                    f"[{time.strftime('%H:%M:%S')}] Interrupted by a server restart."
                )
                j["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                changed += 1
        if changed:
            JOBS_FILE.write_text(json.dumps(jobs, indent=2), encoding="utf-8")
    return changed
