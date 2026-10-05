"""BGM (Background Music) Library Manager.

Scans the assets/bgm folder dynamically, allows uploading/adding MP3/WAV files,
and provides metadata for the dashboard and clipping pipeline.
"""

import os
import shutil
import subprocess
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BGM_DIR = PROJECT_ROOT / "assets" / "bgm"
BGM_DIR.mkdir(parents=True, exist_ok=True)

SUPPORTED_EXTENSIONS = {".mp3", ".wav", ".m4a", ".aac", ".ogg"}


@lru_cache(maxsize=256)
def _duration_for_file(path: str, size: int, mtime_ns: int) -> float:
    try:
        res = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True, text=True, timeout=30,
            encoding="utf-8", errors="replace",
        )
        return round(float((res.stdout or "0").strip() or 0.0), 2)
    except Exception:
        return 0.0


def _probe_duration(path: Path) -> float:
    stat = path.stat()
    return _duration_for_file(str(path), stat.st_size, stat.st_mtime_ns)


def save_uploaded_track(filename: str, content: bytes) -> Dict[str, Any]:
    """Keep duplicate uploads as separate tracks instead of replacing audio."""
    BGM_DIR.mkdir(parents=True, exist_ok=True)
    safe_name = "".join(c for c in Path(filename).name if c.isalnum() or c in ("-", "_", ".")).strip()
    ext = Path(safe_name).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"Unsupported audio format: {ext}")
    if not content:
        raise ValueError("The audio file is empty")
    dest = BGM_DIR / safe_name
    while True:
        try:
            with dest.open("xb") as stream:
                stream.write(content)
            break
        except FileExistsError:
            dest = BGM_DIR / f"{Path(safe_name).stem}_{uuid.uuid4().hex[:8]}{ext}"
    return {"id": dest.stem, "name": dest.stem.replace("_", " ").replace("-", " ").title(),
            "filename": dest.name, "size_mb": round(dest.stat().st_size / 1048576, 2)}


def resolve_bgm_file(name_or_id: str) -> Optional[Path]:
    """Return the file for a track id (stem) or filename."""
    if not name_or_id:
        return None
    value = os.path.basename(str(name_or_id))
    direct = BGM_DIR / value
    if direct.is_file() and direct.suffix.lower() in SUPPORTED_EXTENSIONS:
        return direct
    for f in BGM_DIR.iterdir():
        if f.is_file() and f.suffix.lower() in SUPPORTED_EXTENSIONS and f.stem.lower() == value.lower():
            return f
    return None


def list_bgm_tracks() -> List[Dict[str, Any]]:
    """Scan assets/bgm and return all available background music tracks."""
    BGM_DIR.mkdir(parents=True, exist_ok=True)
    tracks: List[Dict[str, Any]] = [
        {
            "id": "none",
            "name": "None (No Background Music / Pick in YouTube App)",
            "filename": "",
            "size_mb": 0.0,
            "duration": 0.0,
            "is_default": False,
        }
    ]

    # Pre-defined display titles for known viral tracks
    known_titles = {
        "snowfall_ambient": "Snowfall Reverb Piano (Trending #1 Aesthetic)",
        "subtle_lofi": "Subtle Lo-Fi Chill Beat (Conversational)",
    }

    files = sorted(
        [f for f in BGM_DIR.iterdir() if f.is_file() and f.suffix.lower() in SUPPORTED_EXTENSIONS],
        key=lambda x: x.name.lower()
    )

    for f in files:
        stem = f.stem
        # Format friendly name
        display_name = known_titles.get(stem)
        if not display_name:
            display_name = stem.replace("_", " ").replace("-", " ").title()

        tracks.append({
            "id": stem,
            "name": display_name,
            "filename": f.name,
            "size_mb": round(f.stat().st_size / (1024 * 1024), 2),
            "duration": _probe_duration(f),
            "is_default": (stem == "snowfall_ambient"),
        })

    return tracks


def add_bgm_file(src_path: str, filename: Optional[str] = None) -> Dict[str, Any]:
    """Copy an external audio file into the assets/bgm library."""
    BGM_DIR.mkdir(parents=True, exist_ok=True)
    src = Path(src_path)
    if not src.exists():
        raise FileNotFoundError(f"Source file not found: {src_path}")

    ext = src.suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"Unsupported audio format {ext}. Supported: {SUPPORTED_EXTENSIONS}")

    target_name = filename or src.name
    # Sanitize filename
    clean_name = "".join(c for c in target_name if c.isalnum() or c in ("-", "_", ".")).strip()
    dest = BGM_DIR / clean_name

    shutil.copy2(src, dest)
    return {
        "id": dest.stem,
        "name": dest.stem.replace("_", " ").replace("-", " ").title(),
        "filename": dest.name,
        "size_mb": round(dest.stat().st_size / (1024 * 1024), 2),
    }


def open_bgm_folder_in_explorer():
    """Open assets/bgm in Windows File Explorer so user can drop audio files."""
    BGM_DIR.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        os.startfile(str(BGM_DIR.resolve()))
    else:
        import subprocess
        subprocess.run(["xdg-open", str(BGM_DIR.resolve())], check=False)
