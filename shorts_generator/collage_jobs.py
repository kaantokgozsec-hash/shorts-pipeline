"""Persistent job store + background runner for the Collage tool.

Deliberately separate from `data_manager` / `pipeline_runner` so the main
clipper is untouched. Jobs live in `data/collage_jobs.json`; rendered files go
to `output/collage/`.
"""

from __future__ import annotations

import os
import sys
import threading
import time
import traceback
import uuid

from .storage import read_json, write_json
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import collage
from .concurrency import MEDIA_QUEUE, JobCancelled, check_cancelled

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
JOBS_FILE = DATA_DIR / "collage_jobs.json"
OUTPUT_DIR = Path(__file__).resolve().parent.parent / "output" / "collage"

_lock = threading.RLock()


def init_storage() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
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
    job_id = f"col_{int(time.time())}_{uuid.uuid4().hex[:12]}"
    job = {
        "id": job_id,
        "kind": "collage",
        "status": "queued",
        "progress": 0,
        "current_stage": "Queued…",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "config": config,
        "results": [],
        "logs": ["[collage] Job queued."],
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
    """Mark collage jobs left running by a dead process as interrupted."""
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
# Runner
# --------------------------------------------------------------------------- #

def _resolve_pairs(cfg: Dict[str, Any]) -> List[Dict]:
    """Turn the job config into a concrete list of (top, bottom) pairs."""
    mode = (cfg.get("mode") or "batch").lower()

    if mode == "manual":
        if not cfg.get("top_path") or not cfg.get("bottom_path"):
            raise RuntimeError("Manual mode needs both a top and a bottom video.")
        return [{
            "top": {"path": cfg["top_path"], "name": os.path.basename(cfg["top_path"])},
            "bottom": {"path": cfg["bottom_path"], "name": os.path.basename(cfg["bottom_path"])},
        }]

    materials = collage.list_materials()
    by_name = {f["name"].lower(): f["videos"] for f in materials["folders"]}

    top_folder = cfg.get("top_folder") or "Memes"
    bottom_folder = cfg.get("bottom_folder") or "Gameplays"
    tops = list(by_name.get(top_folder.lower(), []))
    bottoms = list(by_name.get(bottom_folder.lower(), []))

    # Optionally fold the Wishlist Videos folder into the top pool. If it is
    # empty (the usual case), nothing changes.
    if cfg.get("include_wishlist"):
        tops += list(by_name.get("wishlist videos", []))

    if not tops or not bottoms:
        raise RuntimeError(
            f"No videos found. Top folder '{top_folder}' has {len(tops)}, "
            f"bottom folder '{bottom_folder}' has {len(bottoms)}."
        )

    count = max(1, int(cfg.get("count") or 5))
    return collage.plan_pairs(tops, bottoms, count, seed=cfg.get("seed"))


def _run_job(job_id: str) -> None:
    job = get_job(job_id)
    if not job:
        return
    cfg = job.get("config") or {}

    try:
        update_job(job_id, status="processing", progress=2,
                   current_stage="Planning collage pairs…",
                   log_line="Planning sources…")
        check_cancelled(sys.modules[__name__], job_id)
        pairs = _resolve_pairs(cfg)
        if not pairs:
            raise RuntimeError("No sources available to build a collage.")

        update_job(job_id, progress=5,
                   current_stage=f"Building {len(pairs)} collage(s)…",
                   log_line=f"{len(pairs)} pair(s) ready.")

        results: List[Dict[str, Any]] = []
        total = len(pairs)
        for i, pair in enumerate(pairs, 1):
            check_cancelled(sys.modules[__name__], job_id)
            top = pair["top"]
            bottom = pair["bottom"]
            out_name = f"{job_id}_{i:02d}.mp4"
            out_path = str(OUTPUT_DIR / out_name)

            update_job(
                job_id,
                progress=5 + int((i - 1) / total * 92),
                current_stage=f"Rendering collage {i}/{total}…",
                log_line=f"#{i}: {top.get('name','?')} + {bottom.get('name','?')}",
            )

            collage.build_collage(
                top["path"], bottom["path"], out_path,
                top_muted=bool(cfg.get("top_muted")),
                bottom_muted=bool(cfg.get("bottom_muted")),
                main_slot=cfg.get("main_slot") or "top",
                captions=bool(cfg.get("captions")),
                fps=int(cfg.get("fps") or collage.DEFAULT_FPS),
                split=float(cfg.get("split") or 0.5),
                randomize=cfg.get("randomize") or "bottom",
            )

            pr = collage.probe_media(out_path)

            # Fixed screen overlay(s) - applied after the collage is composited.
            try:
                from . import data_manager as _dm
                from .overlay import apply_overlay_in_place as _apply_ov, specs_from_settings as _ov_specs
                ov_specs = _ov_specs(_dm.load_settings())
                if any(s.get("enabled") and s.get("image") for s in ov_specs):
                    _apply_ov(out_path, ov_specs)
                    update_job(job_id, log_line=f"Applied {len(ov_specs)} overlay(s) to #{i}.")
                    pr = collage.probe_media(out_path)
            except Exception as e:  # noqa: BLE001
                print(f"[collage] overlay failed: {e}", flush=True)

            results.append({
                "index": i,
                "filename": out_name,
                "path": out_path,
                "top_name": os.path.basename(top.get("path", "")),
                "bottom_name": os.path.basename(bottom.get("path", "")),
                "duration": round(pr["duration"], 2),
                "file_size": os.path.getsize(out_path) if os.path.exists(out_path) else 0,
            })
            update_job(job_id, results=results, progress=5 + int(i / total * 92),
                       log_line=f"Collage #{i} done ({results[-1]['file_size']:,} bytes).")

        check_cancelled(sys.modules[__name__], job_id)
        update_job(job_id, status="completed", progress=100,
                   current_stage=f"Done — {len(results)} collage(s) ready.",
                   results=results, log_line="All collages rendered.")

    except JobCancelled:
        update_job(job_id, status="cancelled", current_stage="Cancelled. Finished collages were kept.",
                   log_line="Stopped at a safe boundary; finished files preserved.")
    except Exception as e:  # noqa: BLE001
        trace = traceback.format_exc()
        print(f"[collage_jobs] {job_id} failed: {e}\n{trace}", flush=True)
        update_job(job_id, status="failed", error=str(e),
                   current_stage=f"Failed: {e}", log_line=f"CRITICAL ERROR: {e}")



def launch(job_id: str) -> None:
    MEDIA_QUEUE.submit(sys.modules[__name__], job_id, _run_job)


__all__ = ["init_storage", "load_jobs", "get_job", "create_job", "update_job",
           "delete_job", "launch", "OUTPUT_DIR"]
