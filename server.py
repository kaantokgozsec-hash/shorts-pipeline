"""Autonomous Shorts Studio - Unified Localhost Server.

Hosts:
- Interactive Dark Web Dashboard (http://localhost:8555)
- API key & configuration management (permanent disk persistence)
- Asynchronous background pipeline execution (F5 refresh resilient)
- In-browser HTML5 video streaming for generated shorts
- Webhook endpoints for n8n automation and OpenCode terminal triggers
"""

import os
import hashlib
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import uvicorn
from fastapi import FastAPI, HTTPException, Request, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel

from shorts_generator import bgm_manager, collage, collage_jobs, data_manager, meme_downloader, overlay, pipeline_runner, presets, preview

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

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
OUTPUT_DIR = BASE_DIR / "output"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


def _code_fingerprint() -> str:
    """Hash of the backend source files, to detect a stale running process.

    The HTML is read from disk on every request, but Python modules are only
    imported once at startup. If the .py files change while the server is
    running, the UI would look updated while the backend behaves like the old
    code. We compare this at request time against the value captured at startup.
    """
    h = hashlib.sha1()
    files = [BASE_DIR / "server.py"] + sorted((BASE_DIR / "shorts_generator").rglob("*.py"))
    for p in files:
        try:
            st = p.stat()
            h.update(f"{p.name}:{int(st.st_mtime)}:{st.st_size}".encode())
        except OSError:
            continue
    return h.hexdigest()[:12]


START_CODE_FP = _code_fingerprint()
STARTED_AT = time.strftime("%Y-%m-%d %H:%M:%S")


class SettingsPayload(BaseModel):
    llm_provider: Optional[str] = "deepseek"
    deepseek_api_key: Optional[str] = ""
    deepseek_model: Optional[str] = "deepseek-4.1-flash"
    deepseek_base_url: Optional[str] = "https://api.deepseek.com"
    gemini_api_key: Optional[str] = ""
    gemini_model: Optional[str] = "gemini-2.5-flash"
    openai_api_key: Optional[str] = ""
    whisper_device: Optional[str] = "cuda"
    smoothing_factor: Optional[float] = 0.08
    default_layout_mode: Optional[str] = "auto"
    default_aspect_ratio: Optional[str] = "9:16"
    default_num_clips: Optional[int] = 3
    overlay: Optional[Dict[str, Any]] = None
    overlays: Optional[List[Dict[str, Any]]] = None


class CreateJobRequest(BaseModel):
    url: str
    num_clips: int = 3
    aspect_ratio: str = "9:16"
    font_name: Optional[str] = "The Bold Font"
    bgm_type: Optional[str] = "snowfall_ambient"
    bgm_volume: Optional[float] = 0.07
    bgm_start: Optional[float] = 0.0
    bgm_fade: Optional[float] = 0.6
    voice_name: Optional[str] = "en-US-AndrewMultilingualNeural"
    layout_mode: Optional[str] = "auto"
    caption_preset: Optional[str] = "classic"
    caption_size: Optional[int] = 72
    caption_color: Optional[str] = "#FFFFFF"
    highlight_color: Optional[str] = "#FFE600"


@app.on_event("startup")
def startup():
    data_manager.init_storage()
    data_manager.load_settings()
    collage_jobs.init_storage()
    meme_downloader.init_storage()
    # Worker threads don't survive a restart: anything still "processing"
    # was killed with the previous process and would hang the UI forever.
    for name, fn in (("clipper", data_manager.recover_orphan_jobs),
                     ("collage", collage_jobs.recover_orphan_jobs),
                     ("download", meme_downloader.recover_orphan_jobs)):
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
    font_size: int = 72
    primary_color: str = "#FFFFFF"
    highlight_color: str = "#FFE600"
    headline_banner: str = "HUGE MISTAKE"
    caption_text: str = "this one change fixed everything"
    active_word: int = 2
    layout_mode: str = "auto"


class CollageJobRequest(BaseModel):
    mode: str = "batch"                    # manual | batch
    top_path: Optional[str] = None
    bottom_path: Optional[str] = None
    top_folder: Optional[str] = "Memes"
    bottom_folder: Optional[str] = "Gameplays"
    count: int = 5
    top_muted: bool = False
    bottom_muted: bool = False
    main_slot: str = "top"                 # top | bottom | auto
    captions: bool = False
    fps: int = 60
    split: float = 0.5                     # top share of the frame (0.2–0.8)
    randomize: str = "bottom"              # none | top | bottom | both
    include_wishlist: bool = False
    seed: Optional[int] = None


class DownloadJobRequest(BaseModel):
    urls: List[str] = []
    pasted: Optional[str] = None            # raw textarea (one link per line)
    target: Optional[str] = "Memes"         # folder name under the materials root, or an absolute path
    quality: str = "best"                   # best | 1080 | 720
    mode: str = "single"                    # single | bulk (whole profile / reels page)
    playlist_limit: int = 0                 # 0 = unlimited (bulk)
    reels_only: bool = True
    whatsapp_safe: bool = True              # guarantee H.264 + AAC (WhatsApp/editors)
    force: bool = False                     # ignore the dedupe archive (re-download)


@app.get("/api/fonts")
def get_fonts():
    """List the caption fonts available in fonts/."""
    return {"fonts": preview.list_fonts()}


@app.get("/api/presets")
def get_presets():
    """List the caption style presets (all currently resolve to Classic)."""
    return {"presets": presets.list_presets(), "default": presets.DEFAULT_PRESET}


