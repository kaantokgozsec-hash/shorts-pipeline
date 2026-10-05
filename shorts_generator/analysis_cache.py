"""Reuse completed AI analysis when the transcript, model and prompts match."""
import hashlib
import json
from pathlib import Path

from .storage import read_json, write_json

CACHE_DIR = Path(__file__).resolve().parent.parent / "data" / "analysis_cache"


def lookup(transcript, num_clips, settings, force=False):
    provider = settings.get("llm_provider", "deepseek")
    identity = {
        "version": 1,
        "transcript": {"duration": transcript.get("duration"), "segments": transcript.get("segments")},
        "num_clips": num_clips,
        "provider": provider,
        "model": settings.get(provider + "_model"),
        "endpoint": settings.get("deepseek_base_url") if provider == "deepseek" else None,
    }
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    # Editing the selection/posting prompts automatically invalidates the cache.
    digest.update(Path(__file__).with_name("highlights.py").read_bytes())
    digest.update((Path(__file__).parent / "local" / "llm.py").read_bytes())
    path = CACHE_DIR / (digest.hexdigest() + ".json")
    if not force and path.is_file():
        try:
            cached = read_json(path, dict)
            highlights = cached.get("highlights")
            if isinstance(highlights, list) and highlights and all(
                isinstance(h, dict) and "start_time" in h and "end_time" in h for h in highlights
            ):
                return path, cached
        except RuntimeError:
            pass  # Derived data may be regenerated; persistent job history is separate.
    return path, None


def save(path, highlights):
    write_json(path, {"highlights": highlights})
