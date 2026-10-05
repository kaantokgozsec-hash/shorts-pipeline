"""HTTP controls for voice management and full-length dubbing."""
from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import dubbing, voice_studio

router = APIRouter(prefix="/api/dubbing", tags=["Voice & Dubbing"])
Engine = Literal["omnivoice-subprocess", "omnivoice"]


class VoiceUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    ref_text: str = Field(default="", max_length=4000)
    language: str = "Auto"


class CreateDub(BaseModel):
    source_path: str = Field(min_length=1)
    source_name: str = Field(default="", max_length=200)
    voice_id: str
    target_language: str = "tr"
    source_language: Optional[str] = None
    translate: bool = True
    captions: bool = False
    caption_preset: str = "classic"
    keep_background: bool = False
    engine: Engine = "omnivoice-subprocess"


class Segment(BaseModel):
    id: int = Field(ge=1)
    start: float = Field(ge=0, allow_inf_nan=False)
    end: float = Field(gt=0, allow_inf_nan=False)
    text: str = Field(min_length=1, max_length=2000)
    text_original: str = Field(default="", max_length=4000)


class ScriptUpdate(BaseModel):
    revision: str
    segments: list[Segment] = Field(min_length=1, max_length=20000)


class RenderDub(BaseModel):
    voice_id: Optional[str] = None
    captions: Optional[bool] = None
    keep_background: Optional[bool] = None
    engine: Optional[Engine] = None
    caption_preset: Optional[str] = None


def public_voice(voice):
    return {k: v for k, v in voice.items() if k not in {"path", "profile_id", "service_url"}}


def require_job(job_id, idle=False):
    job = dubbing.get_job(job_id)
    if not job:
        raise HTTPException(404, "Dubbing job not found.")
    if idle and job["status"] in dubbing.ACTIVE:
        raise HTTPException(409, "Wait for this job to finish or cancel it first.")
    return job


def launch_job(job_id):
    try:
        dubbing.launch(job_id)
    except RuntimeError as error:
        raise HTTPException(503, str(error)) from error


@router.get("/status")
def status():
    return {**voice_studio.status(), "languages": dubbing.LANGUAGES}


@router.post("/engine/start")
def start_engine():
    try:
        return voice_studio.start()
    except RuntimeError as error:
        raise HTTPException(503, str(error)) from error


@router.get("/voices")
def voices():
    return [public_voice(v) for v in dubbing.load_voices()]


async def save_upload(file, directory, extensions, max_bytes):
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in extensions:
        raise HTTPException(400, "Unsupported media file type.")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (uuid.uuid4().hex + suffix)
    size = 0
    try:
        with path.open("xb") as output:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > max_bytes:
                    raise HTTPException(413, f"Upload is too large (limit {max_bytes // (1024 * 1024)} MB).")
                output.write(chunk)
        if not size:
            raise HTTPException(400, "The uploaded file is empty.")
        return path
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    finally:
        await file.close()


@router.post("/voices")
async def add_voice(file: UploadFile = File(...), name: str = Form(...),
                    language: str = Form("Auto"), ref_text: str = Form(""),
                    start: float = Form(0), length: float = Form(12)):
    dubbing.init_storage()
    source = await save_upload(file, dubbing.DATA_DIR / "references", dubbing.REFERENCE_EXTS, 256 * 1024 * 1024)
    try:
        voice = await asyncio.to_thread(dubbing.save_voice, source, name, language, ref_text, start, length)
        return public_voice(voice)
    except (ValueError, TimeoutError) as error:
        raise HTTPException(400, str(error)) from error
    finally:
        source.unlink(missing_ok=True)


@router.put("/voices/{voice_id}")
def edit_voice(voice_id: str, payload: VoiceUpdate):
    if not payload.name.strip() or payload.language not in {*dubbing.LANGUAGES, "Auto"}:
        raise HTTPException(400, "Enter a name and choose a supported language.")
    with dubbing._lock:
        voice = dubbing.get_voice(voice_id)
        if not voice:
            raise HTTPException(404, "Voice not found.")
        if any(j["status"] in dubbing.ACTIVE and j["config"]["voice_id"] == voice_id for j in dubbing.load_jobs()):
            raise HTTPException(409, "Wait until the job using this voice stops before editing its reference.")
        fields = payload.model_dump()
        if fields["ref_text"] != voice.get("ref_text") or fields["language"] != voice["language"]:
            fields["profile_id"] = None
        return public_voice(dubbing.update_voice(voice_id, **fields))


@router.delete("/voices/{voice_id}")
def remove_voice(voice_id: str):
    try:
        dubbing.delete_voice(voice_id)
        return {"deleted": voice_id}
    except ValueError as error:
        raise HTTPException(404, str(error)) from error
    except RuntimeError as error:
        raise HTTPException(409, str(error)) from error


