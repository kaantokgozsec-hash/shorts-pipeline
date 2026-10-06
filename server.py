"""Autonomous Shorts Studio - Unified Localhost Server.

Hosts:
- Interactive Dark Web Dashboard (http://localhost:8555)
- API key & configuration management (permanent disk persistence)
- Asynchronous background pipeline execution (F5 refresh resilient)
- In-browser HTML5 video streaming for generated shorts
- Webhook endpoints for n8n automation and OpenCode terminal triggers
"""

import os
import asyncio
import hashlib
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Literal

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import uvicorn
from fastapi import FastAPI, HTTPException, Request, UploadFile, File, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from shorts_generator import bgm_manager, caption_review, collage, collage_jobs, data_manager, meme_downloader, overlay, overlay_video, pipeline_runner, presets, preview
from shorts_generator import dubbing, dubbing_api
import motion_studio

app = FastAPI(
    title="Autonomous Shorts Studio API",
    version="2.1.0",
    description="Localhost server for YouTube Shorts generation, MediaPipe tracking, and key management",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def _fresh_studio_assets(request, call_next):
    """Force browsers to revalidate the UI on every load.

    index.html / JS / CSS are read from disk, but browsers happily reuse a
    cached copy after a dashboard restart, so new controls (e.g. Caption
    position, hook fields) silently do nothing. Starlette still answers
    conditional requests with a cheap 304; `no-cache` only forbids *unvalidated*
    reuse.
    """
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
OUTPUT_DIR = BASE_DIR / "output"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
app.include_router(motion_studio.router)
app.include_router(dubbing_api.router)


def _code_fingerprint() -> str:
    """Hash of the backend source files, to detect a stale running process.

    The HTML is read from disk on every request, but Python modules are only
    imported once at startup. If the .py files change while the server is
    running, the UI would look updated while the backend behaves like the old
    code. We compare this at request time against the value captured at startup.
    """
    h = hashlib.sha1()
    files = [BASE_DIR / "server.py", BASE_DIR / "motion_studio.py"] + sorted((BASE_DIR / "shorts_generator").rglob("*.py"))
    for p in files:
        try:
            st = p.stat()
            h.update(f"{p.relative_to(BASE_DIR)}:{st.st_mtime_ns}:{st.st_size}".encode())
        except OSError:
            continue
    return h.hexdigest()[:12]


START_CODE_FP = _code_fingerprint()
STARTED_AT = time.strftime("%Y-%m-%d %H:%M:%S")
_hardware_cache = {}


class SettingsPayload(BaseModel):
    llm_provider: Optional[str] = "deepseek"
    deepseek_api_key: Optional[str] = ""
    deepseek_model: Optional[str] = "deepseek-4.1-flash"
    deepseek_base_url: Optional[str] = "https://api.deepseek.com"
    gemini_api_key: Optional[str] = ""
    gemini_model: Optional[str] = "gemini-2.5-flash"
    openai_api_key: Optional[str] = ""
    openai_model: Optional[str] = "gpt-4o-mini"
    whisper_model: Optional[str] = "base"
    whisper_device: Optional[Literal["auto", "cpu", "cuda"]] = "cuda"
    smoothing_factor: Optional[float] = 0.08
    default_layout_mode: Optional[str] = "auto"
    default_aspect_ratio: Optional[str] = "9:16"
    default_num_clips: Optional[int] = 3
    overlay: Optional[Dict[str, Any]] = None
    overlays: Optional[List[Dict[str, Any]]] = None


class CreateJobRequest(BaseModel):
    url: str
    num_clips: int = Field(default=3, ge=1, le=50)
    aspect_ratio: str = Field(default="9:16", pattern=r"^[1-9]\d{0,2}:[1-9]\d{0,2}$")
    font_name: Optional[str] = None
    bgm_type: Optional[str] = "snowfall_ambient"
    bgm_volume: Optional[float] = Field(default=0.07, ge=0, le=1)
    bgm_start: Optional[float] = Field(default=0.0, ge=0)
    bgm_fade: Optional[float] = Field(default=0.6, ge=0, le=30)
    voice_name: Optional[str] = "en-US-AndrewMultilingualNeural"
    layout_mode: Optional[str] = "auto"
    caption_preset: Optional[str] = "classic"
    caption_size: Optional[int] = Field(default=None, ge=24, le=200)
    caption_color: Optional[str] = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    highlight_color: Optional[str] = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    punch_in: bool = True
    smoothing_factor: Optional[float] = Field(default=None, ge=0.02, le=0.3)
    force_analysis: bool = False
    direct_clip: bool = False
    caption_pos: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    headline_text: Optional[str] = Field(default=None, max_length=80)
    hook_text: Optional[str] = Field(default=None, max_length=200)
    review_captions: bool = False


@app.on_event("startup")
def startup():
    data_manager.init_storage()
    data_manager.load_settings()
    collage_jobs.init_storage()
    meme_downloader.init_storage()
    dubbing.init_storage()
    overlay_video.init_storage()
    try:
        motion_studio.ensure_started()
    except Exception as error:
        print(f"[startup] HyperFrames can be started from its tab: {error}", flush=True)
    # Worker threads don't survive a restart: anything still "processing"
    # was killed with the previous process and would hang the UI forever.
    for name, fn in (("clipper", data_manager.recover_orphan_jobs),
                     ("collage", collage_jobs.recover_orphan_jobs),
                     ("download", meme_downloader.recover_orphan_jobs),
                     ("dubbing", dubbing.recover_orphan_jobs),
                     ("overlay", overlay_video.recover_orphan_jobs)):
        try:
            n = fn()
            if n:
                print(f"[startup] marked {n} interrupted {name} job(s) as failed", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"[startup] {name} recovery failed: {e}", flush=True)


@app.get("/", response_class=HTMLResponse)
def serve_index():
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="static/index.html not found")
    return HTMLResponse(content=index_file.read_text(encoding="utf-8"))


