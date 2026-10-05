import os
import shutil

from dotenv import load_dotenv

load_dotenv()
_CUDA_DLL_HANDLES = {}

# Ensure FFmpeg binary directory is registered in PATH
if not shutil.which("ffmpeg"):
    candidate_paths = [
        r"C:\Users\Kaan\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-9.0.2-full_build\bin",
        r"C:\Program Files\SteelSeries\GG\apps\moments",
    ]
    for p in candidate_paths:
        if os.path.exists(p) and p not in os.environ.get("PATH", ""):
            os.environ["PATH"] = p + os.pathsep + os.environ.get("PATH", "")
            break


def setup_cuda_dll_paths():
    """Register all NVIDIA wheel bin directories into Windows DLL search path and PATH."""
    import sys
    if sys.platform != "win32":
        return
    import site
    site_packages = site.getsitepackages()
    for sp in site_packages:
        nvidia_dir = os.path.join(sp, "nvidia")
        if os.path.isdir(nvidia_dir):
            for sub in os.listdir(nvidia_dir):
                bin_dir = os.path.join(nvidia_dir, sub, "bin")
                if os.path.isdir(bin_dir):
                    if bin_dir not in os.environ.get("PATH", ""):
                        os.environ["PATH"] = bin_dir + os.pathsep + os.environ.get("PATH", "")
                    try:
                        if bin_dir not in _CUDA_DLL_HANDLES:
                            _CUDA_DLL_HANDLES[bin_dir] = os.add_dll_directory(bin_dir)
                    except (AttributeError, OSError):
                        pass


setup_cuda_dll_paths()

MUAPI_API_KEY = os.getenv("MUAPI_API_KEY", "").strip()
MUAPI_BASE_URL = os.getenv("MUAPI_BASE_URL", "https://api.muapi.ai/api/v1").rstrip("/")

POLL_INTERVAL_SECONDS = float(os.getenv("MUAPI_POLL_INTERVAL", "5"))
POLL_TIMEOUT_SECONDS = float(os.getenv("MUAPI_POLL_TIMEOUT", "600"))

# Local-mode (--mode local) settings — only consulted when running offline.
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")

# DeepSeek Configuration
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "").strip()
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")

LLM_PROVIDER = os.getenv("LLM_PROVIDER", "deepseek").strip().lower() # deepseek / openai / gemini
LOCAL_WHISPER_MODEL = os.getenv("LOCAL_WHISPER_MODEL", "base")
LOCAL_WHISPER_DEVICE = os.getenv("LOCAL_WHISPER_DEVICE", "auto")  # auto / cpu / cuda
LOCAL_OUTPUT_DIR = os.getenv("LOCAL_OUTPUT_DIR", "output")

# Face Tracking & Centroid Smoothing (MediaPipe)
SMOOTHING_FACTOR = float(os.getenv("SMOOTHING_FACTOR", "0.08"))

# VAD (Voice Activity Detection) settings for faster-whisper
LOCAL_WHISPER_VAD_FILTER = os.getenv("LOCAL_WHISPER_VAD_FILTER", "false").strip().lower() == "true"
_vad_params_env = os.getenv("LOCAL_WHISPER_VAD_PARAMETERS", "")
if _vad_params_env:
    import json
    LOCAL_WHISPER_VAD_PARAMETERS = json.loads(_vad_params_env)
else:
    LOCAL_WHISPER_VAD_PARAMETERS = {
        "threshold": 0.5,
        "min_speech_duration_ms": 250,
        "max_speech_duration_s": float("inf"),
        "min_silence_duration_ms": 2000,
        "speech_pad_ms": 400,
    }


def require_api_key() -> str:
    key = os.getenv("MUAPI_API_KEY", MUAPI_API_KEY).strip()
    if not key:
        raise RuntimeError(
            "MUAPI_API_KEY is not set. Add it to your .env file or export it as an env var."
        )
    return key


def require_openai_key() -> str:
    key = os.getenv("OPENAI_API_KEY", OPENAI_API_KEY).strip()
    if not key:
        raise RuntimeError(
            "OPENAI_API_KEY is not set. Local mode needs an OpenAI key for highlight ranking. "
            "Add it to your .env or export it, or switch back to --mode api."
        )
    return key


def require_gemini_key() -> str:
    key = os.getenv("GEMINI_API_KEY", GEMINI_API_KEY).strip()
    if not key:
        raise RuntimeError(
            "GEMINI_API_KEY is not set. Local mode needs a Gemini key when LLM_PROVIDER=gemini. "
            "Add it to your .env or export it, or switch LLM_PROVIDER."
        )
    return key


def require_deepseek_key() -> str:
    key = os.getenv("DEEPSEEK_API_KEY", DEEPSEEK_API_KEY).strip()
    if not key:
        raise RuntimeError(
            "DEEPSEEK_API_KEY is not set. Add it to your .env or export it, or set LLM_PROVIDER=gemini or openai."
        )
    return key
