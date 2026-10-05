"""Meme Downloader: keep the material folders stocked from IG / TikTok / YT Shorts.

A standalone tool (own job store, own runner) that downloads individual links or
whole profile pages into a chosen folder under the materials root (default
`JUPITER_MATERIALS\\Memes`). Built on the `yt-dlp` already used by the pipeline.

Notes:
  * Instagram in particular rate-limits and often requires a logged-in session,
    so a **cookies.txt** (exported from a browser) can be dropped in and is
    passed to yt-dlp when present.
  * A download archive prevents re-downloading the same video twice.
  * Bulk mode downloads a profile/reels page; `playlist_limit` caps how many.
"""

from __future__ import annotations

import json
import os
import sys
import shutil
import subprocess
import threading
import time
import traceback
import uuid

from .storage import read_json, write_json
from .concurrency import DOWNLOAD_QUEUE, JobCancelled, check_cancelled
from pathlib import Path
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ROOT = os.getenv("MEME_ROOT", os.getenv("COLLAGE_ROOT", r"C:\Users\Kaan\Desktop\JUPITER_MATERIALS"))
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
DEFAULT_TARGET = "Memes"

DATA_DIR = PROJECT_ROOT / "data"
JOBS_FILE = DATA_DIR / "download_jobs.json"
ARCHIVE_FILE = DATA_DIR / "meme_download_archive.txt"
COOKIES_FILE = DATA_DIR / "cookies.txt"

_lock = threading.RLock()


# --------------------------------------------------------------------------- #
# Targets
# --------------------------------------------------------------------------- #

def _count_videos(folder: Path) -> int:
    try:
        return sum(1 for f in folder.iterdir() if f.is_file() and f.suffix.lower() in VIDEO_EXTS)
    except OSError:
        return 0


def list_targets(root: Optional[str] = None) -> Dict[str, Any]:
    root = root or DEFAULT_ROOT
    root_path = Path(root)
    targets = []
    if root_path.is_dir():
        for sub in sorted(p for p in root_path.iterdir() if p.is_dir()):
            targets.append({
                "name": sub.name,
                "path": str(sub),
                "count": _count_videos(sub),
            })
    return {
        "root": root,
        "targets": targets,
        "default": DEFAULT_TARGET,
        "has_cookies": COOKIES_FILE.is_file(),
    }


def resolve_target(name_or_path: Optional[str], root: Optional[str] = None) -> Path:
    """Accept a folder name (under root) or an absolute path."""
    value = (name_or_path or DEFAULT_TARGET).strip()
    p = Path(value)
    if p.is_absolute():
        p.mkdir(parents=True, exist_ok=True)
        return p
    root_path = Path(root or DEFAULT_ROOT)
    dest = root_path / value
    dest.mkdir(parents=True, exist_ok=True)
    return dest


def save_cookies(data: bytes) -> str:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    COOKIES_FILE.write_bytes(data)
    return str(COOKIES_FILE)


# --------------------------------------------------------------------------- #
# Job store
# --------------------------------------------------------------------------- #

def init_storage() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _lock:
        if not JOBS_FILE.exists():
            write_json(JOBS_FILE, [])


def load_jobs() -> List[Dict[str, Any]]:
    init_storage()
    with _lock:
        return read_json(JOBS_FILE, list)


def get_job(job_id: str) -> Optional[Dict[str, Any]]:
    for j in load_jobs():
        if j.get("id") == job_id:
            return j
    return None


def create_job(config: Dict[str, Any]) -> Dict[str, Any]:
    init_storage()
    job_id = f"dl_{int(time.time())}_{uuid.uuid4().hex[:12]}"
    job = {
        "id": job_id,
        "kind": "download",
        "status": "queued",
        "progress": 0,
        "current_stage": "Queued...",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "config": config,
        "results": [],
        "logs": ["[download] Job queued."],
        "error": None,
    }
    with _lock:
        jobs = load_jobs()
        jobs.insert(0, job)
        write_json(JOBS_FILE, jobs)
    return job