class PreviewRequest(BaseModel):
    font_name: str = "The Bold Font"
    font_size: int = Field(default=72, ge=24, le=200)
    primary_color: str = "#FFFFFF"
    highlight_color: str = "#FFE600"
    headline_banner: str = "HUGE MISTAKE"
    caption_text: str = "this one change fixed everything"
    active_word: int = 2
    layout_mode: str = "auto"
    aspect_ratio: Literal["9:16", "4:5", "1:1"] = "9:16"
    caption_preset: str = "classic"
    caption_pos: Optional[float] = Field(default=None, ge=0.0, le=1.0)


class CollageJobRequest(BaseModel):
    mode: Literal["manual", "batch"] = "batch"
    top_path: Optional[str] = None
    bottom_path: Optional[str] = None
    top_folder: Optional[str] = "Memes"
    bottom_folder: Optional[str] = "Gameplays"
    count: int = Field(default=5, ge=1, le=100)
    top_muted: bool = False
    bottom_muted: bool = False
    main_slot: Literal["top", "bottom", "auto"] = "top"
    captions: bool = False
    fps: Literal[24, 25, 30, 50, 60] = 60
    split: float = Field(default=0.5, ge=0.2, le=0.8)
    randomize: Literal["none", "top", "bottom", "both"] = "bottom"
    include_wishlist: bool = False
    seed: Optional[int] = None


class DownloadJobRequest(BaseModel):
    urls: List[str] = Field(default_factory=list)
    pasted: Optional[str] = None            # raw textarea (one link per line)
    target: Optional[str] = "Memes"         # folder name under the materials root, or an absolute path
    quality: Literal["best", "1080", "720"] = "best"
    mode: Literal["single", "bulk"] = "single"
    playlist_limit: int = Field(default=0, ge=0, le=10000)
    reels_only: bool = True
    whatsapp_safe: bool = True              # guarantee H.264 + AAC (WhatsApp/editors)
    force: bool = False                     # ignore the dedupe archive (re-download)


@app.get("/api/fonts")
def get_fonts():
    """List the caption fonts available in fonts/."""
    return {"fonts": preview.list_fonts()}


@app.get("/api/presets")
def get_presets():
    """List the available caption styles."""
    return {"presets": presets.list_presets(), "default": presets.DEFAULT_PRESET}


