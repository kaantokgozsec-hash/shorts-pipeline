"""Local transcription via faster-whisper.

Reads a local media file and returns the same shape the highlight generator
expects: {duration, segments[start, end, text]}.
"""
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Dict, Optional

from ..config import LOCAL_OUTPUT_DIR, LOCAL_WHISPER_DEVICE, LOCAL_WHISPER_MODEL
from ..storage import atomic_write_text
from ..concurrency import HEAVY_LOCK

_MODEL = None
_MODEL_KEY = None


def _get_model(model_name, device, compute_type):
    global _MODEL, _MODEL_KEY
    key = (model_name, device, compute_type)
    if _MODEL_KEY != key or _MODEL is None:
        import gc
        from faster_whisper import WhisperModel
        _MODEL = None
        _MODEL_KEY = None
        gc.collect()
        _MODEL = WhisperModel(model_name, device=device, compute_type=compute_type)
        _MODEL_KEY = key
    return _MODEL


def _cache_identity(media_path, language):
    path = Path(media_path).resolve()
    stat = path.stat()
    return {"path": os.path.normcase(str(path)), "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            "model": os.getenv("LOCAL_WHISPER_MODEL", LOCAL_WHISPER_MODEL),
            "language": language or None,
            "vad": os.getenv("LOCAL_WHISPER_VAD_FILTER", "false"),
            "vad_parameters": os.getenv("LOCAL_WHISPER_VAD_PARAMETERS", ""),
            "version": 2}


def _transcript_cache_path(media_path: str, language: Optional[str] = None) -> Path:
    """Return the .srt cache path for a media file."""
    cache_dir = Path(LOCAL_OUTPUT_DIR)
    cache_dir.mkdir(parents=True, exist_ok=True)
    identity = os.path.normcase(str(Path(media_path).resolve()))
    options = [identity, os.getenv("LOCAL_WHISPER_MODEL", LOCAL_WHISPER_MODEL), language,
               os.getenv("LOCAL_WHISPER_VAD_FILTER", "false"),
               os.getenv("LOCAL_WHISPER_VAD_PARAMETERS", "")]
    digest = hashlib.sha256(json.dumps(options).encode("utf-8")).hexdigest()[:16]
    return cache_dir / (Path(media_path).stem[:96] + "_" + digest + ".srt")


def _transcript_json_path(media_path: str, language: Optional[str] = None) -> Path:
    """Sidecar cache that preserves word-level timestamps (the .srt cannot)."""
    srt = _transcript_cache_path(media_path, language)
    return srt.with_name(srt.stem + ".words.json")


def _format_srt_timestamp(seconds: float) -> str:
    total_ms = max(0, int(round(seconds * 1000)))
    ms = total_ms % 1000
    total_s = total_ms // 1000
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _parse_srt_timestamp(value: str) -> float:
    match = re.fullmatch(r"(\d{2}):(\d{2}):(\d{2}),(\d{3})", value.strip())
    if not match:
        raise ValueError(f"Invalid SRT timestamp: {value!r}")
    hours, minutes, seconds, millis = map(int, match.groups())
    return hours * 3600 + minutes * 60 + seconds + (millis / 1000.0)


def _write_srt_cache(media_path: str, transcript: Dict) -> Path:
    language = (transcript.get("_cache") or {}).get("language")
    cache_path = _transcript_cache_path(media_path, language)
    lines = []
    for idx, segment in enumerate(transcript.get("segments", []), start=1):
        start = _format_srt_timestamp(float(segment["start"]))
        end = _format_srt_timestamp(float(segment["end"]))
        text = str(segment.get("text", "")).strip().replace("\r", "").replace("\n", " ")
        lines.append(str(idx))
        lines.append(f"{start} --> {end}")
        lines.append(text)
        lines.append("")

    atomic_write_text(cache_path, "\n".join(lines))
    # Persist the full transcript (with word timestamps) so cache hits keep
    # karaoke-quality captions instead of degrading to whole-segment lines.
    try:
        atomic_write_text(_transcript_json_path(media_path, language), json.dumps(transcript, ensure_ascii=False))
    except Exception as e:  # noqa: BLE001
        print(f"[transcribe/local] could not write word cache: {e}", flush=True)
    return cache_path


