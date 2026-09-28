"""Local transcription via faster-whisper.

Reads a local media file and returns the same shape the highlight generator
expects: {duration, segments[start, end, text]}.
"""
import json
import os
import re
from pathlib import Path
from typing import Dict, Optional

from ..config import LOCAL_OUTPUT_DIR, LOCAL_WHISPER_DEVICE, LOCAL_WHISPER_MODEL


def _transcript_cache_path(media_path: str) -> Path:
    """Return the .srt cache path for a media file."""
    cache_dir = Path(LOCAL_OUTPUT_DIR)
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir / (Path(media_path).stem + ".srt")


def _transcript_json_path(media_path: str) -> Path:
    """Sidecar cache that preserves word-level timestamps (the .srt cannot)."""
    srt = _transcript_cache_path(media_path)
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
    cache_path = _transcript_cache_path(media_path)
    lines = []
    for idx, segment in enumerate(transcript.get("segments", []), start=1):
        start = _format_srt_timestamp(float(segment["start"]))
        end = _format_srt_timestamp(float(segment["end"]))
        text = str(segment.get("text", "")).strip().replace("\r", "").replace("\n", " ")
        lines.append(str(idx))
        lines.append(f"{start} --> {end}")
        lines.append(text)
        lines.append("")

    cache_path.write_text("\n".join(lines), encoding="utf-8")
    # Persist the full transcript (with word timestamps) so cache hits keep
    # karaoke-quality captions instead of degrading to whole-segment lines.
    try:
        _transcript_json_path(media_path).write_text(
            json.dumps(transcript, ensure_ascii=False), encoding="utf-8"
        )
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
    if LOCAL_WHISPER_DEVICE != "auto":
        return LOCAL_WHISPER_DEVICE
    try:
        import torch  # type: ignore
        if torch.cuda.is_available():
            # Test that CUDA actually works (catches missing cuBLAS/cuDNN libs)
            torch.zeros(1, device="cuda")
            return "cuda"
    except (ImportError, OSError, RuntimeError):
        pass
    return "cpu"


def transcribe_local(
    media_path: str,
    language: Optional[str] = None,
    progress_callback: Optional[object] = None,
) -> Dict:
    """Run faster-whisper on a local file path, caching the result as .srt."""
    cache_path = _transcript_cache_path(media_path)
    json_path = _transcript_json_path(media_path)
    source_mtime = os.path.getmtime(media_path) if os.path.exists(media_path) else 0.0

    cached = None
    if json_path.exists() and json_path.stat().st_mtime >= source_mtime:
        try:
            loaded = json.loads(json_path.read_text(encoding="utf-8"))
            if loaded.get("segments") and loaded.get("duration", 0) > 0:
                cached = loaded
        except Exception:
            cached = None
    if cached is None and cache_path.exists() and cache_path.stat().st_mtime >= source_mtime:
        cached = _load_srt_cache(cache_path)

    if cached is not None:
        has_words = any(s.get("words") for s in cached["segments"])
        require_words = os.getenv("TRANSCRIBE_REQUIRE_WORDS", "true").strip().lower() != "false"
        if not cached.get("segments") or cached.get("duration", 0.0) <= 0.0:
            print(f"[transcribe/local] cache is empty/invalid, deleting: {cache_path}", flush=True)
            cache_path.unlink(missing_ok=True)
            json_path.unlink(missing_ok=True)
        elif require_words and not has_words:
            # A cache hit from before the word-level sidecar existed would make
            # every caption a whole sentence. Re-transcribe once to restore
            # word timings (set TRANSCRIBE_REQUIRE_WORDS=false to skip).
            print(
                "[transcribe/local] cached transcript has no word timings "
                "(pre-2.3 cache) — re-transcribing once for karaoke captions...",
                flush=True,
            )
            cache_path.unlink(missing_ok=True)
            json_path.unlink(missing_ok=True)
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
    print(f"[transcribe/local] faster-whisper model={LOCAL_WHISPER_MODEL} device={device}", flush=True)

    from ..config import LOCAL_WHISPER_VAD_FILTER, LOCAL_WHISPER_VAD_PARAMETERS, setup_cuda_dll_paths
    setup_cuda_dll_paths()

    transcribe_kwargs = {
        "audio": media_path,
        "language": language,
        "beam_size": 5,
        "word_timestamps": True,
        "condition_on_previous_text": False,
    }
    if LOCAL_WHISPER_VAD_FILTER:
        transcribe_kwargs["vad_filter"] = True
        transcribe_kwargs["vad_parameters"] = LOCAL_WHISPER_VAD_PARAMETERS
    else:
        transcribe_kwargs["vad_filter"] = False

    try:
        model = WhisperModel(LOCAL_WHISPER_MODEL, device=device, compute_type=compute_type)
        segments_iter, info = model.transcribe(**transcribe_kwargs)
    except Exception as cuda_init_err:
        if device == "cuda":
            print(f"[transcribe/local] CUDA initialization failed ({cuda_init_err}), falling back to CPU...", flush=True)
            device = "cpu"
            compute_type = "int8"
            model = WhisperModel(LOCAL_WHISPER_MODEL, device=device, compute_type=compute_type)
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
            model = WhisperModel(LOCAL_WHISPER_MODEL, device="cpu", compute_type="int8")
            fallback_iter, _ = model.transcribe(**transcribe_kwargs)
            segments = _collect_segments(fallback_iter)
        else:
            raise stream_err

    duration = total_duration or (segments[-1]["end"] if segments else 0.0)
    print(f"[transcribe/local] {len(segments)} segments, {duration:.0f}s of audio", flush=True)
    transcript = {"duration": duration, "segments": segments}
    cache_path = _write_srt_cache(media_path, transcript)
    print(f"[transcribe/local] wrote cache: {cache_path}", flush=True)
    return transcript