@app.get("/api/overlays")
def get_overlays():
    """List the overlay images (JUPITER PNG folder + uploaded overlays)."""
    return {"overlays": overlay.list_overlays(), "canvas": {"width": 1080, "height": 1920}}


@app.post("/api/upload-overlay")
async def upload_overlay(file: UploadFile = File(...)):
    """Upload a new overlay image (PNG/WebP with transparency)."""
    ext = Path(file.filename or "").suffix.lower()
    if ext not in overlay.IMAGE_EXTS:
        raise HTTPException(status_code=400, detail=f"Unsupported image type {ext}. Use PNG/WebP.")
    try:
        content = await file.read()
        saved = overlay.save_overlay(file.filename, content)
        return {"status": "success", "overlay": saved}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to save overlay: {e}")


@app.get("/api/overlay-media/{filename}")
def overlay_media(filename: str):
    """Serve an overlay image for the Studio preview."""
    path = overlay.resolve_image(filename)
    if not path or not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Overlay image not found")
    media = {".png":"image/png", ".apng":"image/apng", ".gif":"image/gif", ".webp":"image/webp"}.get(Path(path).suffix.lower(), "image/png")
    return FileResponse(path=path, media_type=media, filename=os.path.basename(path))


@app.post("/api/preview-caption")
def preview_caption(req: PreviewRequest):
    """Render a real 1080x1920 still of the chosen caption style + framing."""
    try:
        png = preview.render_caption_preview(
            font_name=req.font_name,
            font_size=req.font_size,
            primary_color=req.primary_color,
            highlight_color=req.highlight_color,
            headline_banner=req.headline_banner,
            caption_text=req.caption_text,
            active_word=req.active_word,
            layout_mode=req.layout_mode,
            aspect_ratio=req.aspect_ratio,
            max_words=presets.get_preset(req.caption_preset)["max_words"],
            caption_pos=req.caption_pos,
        )
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Preview render failed: {e}")
    return Response(content=png, media_type="image/png",
                    headers={"Cache-Control": "no-store"})


@app.get("/api/system")
def get_system_status():
    """Report actual hardware, caching the subprocess probe for 30 seconds."""
    now = time.monotonic()
    if now - _hardware_cache.get("checked_at", -30) >= 30:
        gpu_name = None
        try:
            res = subprocess.run(
                ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                capture_output=True, text=True, check=True, timeout=3,
                encoding="utf-8", errors="replace",
            )
            gpu_name = res.stdout.strip().splitlines()[0] if res.stdout.strip() else None
        except (OSError, subprocess.SubprocessError):
            pass
        _hardware_cache.update(checked_at=now, gpu_name=gpu_name)
    return {
        "gpu_name": _hardware_cache.get("gpu_name"),
        "cuda_available": bool(_hardware_cache.get("gpu_name")),
        "ffmpeg_path": shutil.which("ffmpeg"),
        "ffprobe_path": shutil.which("ffprobe"),
        "disk_free_bytes": shutil.disk_usage(OUTPUT_DIR).free,
        "output_directory": str(OUTPUT_DIR),
        "started_at": STARTED_AT,
        "code_stale": _code_fingerprint() != START_CODE_FP,
    }


@app.get("/api/settings")
def get_settings():
    return data_manager.load_settings()


@app.post("/api/settings")
def update_settings(payload: SettingsPayload):
    updated = data_manager.save_settings(payload.model_dump(exclude_unset=True))
    return {"status": "success", "settings": updated}