@router.get("/voices/{voice_id}/audio")
def voice_audio(voice_id: str):
    voice = dubbing.get_voice(voice_id)
    if not voice or not Path(voice["path"]).is_file():
        raise HTTPException(404, "Voice reference not found.")
    return FileResponse(voice["path"], media_type="audio/wav")


@router.post("/upload")
async def upload_source(file: UploadFile = File(...)):
    name = Path(file.filename or "video").name
    path = await save_upload(file, dubbing.DATA_DIR / "sources", dubbing.MEDIA_EXTS, 16 * 1024**3)
    try:
        _, media = await asyncio.to_thread(dubbing.validate_source, path)
        return {"path": str(path), "name": name, **media}
    except ValueError as error:
        path.unlink(missing_ok=True)
        raise HTTPException(400, str(error)) from error


@router.get("/jobs")
def jobs():
    return dubbing.load_jobs()


@router.get("/sources")
def sources():
    paths = sorted((dubbing.ROOT / "output").rglob("*"))
    return [{"name": str(p.relative_to(dubbing.ROOT / "output")), "path": str(p)}
            for p in paths if p.is_file() and p.suffix.lower() in dubbing.MEDIA_EXTS][-300:]


@router.post("/jobs")
def prepare_dub(payload: CreateDub):
    if payload.source_language and payload.source_language not in dubbing.LANGUAGES:
        raise HTTPException(400, "Unsupported source language.")
    try:
        job = dubbing.create_job(payload.model_dump())
        launch_job(job["id"])
        return job
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


@router.get("/jobs/{job_id}")
def job(job_id: str):
    return require_job(job_id)


@router.get("/jobs/{job_id}/script")
def script(job_id: str):
    require_job(job_id)
    try:
        return dubbing.read_script(job_id)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.put("/jobs/{job_id}/script")
def edit_script(job_id: str, payload: ScriptUpdate):
    with dubbing._lock:
        job = require_job(job_id, idle=True)
        try:
            current = dubbing.read_script(job_id)
            if current["revision"] != payload.revision:
                raise HTTPException(409, "This script changed in another window. Reload before saving.")
            segments = [s.model_dump() for s in payload.segments]
            dubbing.validate_segments(segments, job["media"]["duration"])
            if {s["id"] for s in segments} != {s["id"] for s in current["segments"]}:
                raise ValueError("Keep the existing segment ids when editing the script.")
            return dubbing.write_script(job_id, segments)
        except ValueError as error:
            raise HTTPException(400, str(error)) from error


@router.post("/jobs/{job_id}/render")
def render(job_id: str, payload: RenderDub):
    with dubbing._lock:
        job = require_job(job_id, idle=True)
        try:
            dubbing.read_script(job_id)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        config = {**job["config"], **payload.model_dump(exclude_none=True)}
        voice = dubbing.get_voice(config["voice_id"])
        if not voice:
            raise HTTPException(400, "Choose a saved voice before rendering.")
        if not voice_studio.status()["connected"]:
            raise HTTPException(503, "Start the local voice engine first.")
        job = dubbing.update_job(job_id, config=config, voice_name=voice["name"], phase="render",
            status="queued", progress=40, error=None, current_stage="Queued for full-video generation")
        launch_job(job_id)
        return job


@router.post("/jobs/{job_id}/cancel")
def cancel(job_id: str):
    with dubbing._lock:
        job = require_job(job_id)
        if job["status"] == "cancelled":
            return job
        if job["status"] not in dubbing.ACTIVE:
            raise HTTPException(409, "This job is not running.")
        return dubbing.update_job(job_id, status="cancelled" if job["status"] == "queued" else "cancelling",
            current_stage="Stopping after the current speech segment; completed work is kept.")


@router.post("/jobs/{job_id}/retry")
def retry(job_id: str):
    with dubbing._lock:
        job = require_job(job_id, idle=True)
        if job["status"] == "completed":
            raise HTTPException(409, "Use Generate full dub to create a separate export.")
        job = dubbing.update_job(job_id, status="queued", error=None, current_stage="Queued to resume completed work")
        launch_job(job_id)
        return job


@router.get("/media/{filename}")
def output_media(filename: str):
    if Path(filename).name != filename or Path(filename).suffix.lower() not in {".mp4", ".wav"}:
        raise HTTPException(404, "Export not found.")
    if not any(filename in {r["filename"], r.get("audio_filename")} for j in dubbing.load_jobs() for r in j.get("results", [])):
        raise HTTPException(404, "Export not found.")
    path = dubbing.OUTPUT_DIR / filename
    if not path.is_file():
        raise HTTPException(404, "Export no longer exists.")
    return FileResponse(path, media_type="video/mp4" if path.suffix == ".mp4" else "audio/wav", filename=filename)