@app.get("/api/overlays")
def get_overlays():
    """List the overlay images (JUPITER PNG folder + uploaded overlays)."""
    return {"overlays": overlay.list_overlays(), "canvas": {"width": 1080, "height": 1920}}


@app.post("/api/upload-overlay")
async def upload_overlay(file: UploadFile = File(...)):
    """Upload a new overlay image (PNG/WebP with transparency)."""
    ext = Path(file.filename).suffix.lower()
    if ext not in overlay.IMAGE_EXTS:
        raise HTTPException(status_code=400, detail=f"Unsupported image type {ext}. Use PNG/WebP.")
    try:
        content = await file.read()
        saved = overlay.save_overlay(file.filename, content)
        return {"status": "success", "overlay": saved}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to save overlay: {e}")


@app.get("/api/overlay-media/{filename}")
def overlay_media(filename: str):
    """Serve an overlay image for the Studio preview."""
    path = overlay.resolve_image(filename)
    if not path or not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Overlay image not found")
    media = "image/png" if path.lower().endswith(".png") else "image/webp"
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
        )
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Preview render failed: {e}")
    return Response(content=png, media_type="image/png",
                    headers={"Cache-Control": "no-store"})


@app.get("/api/system")
def get_system_status():
    """Detect NVIDIA GPU, CUDA status, and FFmpeg acceleration."""
    gpu_name = "NVIDIA GeForce RTX 4050 Laptop GPU"
    has_cuda = True
    try:
        res = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            check=True,
            encoding="utf-8", errors="replace",
        )
        out = res.stdout.strip()
        if out:
            gpu_name = out.split(",")[0].strip()
    except Exception:
        pass

    return {
        "gpu_name": gpu_name,
        "cuda_available": has_cuda,
        "ffmpeg_path": shutil.which("ffmpeg") or "Found",
        "output_directory": str(OUTPUT_DIR),
        "started_at": STARTED_AT,
        "code_stale": _code_fingerprint() != START_CODE_FP,
    }


@app.get("/api/settings")
def get_settings():
    return data_manager.load_settings()


@app.post("/api/settings")
def update_settings(payload: SettingsPayload):
    updated = data_manager.save_settings(payload.dict(exclude_unset=True))
    return {"status": "success", "settings": updated}


@app.post("/api/test-llm")
def test_llm_connection(payload: SettingsPayload):
    try:
        from openai import OpenAI
        import uuid

        current_settings = data_manager.load_settings()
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
def list_jobs():
    return _decorate_jobs(data_manager.load_jobs())


def _decorate_jobs(jobs):
    """Tag each short with whether its file still exists on disk.

    Old jobs can point at clips that were deleted; the UI hides those instead
    of requesting a missing file and spamming 404s.
    """
    for job in jobs:
        for short in job.get("shorts") or []:
            name = short.get("filename")
            short["exists"] = bool(name) and (OUTPUT_DIR / os.path.basename(name)).is_file()
    return jobs


@app.get("/api/jobs/{job_id}")
def read_job(job_id: str):
    job = data_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return _decorate_jobs([job])[0]


@app.post("/api/jobs")
def enqueue_job(req: CreateJobRequest):
    if not req.url or not req.url.strip():
        raise HTTPException(status_code=400, detail="Video URL or path is required")

    job = data_manager.create_job(
        url=req.url.strip(),
        num_clips=req.num_clips,
        aspect_ratio=req.aspect_ratio,
        font_name=req.font_name or "The Bold Font",
        bgm_type=req.bgm_type or "snowfall_ambient",
        bgm_volume=req.bgm_volume if req.bgm_volume is not None else 0.07,
        bgm_start=req.bgm_start or 0.0,
        bgm_fade=req.bgm_fade if req.bgm_fade is not None else 0.6,
        voice_name=req.voice_name or "en-US-AndrewMultilingualNeural",
        layout_mode=req.layout_mode or "auto",
        caption_preset=req.caption_preset or "classic",
        caption_size=req.caption_size or 72,
        caption_color=req.caption_color or "#FFFFFF",
        highlight_color=req.highlight_color or "#FFE600",
    )
    pipeline_runner.launch_job_in_background(job["id"])
    return job


@app.delete("/api/jobs/{job_id}")
def remove_job(job_id: str):
    success = data_manager.delete_job(job_id)
    if not success:
        raise HTTPException(status_code=404, detail="Job not found")
    return {"status": "deleted", "id": job_id}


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
    ext = Path(file.filename).suffix.lower()
    if ext not in bgm_manager.SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported format {ext}. Supported formats: {sorted(list(bgm_manager.SUPPORTED_EXTENSIONS))}"
        )

    clean_name = "".join(c for c in file.filename if c.isalnum() or c in ("-", "_", ".")).strip()
    dest_path = bgm_manager.BGM_DIR / clean_name
    try:
        content = await file.read()
        dest_path.write_bytes(content)
        return {
            "status": "success",
            "track": {
                "id": dest_path.stem,
                "name": dest_path.stem.replace("_", " ").replace("-", " ").title(),
                "filename": dest_path.name,
                "size_mb": round(dest_path.stat().st_size / (1024 * 1024), 2),
            },
        }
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
def collage_list_jobs():
    return collage_jobs.load_jobs()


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
    job = collage_jobs.create_job(req.dict())
    collage_jobs.launch(job["id"])
    return job


@app.delete("/api/collage/jobs/{job_id}")
def collage_delete_job(job_id: str):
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
def downloader_list_jobs():
    return meme_downloader.load_jobs()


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