@app.post("/api/test-llm")
def test_llm_connection(payload: SettingsPayload):
    try:
        from openai import OpenAI
        import uuid

        current_settings = data_manager.load_settings()
        provider = payload.llm_provider or current_settings.get("llm_provider", "deepseek")
        if provider == "gemini":
            from google import genai
            key = payload.gemini_api_key or current_settings.get("gemini_api_key", "")
            if not key:
                return {"status": "error", "message": "Enter a Gemini API key first."}
            model = payload.gemini_model or current_settings.get("gemini_model", "gemini-2.5-flash")
            with genai.Client(api_key=key, http_options={"timeout": 15000}) as client:
                reply = client.models.generate_content(model=model, contents="Respond with OK")
            return {"status": "ok", "message": f"Connected to {model}: {(reply.text or 'OK').strip()}"}
        if provider == "openai":
            key = payload.openai_api_key or current_settings.get("openai_api_key", "")
            if not key:
                return {"status": "error", "message": "Enter an OpenAI API key first."}
            model = payload.openai_model or current_settings.get("openai_model", "gpt-4o-mini")
            with OpenAI(api_key=key, timeout=15.0, max_retries=0) as client:
                reply = client.chat.completions.create(model=model, messages=[{"role": "user", "content": "Respond with OK"}])
            return {"status": "ok", "message": f"Connected to {model}: {reply.choices[0].message.content or 'OK'}"}
        api_key = (payload.deepseek_api_key or current_settings.get("deepseek_api_key", "")).strip()
        base_url = (payload.deepseek_base_url or current_settings.get("deepseek_base_url", "")).strip()
        model = (payload.deepseek_model or current_settings.get("deepseek_model", "deepseek-v4.1-flash")).strip()

        # Auto-route OpenCode keys (oc_sk_...) to OpenCode Go endpoint
        if api_key.startswith("oc_sk_") and ("opencode" not in base_url):
            base_url = "https://opencode.ai/zen/go/v1"

        if not base_url:
            base_url = "https://api.deepseek.com"

        if not api_key:
            return {"status": "error", "message": "API Key field is empty! Please paste your key."}

        base_url = base_url.rstrip("/")
        default_headers = {}
        if "opencode" in base_url:
            if "go" not in base_url:
                base_url = "https://opencode.ai/zen/go/v1"
            default_headers["x-opencode-session"] = str(uuid.uuid4())
            if model in ("deepseek-4.1-flash", "deepseek-chat", ""):
                model = "deepseek-v4.1-flash"

        client = OpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=15.0,
            default_headers=default_headers if default_headers else None,
        )
        res = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": "Respond with OK"}],
            max_tokens=60,
        )

        if isinstance(res, str):
            return {
                "status": "error",
                "message": (
                    f"Server returned plain text instead of OpenAI-compatible JSON: '{res}'. "
                    "Make sure your Base URL is set to https://opencode.ai/zen/go/v1"
                ),
            }

        msg = res.choices[0].message
        reply = (msg.content or getattr(msg, "reasoning_content", "") or "OK").strip()
        return {"status": "ok", "message": f"Successfully connected to {model}! API replied: '{reply}'"}
    except Exception as e:
        err = str(e)
        if "402" in err or "insufficient" in err.lower():
            return {
                "status": "error",
                "message": (
                    "OpenCode Error 402 (Insufficient Account Funds): Your key connected to OpenCode Zen successfully, "
                    "but OpenCode's external API requires pay-as-you-go credits (the $10/mo Go plan is restricted to their interactive CLI). "
                    "To fix this immediately for $0, switch LLM Provider to 'Gemini' (100% free) or use a direct key from platform.deepseek.com."
                ),
            }
        if "permission" in err.lower() or "403" in err:
            return {
                "status": "error",
                "message": (
                    "Permission Denied (403): Your key lacks 'inference' permissions. "
                    "Make sure your OpenCode key has 'Inference / Model Access' enabled, not just management permissions. "
                    f"Details: {err}"
                ),
            }
        return {"status": "error", "message": f"Connection test failed: {err}"}



@app.get("/api/jobs")
def list_jobs(log_limit: int = Query(default=100, ge=0, le=1000)):
    return _recent_logs(_decorate_jobs(data_manager.load_jobs() + motion_studio.library_jobs() + dubbing.library_jobs()), log_limit)


ACTIVE_STATUSES = {"queued", "processing", "cancelling"}


def _recent_logs(jobs, limit):
    for job in jobs:
        logs = job.get("logs") or []
        job["log_count"] = len(logs)
        job["logs"] = logs[-limit:] if limit else []
    return jobs


def _require_job(store, job_id, inactive=False):
    job = store.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if inactive and job.get("status") in ACTIVE_STATUSES:
        raise HTTPException(status_code=409, detail="This job is still active. Cancel it and wait for it to stop first.")
    return job


