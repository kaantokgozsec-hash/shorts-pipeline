"""Careful captions: pause a job, fix the caption text, approve, then render.

The operator reviews the exact lines that will be burned (names are the usual
problem) and edits the wording. Timing must not move, so the review artifact
keeps per-word start/end intervals. Edits are re-mapped onto those intervals
with a diff: an unchanged word keeps its exact timing; replaced or inserted
words share the edited span proportionally.
"""
from __future__ import annotations

import difflib
import re
import time
import uuid
from pathlib import Path
from typing import Dict, List, Optional

from .storage import read_json, write_json

PROJECT_ROOT = Path(__file__).resolve().parent.parent
REVIEW_DIR = PROJECT_ROOT / "data" / "caption_reviews"
MAX_LINE_CHARS = 240


class RevisionMismatch(ValueError):
    """The review changed elsewhere (another tab) since it was loaded."""


def _path(job_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "", str(job_id)) or "job"
    return REVIEW_DIR / (safe + ".json")


def load(job_id: str) -> Optional[Dict]:
    path = _path(job_id)
    if not path.is_file():
        return None
    try:
        data = read_json(path, dict)
    except Exception:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("clips"), list):
        return None
    return data


def discard(job_id: str) -> None:
    _path(job_id).unlink(missing_ok=True)


def _line_from_words(words: List[Dict]) -> Dict:
    clean = [{"word": str(w.get("word", "")).strip(),
              "start": round(float(w["start"]), 3), "end": round(float(w["end"]), 3)}
             for w in words if str(w.get("word", "")).strip()]
    return {"start": clean[0]["start"], "end": clean[-1]["end"], "words": clean}


def build(job_id: str, clips: List[Dict], max_words: int = 4) -> Dict:
    """Persist the review artifact.

    ``clips`` = [{"highlight": {...}, "segments": [rel-timed transcript segments]}].
    Lines mirror the renderer exactly: each transcript segment is chunked with
    the subtitle engine's own word budget.
    """
    from .local import subtitles  # local import keeps module import order simple

    built = []
    for index, clip in enumerate(clips, 1):
        lines: List[Dict] = []
        for segment in clip.get("segments") or []:
            words = [w for w in (segment.get("words") or [])
                     if isinstance(w, dict) and str(w.get("word", "")).strip()]
            if words:
                for block in subtitles._chunk_words(words, max_words=max_words):
                    lines.append(_line_from_words(block))
                continue
            text = str(segment.get("text", "")).strip()
            if not text:
                continue
            tokens = text.split()
            start, end = float(segment["start"]), float(segment["end"])
            span = max(0.05, end - start)
            lines.append({
                "start": round(start, 3), "end": round(end, 3),
                "words": [{"word": token, "start": round(start + span * i / len(tokens), 3),
                           "end": round(start + span * (i + 1) / len(tokens), 3)}
                          for i, token in enumerate(tokens)],
            })
        built.append({"index": index, "highlight": clip.get("highlight") or {}, "lines": lines})

    data = {"job_id": str(job_id), "revision": uuid.uuid4().hex,
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"), "clips": built}
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    write_json(_path(job_id), data)
    return data


def build_from_transcript(job_id: str, highlights: List[Dict], transcript: Dict,
                          max_words: int = 4) -> Dict:
    """Slice the transcript per highlight exactly like the clipper will."""
    from .local.clipper import _slice_transcript_for_clip

    clips = []
    for highlight in highlights:
        segments = _slice_transcript_for_clip(
            transcript, float(highlight["start_time"]), float(highlight["end_time"]))
        clips.append({"highlight": highlight, "segments": segments})
    return build(job_id, clips, max_words=max_words)


def public(data: Dict) -> Dict:
    """UI-facing shape: text only, no per-word internals."""
    return {
        "revision": data.get("revision", ""),
        "clips": [
            {
                "index": clip.get("index"),
                "title": (clip.get("highlight") or {}).get("title", ""),
                "start_time": (clip.get("highlight") or {}).get("start_time"),
                "end_time": (clip.get("highlight") or {}).get("end_time"),
                "lines": [
                    {"start": line.get("start"), "end": line.get("end"),
                     "text": " ".join(w["word"] for w in line.get("words", []))}
                    for line in clip.get("lines", [])
                ],
            }
            for clip in data.get("clips", [])
        ],
    }


def _retime(old_words: List[Dict], tokens: List[str]) -> List[Dict]:
    """Place edited tokens on the old word intervals.

    Unchanged words (case-insensitive) keep their exact start/end; a replaced
    run spreads its old span over the new tokens; an inserted run borrows the
    gap next to its neighbour. Never moves the line outside its old bounds.
    """
    old = [w for w in old_words if str(w.get("word", "")).strip()]
    tokens = [t for t in tokens if t.strip()]
    if not old or not tokens:
        return []
    old_keys = [str(w["word"]).strip().lower() for w in old]
    new_keys = [t.strip().lower() for t in tokens]
    matcher = difflib.SequenceMatcher(None, old_keys, new_keys, autojunk=False)
    result: List[Dict] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset, k in enumerate(range(j1, j2)):
                word = dict(old[i1 + offset])
                word["word"] = tokens[k]
                result.append(word)
            continue
        count = j2 - j1
        if not count:
            continue  # deleted words simply disappear; neighbours keep timing
        if i1 < i2:
            start = float(old[i1]["start"])
            end = float(old[i2 - 1]["end"])
        else:  # insertion: borrow the gap around this position
            start = float(old[i1 - 1]["end"]) if i1 > 0 else float(old[0]["start"])
            end = float(old[i1]["start"]) if i1 < len(old) else start + 0.4
        span = max(0.05, end - start)
        for n, k in enumerate(range(j1, j2)):
            result.append({"word": tokens[k],
                           "start": round(start + span * n / count, 3),
                           "end": round(start + span * (n + 1) / count, 3)})
    result.sort(key=lambda w: (w["start"], w["end"]))
    return result


def apply_edits(job_id: str, revision: str, edits: List[Dict]) -> Dict:
    """Merge edited line text into the stored word timings."""
    data = load(job_id)
    if not data:
        raise ValueError("The caption review is no longer available. Re-run the job.")
    if str(revision) != str(data.get("revision")):
        raise RevisionMismatch("This review was changed elsewhere. Reload it before saving.")

    clips = {int(clip.get("index", 0)): clip for clip in data.get("clips", [])}
    for edit in edits or []:
        if not isinstance(edit, dict):
            raise ValueError("Invalid caption edit.")
        clip = clips.get(int(edit.get("index", 0)))
        if not clip:
            raise ValueError("Unknown clip in the caption review.")
        lines = edit.get("lines")
        if not isinstance(lines, list) or len(lines) != len(clip.get("lines", [])):
            raise ValueError("Keep every caption line; only change the wording.")
        for line, item in zip(clip["lines"], lines):
            text = str((item or {}).get("text", "")).strip()
            if not text:
                raise ValueError("A caption line cannot be empty.")
            if len(text) > MAX_LINE_CHARS:
                raise ValueError(f"A caption line is longer than {MAX_LINE_CHARS} characters.")
            words = _retime(line.get("words", []), text.split())
            if not words:
                raise ValueError("A caption line cannot be empty.")
            line["words"] = words
            line["start"] = words[0]["start"]
            line["end"] = words[-1]["end"]
    data["revision"] = uuid.uuid4().hex
    write_json(_path(job_id), data)
    return data


__all__ = ["RevisionMismatch", "load", "discard", "build", "build_from_transcript",
           "public", "apply_edits"]