def _load_srt_cache(cache_path: Path) -> Dict:
    content = cache_path.read_text(encoding="utf-8-sig").strip()
    if not content:
        return {"duration": 0.0, "segments": []}

    segments = []
    for block in re.split(r"\n\s*\n", content):
        lines = [line.strip("\ufeff") for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        if "-->" not in lines[0] and len(lines) > 1 and "-->" in lines[1]:
            lines = lines[1:]
        if not lines or "-->" not in lines[0]:
            continue
        start_raw, end_raw = [part.strip() for part in lines[0].split("-->", 1)]
        text = "\n".join(lines[1:]).strip()
        segments.append(
            {
                "start": _parse_srt_timestamp(start_raw),
                "end": _parse_srt_timestamp(end_raw),
                "text": text,
            }
        )

    duration = segments[-1]["end"] if segments else 0.0
    return {"duration": duration, "segments": segments}


def _resolve_device() -> str:
    requested = os.getenv("LOCAL_WHISPER_DEVICE", LOCAL_WHISPER_DEVICE)
    if requested != "auto":
        return requested
    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() > 0:
            return "cuda"
    except (ImportError, OSError, RuntimeError):
        pass
    return "cpu"


def _transcribe_local(
    media_path: str,
    language: Optional[str] = None,
    progress_callback: Optional[object] = None,
) -> Dict:
    """Run faster-whisper on a local file path, caching the result as .srt."""
    identity = _cache_identity(media_path, language)
    model_name = identity["model"]
    cache_path = _transcript_cache_path(media_path, language)
    json_path = _transcript_json_path(media_path, language)
    source_mtime = os.path.getmtime(media_path) if os.path.exists(media_path) else 0.0

    cached = None
    if json_path.exists() and json_path.stat().st_mtime >= source_mtime:
        try:
            loaded = json.loads(json_path.read_text(encoding="utf-8"))
            if loaded.get("_cache") == identity and loaded.get("segments") and loaded.get("duration", 0) > 0:
                cached = loaded
        except Exception:
            cached = None

    if cached is not None:
        has_words = any(s.get("words") for s in cached["segments"])
        require_words = os.getenv("TRANSCRIBE_REQUIRE_WORDS", "true").strip().lower() != "false"
        if not cached.get("segments") or cached.get("duration", 0.0) <= 0.0:
            print(f"[transcribe/local] cache is empty/invalid, regenerating: {cache_path}", flush=True)
        elif require_words and not has_words:
            # A cache hit from before the word-level sidecar existed would make
            # every caption a whole sentence. Re-transcribe once to restore
            # word timings (set TRANSCRIBE_REQUIRE_WORDS=false to skip).
            print(
                "[transcribe/local] cached transcript has no word timings "
                "(pre-2.3 cache) — re-transcribing once for karaoke captions...",
                flush=True,
            )
        else:
            print(
                f"[transcribe/local] {len(cached['segments'])} cached segments, "
                f"{cached['duration']:.0f}s of audio, word-level={has_words}",
                flush=True,
            )
            if progress_callback:
                try:
                    progress_callback(cached["duration"], cached["duration"])
                except Exception:
                    pass
            return cached

    try:
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError as e:
        raise RuntimeError(
            "faster-whisper is required for --mode local. Install it with:\n"
            "    pip install -r requirements-local.txt"
        ) from e

    device = _resolve_device()
    compute_type = "float16" if device == "cuda" else "int8"
    print(f"[transcribe/local] faster-whisper model={model_name} device={device}", flush=True)

    from ..config import LOCAL_WHISPER_VAD_FILTER, LOCAL_WHISPER_VAD_PARAMETERS, setup_cuda_dll_paths
    setup_cuda_dll_paths()

    transcribe_kwargs = {
        "audio": media_path,
        "language": language,
        "beam_size": 5,
        "word_timestamps": True,
        "condition_on_previous_text": False,
    }
    vad_enabled = os.getenv("LOCAL_WHISPER_VAD_FILTER", str(LOCAL_WHISPER_VAD_FILTER)).lower() == "true"
    vad_raw = os.getenv("LOCAL_WHISPER_VAD_PARAMETERS", "")
    if vad_enabled:
        transcribe_kwargs["vad_filter"] = True
        transcribe_kwargs["vad_parameters"] = json.loads(vad_raw) if vad_raw else LOCAL_WHISPER_VAD_PARAMETERS
    else:
        transcribe_kwargs["vad_filter"] = False

    try:
        model = _get_model(model_name, device, compute_type)
        segments_iter, info = model.transcribe(**transcribe_kwargs)
    except Exception as cuda_init_err:
        if device == "cuda":
            print(f"[transcribe/local] CUDA initialization failed ({cuda_init_err}), falling back to CPU...", flush=True)
            device = "cpu"
            compute_type = "int8"
            model = _get_model(model_name, device, compute_type)
            segments_iter, info = model.transcribe(**transcribe_kwargs)
        else:
            raise cuda_init_err

    total_duration = float(getattr(info, "duration", 0.0))

    def _collect_segments(iter_source):
        collected = []
        last_rep = 0.0
        for s in iter_source:
            seg_data = {
                "start": float(s.start),
                "end": float(s.end),
                "text": (s.text or "").strip(),
                "words": [],
            }
            if getattr(s, "words", None):
                for w in s.words:
                    seg_data["words"].append({
                        "start": float(w.start),
                        "end": float(w.end),
                        "word": (w.word or "").strip(),
                    })
            collected.append(seg_data)

            if progress_callback and total_duration > 0 and (float(s.end) - last_rep >= 10.0 or float(s.end) >= total_duration):
                last_rep = float(s.end)
                try:
                    progress_callback(last_rep, total_duration)
                except Exception:
                    pass
        return collected

    try:
        segments = _collect_segments(segments_iter)
    except Exception as stream_err:
        if device == "cuda":
            print(f"[transcribe/local] CUDA execution error ({stream_err}), retrying on CPU int8...", flush=True)
            model = _get_model(model_name, "cpu", "int8")
            fallback_iter, _ = model.transcribe(**transcribe_kwargs)
            segments = _collect_segments(fallback_iter)
        else:
            raise stream_err

    duration = total_duration or (segments[-1]["end"] if segments else 0.0)
    print(f"[transcribe/local] {len(segments)} segments, {duration:.0f}s of audio", flush=True)
    transcript = {"duration": duration, "segments": segments, "_cache": identity}
    cache_path = _write_srt_cache(media_path, transcript)
    print(f"[transcribe/local] wrote cache: {cache_path}", flush=True)
    return transcript


def transcribe_local(media_path: str, language: Optional[str] = None,
                     progress_callback: Optional[object] = None) -> Dict:
    """Serialize native inference and reuse one model across jobs."""
    with HEAVY_LOCK:
        return _transcribe_local(media_path, language, progress_callback)