def _cancel_job(store, job_id):
    with store._lock:
        job = _require_job(store, job_id)
        if job.get("status") == "cancelled":
            return job
        if job.get("status") == "awaiting_review":
            if store is data_manager:
                caption_review.discard(job_id)
            return store.update_job(
                job_id, status="cancelled",
                stage="Cancelled while waiting for caption review.",
                log_line="Cancelled before render; the reviewed captions were discarded.",
            )
        if job.get("status") not in ACTIVE_STATUSES:
            raise HTTPException(status_code=409, detail="This job has already finished.")
        queued = job["status"] == "queued"
        fields = {"status": "cancelled" if queued else "cancelling",
                  "log_line": "Cancellation requested. Existing media will be kept."}
        stage = "Cancelled before execution." if queued else "Stopping after the current stage; finished files will be kept."
        fields["stage" if store is data_manager else "current_stage"] = stage
        return store.update_job(job_id, **fields)


@app.post("/api/jobs/{job_id}/cancel")
def cancel_clip_job(job_id: str):
    return _cancel_job(data_manager, job_id)


@app.post("/api/jobs/{job_id}/retry")
def retry_clip_job(job_id: str):
    with data_manager._lock:
        old = _require_job(data_manager, job_id, inactive=True)
        options = CreateJobRequest(**{k: v for k, v in old.items() if k in CreateJobRequest.model_fields})
        return enqueue_job(options)


class CaptionEditRequest(BaseModel):
    revision: str = Field(min_length=1, max_length=100)
    clips: List[Dict[str, Any]] = Field(max_length=50)


@app.get("/api/jobs/{job_id}/captions")
def read_caption_review(job_id: str):
    _require_job(data_manager, job_id)
    data = caption_review.load(job_id)
    if not data:
        raise HTTPException(status_code=409, detail="Captions are not ready for review yet.")
    return caption_review.public(data)


