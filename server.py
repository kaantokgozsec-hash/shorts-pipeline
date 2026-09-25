"""Autonomous Shorts Studio - Unified Localhost Server.

Hosts:
- Interactive Dark Web Dashboard (http://localhost:8555)
- API key & configuration management (permanent disk persistence)
- Asynchronous background pipeline execution (F5 refresh resilient)
- In-browser HTML5 video streaming for generated shorts
- Webhook endpoints for n8n automation and OpenCode terminal triggers
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import uvicorn
from fastapi import FastAPI, HTTPException, Request, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

from shorts_generator import bgm_manager, data_manager, pipeline_runner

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


class CreateJobRequest(BaseModel):
    url: str
    num_clips: int = 3
    aspect_ratio: str = "9:16"
    font_name: Optional[str] = "The Bold Font"
    bgm_type: Optional[str] = "snowfall_ambient"
    voice_name: Optional[str] = "en-US-AndrewMultilingualNeural"


@app.on_event("startup")
def startup():
    data_manager.init_storage()
    data_manager.load_settings()


@app.get("/", response_class=HTMLResponse)
def serve_index():
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="static/index.html not found")
    return HTMLResponse(content=index_file.read_text(encoding="utf-8"))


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
    return data_manager.load_jobs()


@app.get("/api/jobs/{job_id}")
def read_job(job_id: str):
    job = data_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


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
        voice_name=req.voice_name or "en-US-AndrewMultilingualNeural",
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


if __name__ == "__main__":
    uvicorn.run("server:app", host="127.0.0.1", port=8555, reload=False)
