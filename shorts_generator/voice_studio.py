"""Local VoiceStudio bridge. Its runtime stays outside the clipper environment."""
from __future__ import annotations

import os
import subprocess
import threading
from pathlib import Path

import httpx

RUNTIME_DIR = Path(os.getenv("VOICESTUDIO_HOME", str(Path(os.getenv("LOCALAPPDATA", Path.home())) / "ShortsStudio" / "VoiceStudio")))
SERVICE_URL = os.getenv("VOICESTUDIO_URL", "http://127.0.0.1:3900").rstrip("/")
_process = None
_lock = threading.RLock()


def runtime_python():
    return RUNTIME_DIR / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def client(timeout=600):
    key = os.getenv("VOICESTUDIO_API_KEY", "")
    return httpx.Client(base_url=SERVICE_URL, timeout=httpx.Timeout(timeout, connect=3),
                        headers={"Authorization": f"Bearer {key}"} if key else {}, trust_env=False)


def require_response(response):
    if response.is_success:
        return response
    try:
        data = response.json()
        detail = data.get("detail") or data.get("error") or data
        if isinstance(detail, dict):
            detail = detail.get("message") or str(detail)
    except ValueError:
        detail = response.text[:400]
    raise RuntimeError(f"VoiceStudio: {detail}")


def status():
    result = {"connected": False, "installed": runtime_python().is_file(), "url": SERVICE_URL,
              "engines": [], "message": "VoiceStudio is stopped. Start the voice engine to generate speech."}
    try:
        with client(3) as connection:
            health = require_response(connection.get("/health")).json()
            device = health.get("device", "local")
            result.update(connected=True, device=device,
                          message=f"Voice engine connected · {device}. Models load on first generation.")
    except (httpx.HTTPError, RuntimeError) as error:
        if not result["installed"]:
            result["message"] = "VoiceStudio is not installed. Follow the Voice & Dubbing setup in README."
        elif not isinstance(error, httpx.ConnectError):
            result["message"] = str(error)[:400]
    return result


def start():
    global _process
    with _lock:
        state = status()
        if state["connected"]:
            return state
        if not runtime_python().is_file() or not (RUNTIME_DIR / "backend/main.py").is_file():
            raise RuntimeError("Install the isolated VoiceStudio runtime first; see README's Voice & Dubbing setup.")
        if _process is None or _process.poll() is not None:
            env = dict(os.environ)
            env.update(OMNIVOICE_DATA_DIR=str(RUNTIME_DIR.parent / "voice-data"),
                       OMNIVOICE_CACHE_DIR=str(RUNTIME_DIR.parent / "voice-models"),
                       OMNIVOICE_PRELOAD_CAPTURE_ASR="0", OMNIVOICE_PRELOAD_WATERMARK="0",
                       OMNIVOICE_MCP_DISABLE="1", OMNIVOICE_GPU_WORKERS="1",
                       OMNIVOICE_SINGLE_ENGINE_RESIDENT="1", OMNIVOICE_PORT="3900",
                       PYTHONUTF8="1", TORCH_COMPILE_DISABLE="1")
            log = open(RUNTIME_DIR.parent / "voice-engine.log", "a", encoding="utf-8")
            try:
                _process = subprocess.Popen([str(runtime_python()), "-m", "backend.main"],
                    cwd=RUNTIME_DIR, env=env, stdout=log, stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            finally:
                log.close()
        return {**state, "starting": True, "message": "Starting VoiceStudio. Connection updates automatically."}


def unload():
    """Release the external TTS model before the shared GPU runs Whisper/Demucs."""
    with client(60) as connection:
        require_response(connection.post("/system/flush-memory", params={"unload_model": "true"}))


def create_profile(voice):
    with client(120) as connection, open(voice["path"], "rb") as reference:
        response = require_response(connection.post("/profiles", data={
            "name": voice["name"], "ref_text": voice.get("ref_text", ""),
            "language": voice.get("language") or "Auto", "kind": "clone"},
            files={"ref_audio": ("reference.wav", reference, "audio/wav")}))
        profile = response.json()
        return profile["id"]


def delete_profile(profile_id):
    with client(5) as connection:
        response = connection.delete(f"/profiles/{profile_id}")
        if response.status_code != 404:
            require_response(response)


def synthesize(text, profile_id, language, engine, duration, destination):
    """The API returns WAV bytes directly; no remote filesystem paths are trusted."""
    with client(900) as connection:
        response = require_response(connection.post("/v1/audio/speech", json={
            "model": engine, "input": text, "voice": profile_id, "language": language,
            "duration": duration, "response_format": "wav", "speed": 1.0,
            "num_step": 32, "guidance_scale": 2.0}))
        if len(response.content) < 44 or response.content[:4] not in {b"RIFF", b"RF64"}:
            raise RuntimeError("VoiceStudio returned empty speech.")
        destination = Path(destination)
        temporary = destination.with_name(destination.name + ".pending.wav")
        temporary.write_bytes(response.content)
        os.replace(temporary, destination)