@app.put("/api/jobs/{job_id}/captions")
def save_caption_review(job_id: str, payload: CaptionEditRequest):
    _require_job(data_manager, job_id)
    try:
        data = caption_review.apply_edits(job_id, payload.revision, payload.clips)
    except caption_review.RevisionMismatch as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except (ValueError, TypeError, KeyError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return caption_review.public(data)


@app.post("/api/jobs/{job_id}/approve")
def approve_caption_review(job_id: str):
    with data_manager._lock:
        job = _require_job(data_manager, job_id)
        if job.get("status") != "awaiting_review":
            raise HTTPException(status_code=409, detail="This job is not waiting for caption review.")
        if not caption_review.load(job_id):
            raise HTTPException(status_code=409, detail="The caption review data is missing. Re-run the job.")
        updated = data_manager.update_job(
            job_id, status="queued", captions_approved=True, progress=72,
            stage="Captions approved - queued for render...",
            log_line="Captions approved; rendering with the reviewed text.",
        )
    pipeline_runner.launch_job_in_background(job_id)
    return updated


@app.post("/api/collage/jobs/{job_id}/cancel")
def cancel_collage_job(job_id: str):
    return _cancel_job(collage_jobs, job_id)


@app.post("/api/collage/jobs/{job_id}/retry")
def retry_collage_job(job_id: str):
    with collage_jobs._lock:
        old = _require_job(collage_jobs, job_id, inactive=True)
        job = collage_jobs.create_job(CollageJobRequest(**old["config"]).model_dump())
        collage_jobs.launch(job["id"])
        return job


@app.post("/api/downloader/jobs/{job_id}/cancel")
def cancel_download_job(job_id: str):
    return _cancel_job(meme_downloader, job_id)


@app.post("/api/downloader/jobs/{job_id}/retry")
def retry_download_job(job_id: str):
    with meme_downloader._lock:
        old = _require_job(meme_downloader, job_id, inactive=True)
        job = meme_downloader.create_job(old["config"])
        meme_downloader.launch(job["id"])
        return job


def _decorate_jobs(jobs):
    """Tag each short with whether its file still exists on disk.

    Old jobs can point at clips that were deleted; the UI hides those instead
    of requesting a missing file and spamming 404s.
    """
    for job in jobs:
        for short in job.get("shorts") or []:
            name = short.get("filename")
            directory = dubbing.OUTPUT_DIR if job.get("source") == "dubbing" else OUTPUT_DIR
            short["exists"] = bool(name) and (directory / os.path.basename(name)).is_file()
    return jobs


@app.get("/api/jobs/{job_id}")
def read_job(job_id: str):
    job = data_manager.get_job(job_id) or next((item for item in motion_studio.library_jobs() if item.get('id') == job_id), None)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return _decorate_jobs([job])[0]


@app.post("/api/jobs")
def enqueue_job(req: CreateJobRequest):
    if not req.url or not req.url.strip():
        raise HTTPException(status_code=400, detail="Video URL or path is required")

    style = presets.get_preset(req.caption_preset)
    job = data_manager.create_job(
        url=req.url.strip(),
        num_clips=req.num_clips,
        aspect_ratio=req.aspect_ratio,
        font_name=req.font_name or style["font_name"],
        bgm_type=req.bgm_type or "snowfall_ambient",
        bgm_volume=req.bgm_volume if req.bgm_volume is not None else 0.07,
        bgm_start=req.bgm_start or 0.0,
        bgm_fade=req.bgm_fade if req.bgm_fade is not None else 0.6,
        voice_name=req.voice_name or "en-US-AndrewMultilingualNeural",
        layout_mode=req.layout_mode or "auto",
        caption_preset=req.caption_preset or "classic",
        caption_size=req.caption_size or style["font_size"],
        caption_color=req.caption_color or style["caption_color"],
        highlight_color=req.highlight_color or style["highlight_color"],
        punch_in=req.punch_in,
        smoothing_factor=req.smoothing_factor,
        force_analysis=req.force_analysis,
        direct_clip=req.direct_clip,
        caption_pos=req.caption_pos,
        headline_text=req.headline_text,
        hook_text=req.hook_text,
        review_captions=req.review_captions,
    )
    pipeline_runner.launch_job_in_background(job["id"])
    return job


@app.delete("/api/jobs/{job_id}")
def remove_job(job_id: str):
    _require_job(data_manager, job_id, inactive=True)
    success = data_manager.delete_job(job_id)
    if not success:
        raise HTTPException(status_code=404, detail="Job not found")
    caption_review.discard(job_id)
    return {"status": "deleted", "id": job_id}


# --------------------------------------------------------------------------- #
# Overlay Video: exact video in, overlay preset out (no captions, no crop)
# --------------------------------------------------------------------------- #

class OverlayVideoRequest(BaseModel):
    path: str = Field(min_length=1, max_length=4096)


def _overlay_video_specs() -> List[Dict[str, Any]]:
    return overlay.specs_from_settings(data_manager.load_settings())


@app.post("/api/overlay-video/upload")
async def upload_overlay_video(file: UploadFile = File(...)):
    overlay_video.init_storage()
    suffix = Path(file.filename or "video.mp4").suffix.lower()
    if suffix not in overlay_video.VIDEO_EXTS:
        raise HTTPException(status_code=400, detail="Unsupported video type (mp4, mov, mkv, webm, avi).")
    destination = overlay_video.UPLOAD_DIR / (uuid.uuid4().hex + suffix)
    size = 0
    try:
        with destination.open("wb") as output:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > 8 * 1024 ** 3:
                    raise HTTPException(status_code=413, detail="Video is too large (8 GB limit).")
                output.write(chunk)
        if not size:
            raise HTTPException(status_code=400, detail="The uploaded file is empty.")
        try:
            media = await asyncio.to_thread(overlay_video.validate_source, str(destination))
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        job = overlay_video.create_job(str(destination), Path(file.filename or destination.name).name,
                                       _overlay_video_specs(), media)
        overlay_video.launch(job["id"])
        return overlay_video.public(job)
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    finally:
        await file.close()


@app.post("/api/overlay-video")
def create_overlay_video(payload: OverlayVideoRequest):
    source = Path(payload.path.strip().strip('"')).expanduser()
    if not source.is_file():
        raise HTTPException(status_code=404, detail="That video file does not exist.")
    try:
        media = overlay_video.validate_source(str(source))
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    job = overlay_video.create_job(str(source.resolve()), source.name, _overlay_video_specs(), media)
    overlay_video.launch(job["id"])
    return overlay_video.public(job)


@app.get("/api/overlay-video/jobs")
def overlay_video_jobs():
    return [overlay_video.public(job) for job in overlay_video.load_jobs()[:20]]


@app.get("/api/overlay-video/jobs/{job_id}")
def overlay_video_job(job_id: str):
    job = overlay_video.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Overlay job not found")
    return overlay_video.public(job)


@app.delete("/api/overlay-video/jobs/{job_id}")
def delete_overlay_video_job(job_id: str):
    _require_job(overlay_video, job_id, inactive=True)
    overlay_video.discard(job_id)
    return {"status": "deleted", "id": job_id}


@app.post("/api/overlay-video/jobs/{job_id}/cancel")
def cancel_overlay_video_job(job_id: str):
    return _cancel_job(overlay_video, job_id)


@app.get("/api/overlay-video/media/{filename}")
def overlay_video_media(filename: str):
    if Path(filename).name != filename:
        raise HTTPException(status_code=404, detail="Output not found")
    if not any(job.get("filename") == filename for job in overlay_video.load_jobs()):
        raise HTTPException(status_code=404, detail="Output not found")
    path = overlay_video.OUTPUT_DIR / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Output no longer exists")
    media = {".mp4": "video/mp4", ".mov": "video/quicktime",
             ".mkv": "video/x-matroska", ".webm": "video/webm"}.get(path.suffix.lower(), "video/mp4")
    return FileResponse(str(path), media_type=media, filename=filename)


@app.get("/api/bgm-tracks")
def get_bgm_tracks():
    """List all available background music tracks from assets/bgm."""
    return bgm_manager.list_bgm_tracks()


@app.get("/api/bgm-media/{filename}")
def bgm_media(filename: str):
    """Stream a BGM track for the in-UI preview player."""
    path = bgm_manager.resolve_bgm_file(filename)
    if not path or not path.is_file():
        raise HTTPException(status_code=404, detail="BGM track not found")
    kind = {".wav": "audio/wav", ".m4a": "audio/mp4", ".aac": "audio/aac",
            ".ogg": "audio/ogg"}.get(path.suffix.lower(), "audio/mpeg")
    return FileResponse(path=str(path), media_type=kind, filename=path.name)


@app.post("/api/upload-bgm")
async def upload_bgm(file: UploadFile = File(...)):
    """Upload a new custom audio track into assets/bgm."""
    ext = Path(file.filename or "").suffix.lower()
    if ext not in bgm_manager.SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported format {ext}. Supported formats: {sorted(list(bgm_manager.SUPPORTED_EXTENSIONS))}"
        )

    try:
        content = await file.read()
        return {
            "status": "success",
            "track": bgm_manager.save_uploaded_track(file.filename, content),
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to save audio file: {e}")


@app.post("/api/open-bgm-folder")
def open_bgm_folder():
    """Open assets/bgm directly in Windows File Explorer."""
    try:
        bgm_manager.open_bgm_folder_in_explorer()
        return {"status": "opened", "path": str(bgm_manager.BGM_DIR.resolve())}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/media/{filename}")
def stream_media(filename: str):
    safe_name = os.path.basename(filename)
    file_path = OUTPUT_DIR / safe_name
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(status_code=404, detail="Media file not found")
    return FileResponse(path=str(file_path), media_type="video/mp4", filename=safe_name)


@app.post("/api/open-folder")
def open_folder():
    """Open Windows Explorer directly to the output folder."""
    try:
        os.startfile(str(OUTPUT_DIR))
        return {"status": "opened", "path": str(OUTPUT_DIR)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# --------------------------------------------------------------------------- #
# Collage tool — split-screen brainrot builder (separate from the clipper)
# --------------------------------------------------------------------------- #

@app.get("/api/collage/materials")
def collage_materials():
    """List the source folders and videos under the materials root."""
    return collage.list_materials()


@app.get("/api/collage/jobs")
def collage_list_jobs(log_limit: int = Query(default=100, ge=0, le=1000)):
    jobs = collage_jobs.load_jobs()
    for job in jobs:
        for result in job.get("results") or []:
            result["exists"] = bool(result.get("filename")) and (collage_jobs.OUTPUT_DIR / os.path.basename(result["filename"])).is_file()
    return _recent_logs(jobs, log_limit)


@app.get("/api/collage/jobs/{job_id}")
def collage_read_job(job_id: str):
    job = collage_jobs.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Collage job not found")
    return job


@app.post("/api/collage/jobs")
def collage_create_job(req: CollageJobRequest):
    if req.mode == "manual" and (not req.top_path or not req.bottom_path):
        raise HTTPException(status_code=400, detail="Manual mode needs a top and a bottom video.")
    job = collage_jobs.create_job(req.model_dump())
    collage_jobs.launch(job["id"])
    return job


@app.delete("/api/collage/jobs/{job_id}")
def collage_delete_job(job_id: str):
    _require_job(collage_jobs, job_id, inactive=True)
    if not collage_jobs.delete_job(job_id):
        raise HTTPException(status_code=404, detail="Collage job not found")
    return {"status": "deleted", "id": job_id}


@app.get("/api/collage/media/{filename}")
def collage_media(filename: str):
    safe = os.path.basename(filename)
    path = collage_jobs.OUTPUT_DIR / safe
    if not path.exists() or not path.is_file():
        raise HTTPException(status_code=404, detail="Collage file not found")
    return FileResponse(path=str(path), media_type="video/mp4", filename=safe)


@app.post("/api/collage/open-folder")
def collage_open_folder():
    try:
        os.startfile(str(collage_jobs.OUTPUT_DIR))
        return {"status": "opened", "path": str(collage_jobs.OUTPUT_DIR)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# --------------------------------------------------------------------------- #
# Meme Downloader — keep the material folders stocked
# --------------------------------------------------------------------------- #

@app.get("/api/downloader/targets")
def downloader_targets():
    """List the folders that downloads can be stored into."""
    return meme_downloader.list_targets()


@app.get("/api/downloader/jobs")
def downloader_list_jobs(log_limit: int = Query(default=100, ge=0, le=1000)):
    return _recent_logs(meme_downloader.load_jobs(), log_limit)


@app.get("/api/downloader/jobs/{job_id}")
def downloader_read_job(job_id: str):
    job = meme_downloader.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Download job not found")
    return job


@app.post("/api/downloader/jobs")
def downloader_create_job(req: DownloadJobRequest):
    urls = [u.strip() for u in (req.urls or []) if u and u.strip()]
    if req.pasted:
        urls += [line.strip() for line in req.pasted.splitlines() if line.strip()]
    if not urls:
        raise HTTPException(status_code=400, detail="Paste at least one link.")
    if req.mode == "bulk":
        expanded = []
        for u in urls:
            expanded.extend(meme_downloader.normalize_urls(u, req.reels_only))
        urls = expanded
    job = meme_downloader.create_job({
        "urls": urls,
        "target": req.target or "Memes",
        "quality": req.quality or "best",
        "mode": req.mode or "single",
        "playlist_limit": req.playlist_limit or 0,
        "whatsapp_safe": req.whatsapp_safe,
        "force": req.force,
    })
    meme_downloader.launch(job["id"])
    return job


@app.delete("/api/downloader/jobs/{job_id}")
def downloader_delete_job(job_id: str):
    _require_job(meme_downloader, job_id, inactive=True)
    if not meme_downloader.delete_job(job_id):
        raise HTTPException(status_code=404, detail="Download job not found")
    return {"status": "deleted", "id": job_id}


@app.post("/api/downloader/cookies")
async def downloader_upload_cookies(file: UploadFile = File(...)):
    """Save a browser-exported cookies.txt (needed for Instagram / private TikTok)."""
    try:
        content = await file.read()
        path = meme_downloader.save_cookies(content)
        return {"status": "success", "path": path}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to save cookies: {e}")


@app.post("/api/downloader/open-folder")
def downloader_open_folder(target: Optional[str] = None):
    try:
        folder = meme_downloader.resolve_target(target)
        os.startfile(str(folder))
        return {"status": "opened", "path": str(folder)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


if __name__ == "__main__":
    uvicorn.run("server:app", host="127.0.0.1", port=8555, reload=False)