def update_job(job_id: str, **fields) -> Optional[Dict[str, Any]]:
    init_storage()
    with _lock:
        jobs = load_jobs()
        target = next((j for j in jobs if j.get("id") == job_id), None)
        if not target:
            return None
        if target.get("status") == "cancelled":
            return target
        if target.get("status") == "cancelling" and fields.get("status") == "completed":
            fields["status"] = "cancelled"
            fields["current_stage"] = "Cancelled. Finished files were kept."
        log_line = fields.pop("log_line", None)
        for k, v in fields.items():
            if k == "status" and target.get("status") == "cancelling" and v in ("queued", "processing"):
                continue
            target[k] = v
        if log_line:
            target.setdefault("logs", []).append(f"[{time.strftime('%H:%M:%S')}] {log_line}")
        target["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        write_json(JOBS_FILE, jobs)
        return target


def delete_job(job_id: str) -> bool:
    init_storage()
    with _lock:
        jobs = load_jobs()
        new = [j for j in jobs if j.get("id") != job_id]
        if len(new) != len(jobs):
            write_json(JOBS_FILE, new)
            return True
    return False


def recover_orphan_jobs() -> int:
    """Mark download jobs left running by a dead process as interrupted."""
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


# --------------------------------------------------------------------------- #
# URL helpers
# --------------------------------------------------------------------------- #

def normalize_urls(url: str, reels_only: bool = True) -> List[str]:
    """Expand a profile URL to its reels/shorts tab when requested."""
    u = (url or "").strip()
    if not u:
        return []
    if not u.startswith("http"):
        u = "https://" + u
    low = u.lower()
    if reels_only and "instagram.com" in low and "/reels" not in low and "/p/" not in low and "/reel/" not in low:
        u = u.rstrip("/") + "/reels/"
    return [u]


def _quality_format(quality: str) -> str:
    """Format selector that PREFERS H.264 + AAC.

    `merge_output_format: mp4` only sets the container, not the codecs: sites
    like Instagram serve VP9 DASH streams, and yt-dlp will happily put VP9 in an
    .mp4 — which WhatsApp, phones and most editors refuse to play. Preferring
    avc1/mp4a avoids that at the source.
    """
    q = (quality or "best").lower()
    if q in ("1080", "1080p"):
        cap = "[height<=1080]"
    elif q in ("720", "720p"):
        cap = "[height<=720]"
    else:
        cap = ""
    return (
        f"bv*[vcodec^=avc1]{cap}+ba[acodec^=mp4a]/"
        f"bv*[vcodec^=avc1]{cap}+ba/"
        f"bv*{cap}+ba/b"
    )


def _tool(name: str) -> str:
    return shutil.which(name) or name


def probe_codecs(path: str) -> Dict[str, str]:
    """Return {'v': vcodec, 'a': acodec} for a media file."""
    out = {"v": "", "a": ""}
    try:
        res = subprocess.run(
            [_tool("ffprobe"), "-v", "error", "-show_entries",
             "stream=codec_type,codec_name", "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=60,
            encoding="utf-8", errors="replace",
        )
        for line in (res.stdout or "").splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 2:
                codec, kind = parts[0], parts[1]
                if kind == "video" and not out["v"]:
                    out["v"] = codec
                elif kind == "audio" and not out["a"]:
                    out["a"] = codec
    except Exception:
        pass
    return out


def ensure_compatible(path: str, verbose: bool = True) -> bool:
    """Transcode to H.264 + AAC if the codecs aren't broadly playable.

    Returns True when the file was re-encoded. H.264/mp4 + AAC is what WhatsApp,
    CapCut, Premiere and every phone expect.
    """
    codecs = probe_codecs(path)
    if codecs["v"] in ("h264", "hevc"):
        return False
    tmp = path + ".compat.mp4"
    try:
        subprocess.run(
            [_tool("ffmpeg"), "-y", "-loglevel", "error", "-i", path,
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
             "-movflags", "+faststart", tmp],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        os.replace(tmp, path)
        if verbose:
            print(f"[downloader] re-encoded {os.path.basename(path)} "
                  f"{codecs['v']}->h264 for compatibility", flush=True)
        return True
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _final_path(ydl, info: Dict) -> Optional[str]:
    for key in ("filepath", "_filename"):
        p = info.get(key)
        if p and os.path.exists(p):
            return p
    try:
        base = ydl.prepare_filename(info)
    except Exception:
        base = None
    if base:
        stem, _ = os.path.splitext(base)
        for ext in (".mp4", ".mkv", ".webm", ".mov", ".m4v"):
            if os.path.exists(stem + ext):
                return stem + ext
        if os.path.exists(base):
            return base
    return None


# --------------------------------------------------------------------------- #
# Runner
# --------------------------------------------------------------------------- #

class _Collect:
    """Capture yt-dlp's messages so we can explain a no-op download."""

    def __init__(self):
        self.lines = []

    def debug(self, msg):
        if str(msg).startswith("[debug] "):
            return
        self.lines.append(str(msg))

    def info(self, msg):
        self.lines.append(str(msg))

    def warning(self, msg):
        self.lines.append("WARN " + str(msg))

    def error(self, msg):
        self.lines.append("ERR " + str(msg))

    def skipped_by_archive(self) -> bool:
        return any("already been recorded in the archive" in l for l in self.lines)

    def errors(self):
        return [l[4:].strip() for l in self.lines if l.startswith("ERR ")]


def _download_one(job_id: str, url: str, dest: Path, quality: str,
                  playlist_limit: int, index: int, total: int,
                  whatsapp_safe: bool = True, force: bool = False) -> Dict:
    import yt_dlp

    results: List[Dict] = []
    state = {"pct": 0}
    logger = _Collect()

    def hook(d):
        if d.get("status") == "downloading":
            total_bytes = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            got = d.get("downloaded_bytes") or 0
            frac = (got / total_bytes) if total_bytes else 0
            overall = int(((index - 1) + frac) / max(1, total) * 100)
            if overall != state["pct"] and overall % 2 == 0:
                state["pct"] = overall
                update_job(job_id, progress=min(99, overall),
                           current_stage=f"Downloading {index}/{total}: {d.get('_percent_str','').strip()}")

    opts = {
        "format": _quality_format(quality),
        "merge_output_format": "mp4",
        "outtmpl": str(dest / "%(title).60s [%(id)s].%(ext)s"),
        "restrictfilenames": False,
        "windowsfilenames": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "ignoreerrors": True,
        "retries": 3,
        "fragment_retries": 3,
        "socket_timeout": 30,
        "progress_hooks": [hook],
        "overwrites": False,
        "logger": logger,
        "postprocessors": [{"key": "FFmpegMetadata"}],
        # Many hosts (and yt-dlp's generic extractor) 403 a default request.
        "http_headers": {
            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                           "AppleWebKit/537.36 (KHTML, like Gecko) "
                           "Chrome/124.0.0.0 Safari/537.36"),
            "Accept-Language": "en-US,en;q=0.9",
        },
    }
    # "Force re-download" ignores the dedupe archive for this run.
    if not force:
        opts["download_archive"] = str(ARCHIVE_FILE)
    if playlist_limit and playlist_limit > 0:
        opts["playlistend"] = playlist_limit
    if COOKIES_FILE.is_file():
        opts["cookiefile"] = str(COOKIES_FILE)

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)

    entries = []
    if isinstance(info, dict):
        if info.get("entries"):
            entries = [e for e in info["entries"] if e]
        else:
            entries = [info]

    for e in entries:
        path = _final_path(ydl, e)
        if not path or not os.path.isfile(path):
            continue
        # Guarantee a broadly playable codec (WhatsApp / phones / editors).
        if whatsapp_safe:
            try:
                if ensure_compatible(path):
                    update_job(job_id, log_line=f"  re-encoded {os.path.basename(path)} to H.264")
            except Exception as ex:  # noqa: BLE001
                print(f"[downloader] compat re-encode failed: {ex}", flush=True)
        size = os.path.getsize(path) if os.path.exists(path) else 0
        results.append({
            "url": url,
            "file": os.path.basename(path),
            "path": path,
            "title": e.get("title") or os.path.basename(path),
            "size": size,
        })
    return {"results": results, "skipped": logger.skipped_by_archive(),
            "errors": logger.errors()}


def _run_job(job_id: str) -> None:
    job = get_job(job_id)
    if not job:
        return
    cfg = job.get("config") or {}
    urls: List[str] = cfg.get("urls") or []
    try:
        if not urls:
            raise RuntimeError("No links provided.")

        dest = resolve_target(cfg.get("target"))
        quality = cfg.get("quality") or "best"
        playlist_limit = int(cfg.get("playlist_limit") or 0)
        mode = (cfg.get("mode") or "single").lower()

        update_job(job_id, status="processing", progress=1,
                   current_stage=f"Preparing {len(urls)} link(s)...",
                   log_line=f"Target: {dest}")

        check_cancelled(sys.modules[__name__], job_id)
        all_results: List[Dict] = []
        skipped_any = False
        errors: List[str] = []
        total = len(urls)
        for i, url in enumerate(urls, 1):
            check_cancelled(sys.modules[__name__], job_id)
            update_job(job_id, current_stage=f"[{i}/{total}] {url[:70]}",
                       log_line=f"Fetching: {url[:100]}")
            try:
                res = _download_one(job_id, url, dest, quality,
                                    playlist_limit if mode == "bulk" else 0, i, total,
                                    whatsapp_safe=bool(cfg.get("whatsapp_safe", True)),
                                    force=bool(cfg.get("force", False)))
                got = res["results"]
                all_results.extend(got)
                skipped_any = skipped_any or res["skipped"]
                errors.extend(res["errors"])
                if res["skipped"] and not got:
                    update_job(job_id, log_line="  already downloaded before - skipped.")
                else:
                    update_job(job_id, results=all_results,
                               log_line=f"  -> {len(got)} file(s) saved.")
            except Exception as e:  # noqa: BLE001
                # One bad link (private / login-walled) must not kill the batch.
                errors.append(str(e))
                update_job(job_id, log_line=f"  ! failed: {str(e)[:160]}")

        check_cancelled(sys.modules[__name__], job_id)
        # Nothing saved is NOT always a failure: yt-dlp skips anything already
        # recorded in the download archive, so re-pasting a link you already
        # have is a legitimate no-op.
        if not all_results:
            if skipped_any:
                update_job(
                    job_id, status="completed", progress=100,
                    current_stage="Nothing new - already downloaded "
                                  "(tick Force re-download to fetch again).",
                    log_line="All links already in the archive; nothing to do.",
                )
                return
            msg = errors[-1] if errors else "Nothing downloaded (cookies / unsupported link?)."
            raise RuntimeError(msg)

        update_job(job_id, status="completed", progress=100,
                   current_stage=f"Done - {len(all_results)} file(s) saved to {dest.name}.",
                   results=all_results,
                   log_line="Batch complete.")

    except JobCancelled:
        update_job(job_id, status="cancelled", current_stage="Cancelled. Downloaded files were kept.",
                   log_line="Stopped at a safe boundary; downloaded files preserved.")
    except Exception as e:  # noqa: BLE001
        trace = traceback.format_exc()
        print(f"[downloader] {job_id} failed: {e}\n{trace}", flush=True)
        update_job(job_id, status="failed", error=str(e),
                   current_stage=f"Failed: {e}", log_line=f"CRITICAL ERROR: {e}")


def launch(job_id: str) -> None:
    DOWNLOAD_QUEUE.submit(sys.modules[__name__], job_id, _run_job)


__all__ = ["list_targets", "resolve_target", "normalize_urls", "save_cookies",
           "init_storage", "load_jobs", "get_job", "create_job", "update_job",
           "delete_job", "launch", "COOKIES_FILE", "DEFAULT_ROOT"]
