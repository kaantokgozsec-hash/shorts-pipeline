"""Find the most viral-worthy highlights in a transcript.

Logic ported from ViralVadoo's transcript_analysis/highlight_generator.py:
  - content-type / density detection
  - chunking for long videos with overlap
  - virality-criteria prompt
  - score-based dedupe with overlap suppression

The LLM call is pluggable via the `llm_fn` argument so the same prompts can
drive either MuAPI (default, --mode api) or a direct local LLM client
(--mode local).
"""
import json
import re
from typing import Callable, Dict, List, Optional

from . import muapi


LLMFn = Callable[[str], str]


CONTENT_TYPE_PROMPT = """Analyze this video transcript sample and classify the content type.
Choose one: podcast, interview, tutorial, lecture, commentary, debate, vlog, other.
Also estimate content density: low (mostly filler/chit-chat), medium, or high (dense info/stories).
Respond with JSON only: {"content_type": "...", "density": "..."}"""


VIRALITY_CRITERIA = """
Virality signals to prioritize (ranked by impact):
1. HOOK MOMENTS — statements that create immediate curiosity ("The secret is...", "Nobody talks about...", "I was completely wrong about...")
2. EMOTIONAL PEAKS — genuine surprise, laughter, anger, vulnerability, excitement; raw unscripted reactions
3. OPINION BOMBS — strong, polarizing or counter-intuitive statements that trigger agree/disagree
4. REVELATION MOMENTS — surprising facts, stats, or confessions that reframe how the viewer thinks
5. CONFLICT/TENSION — disagreement, pushback, or a problem being confronted head-on
6. QUOTABLE ONE-LINERS — a sentence that works as a standalone quote card
7. STORY PEAKS — the climax or twist of an anecdote; the payoff moment
8. PRACTICAL VALUE — a concrete tip, hack, or insight the viewer can immediately apply
"""


HIGHLIGHT_SYSTEM_PROMPT = """You are an elite short-form video editor who has studied thousands of viral clips on TikTok, Instagram Reels, and YouTube Shorts. You know exactly what makes viewers stop scrolling, watch to the end, and share.

{virality_criteria}

Content type: {content_type} | Density: {density}

Your task: identify the most viral-worthy highlights from the transcript.

Retention shape every clip must have:
- OPEN (0-3s) with the hook: the single most curiosity-inducing line in the segment. The clip MUST open on a complete sentence — never mid-sentence, never on a filler word ("so", "and", "um", "like").
- TENSION (3-15s): the open loop / problem / setup that makes the viewer need the answer.
- PAYOFF (final third): the reveal, punchline, number, or actionable takeaway. The clip MUST end after a complete thought, never truncated mid-sentence.

Rules:
- Duration sweet spot: 20-45 seconds. Go shorter (15-19s) only for a perfect standalone one-liner. Go longer (46-60s) only when a story arc needs the full context to land.
- Never cut mid-sentence or mid-thought — each clip must feel complete and self-contained.
- Prefer clips containing concrete numbers, names, stakes, or a direct address to the viewer ("you"). These over-perform.
- Clips must not overlap significantly with each other.
- Score 0-100 on viral potential (not general quality).
- {num_clips_instruction}
- For each highlight, identify the single best "hook_sentence" — the exact opening line that would make someone stop scrolling.
- Write a hyper-fast 4-7 word "voiceover_hook" that an energetic human creator shouts in the first second to spike dopamine and stop scrolling. Must sound like an urgent human, NEVER robotic or formal AI prose (e.g. "Wait, stop scrolling right now!", "You need to hear this!", "Stop making this huge mistake!", "Nobody talks about this trick!")
- Write a short, punchy 2-4 word "headline_banner" to display as a bold sticker badge (e.g. "STOP DOING THIS", "HUGE SECRET", "NOBODY TELLS YOU")
- Explain in one sentence why this clip is viral ("virality_reason")

Respond ONLY with valid JSON (no markdown, no explanation):
{{"highlights":[{{"title":"string","start_time":float,"end_time":float,"score":int,"hook_sentence":"string","voiceover_hook":"string","headline_banner":"string","virality_reason":"string"}}]}}"""


UPLOAD_KIT_PROMPT = """You are a YouTube/TikTok growth strategist. For each clip below, write the upload metadata that maximises click-through and reach.

Rules:
- "title": <= 60 characters, curiosity-driven, front-load the hook. No clickbait lies, no ALL CAPS, at most one emoji.
- "description": 1-2 short sentences plus 3-5 relevant hashtags. Mention the topic concretely.
- "hashtags": 5-8 lowercase tags without the # symbol, mixing broad and niche.

Clips:
{clips}

Respond ONLY with valid JSON:
{{"kits":[{{"index":int,"title":"string","description":"string","hashtags":["string"]}}]}}"""


DIRECT_KIT_PROMPT = """You are a YouTube/TikTok growth strategist. The transcript below is ONE complete short clip that the creator has ALREADY cut. Do not pick moments or change the timing - present this single clip.

Rules:
- "hook_sentence": quote the single most curiosity-inducing sentence actually spoken in the clip.
- "voiceover_hook": a 4-7 word urgent spoken teaser for the first second (empty string if nothing fits).
- "headline_banner": a 2-4 word bold sticker for the top of the frame.
- "title": <= 60 characters, curiosity-driven, front-load the hook. No clickbait lies, no ALL CAPS, at most one emoji.
- "description": 1-2 short sentences plus 3-5 relevant hashtags. Mention the topic concretely.
- "hashtags": 5-8 lowercase tags without the # symbol, mixing broad and niche.

Transcript:
{transcript}

Respond ONLY with valid JSON:
{{"hook_sentence":"string","voiceover_hook":"string","headline_banner":"string","title":"string","description":"string","hashtags":["string"]}}"""


CHUNK_SIZE_SECONDS = 1200       # 20-min chunks for long videos
LONG_VIDEO_THRESHOLD = 1800     # chunk videos longer than 30 min
CHUNK_OVERLAP_SECONDS = 60
GPT_CALL_TIMEOUT_SECONDS = 300  # cap LLM polls at 5 min — a wedged call should fail fast
MAX_HIGHLIGHT_API_ATTEMPTS = 3


def call_muapi_llm(prompt: str) -> str:
    """Default LLM backend: MuAPI gpt-5-mini."""
    result = muapi.run(
        "gpt-5-mini",
        {"prompt": prompt},
        label="gpt-5-mini",
        timeout=GPT_CALL_TIMEOUT_SECONDS,
    )

    outputs = result.get("outputs")
    if isinstance(outputs, list) and outputs and isinstance(outputs[0], str) and outputs[0].strip():
        return outputs[0]

    for key in ("output", "text", "response", "result", "content"):
        v = result.get(key)
        if isinstance(v, str) and v.strip():
            return v
        if isinstance(v, dict):
            inner = v.get("text") or v.get("content")
            if isinstance(inner, str) and inner.strip():
                return inner
        if isinstance(v, list) and v and isinstance(v[0], str):
            return v[0]

    raise RuntimeError(f"Could not extract gpt-5-mini text from response: {result}")


def _parse_json_loose(raw: str) -> Dict:
    """gpt-5-4 sometimes wraps JSON in markdown fences — strip and parse."""
    text = raw.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1:
            return json.loads(text[start:end + 1])
        raise


def _coerce_float(value: object, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _coerce_int(value: object, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _coerce_time(value: object, default: float = -1.0) -> float:
    """Parse a timestamp the model may have formatted loosely.

    Accepts numbers, ``"12.5"``, ``"12.5s"``, ``"0:12"``, ``"1:02:03"``,
    ``"12,5"`` and dicts such as ``{"seconds": 12}``.
    """
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, dict):
        for key in ("seconds", "start", "time", "value", "timestamp"):
            if key in value:
                return _coerce_time(value[key], default)
        return default

    text = str(value).strip().replace(",", ".")
    if not text:
        return default

    clock = re.match(r"^(?:(\d+):)?(\d{1,2}):(\d{1,2}(?:\.\d+)?)$", text)
    if clock:
        hours, minutes, seconds = clock.groups()
        total = float(seconds) + int(minutes) * 60
        if hours:
            total += int(hours) * 3600
        return total

    match = re.search(r"-?\d+(?:\.\d+)?", text)
    return float(match.group(0)) if match else default


_HIGHLIGHT_LIST_KEYS = ("highlights", "clips", "items", "results", "moments", "segments")


def _extract_highlights_list(parsed: object) -> object:
    """Find the highlight array even if the model picked its own key or nested it."""
    if isinstance(parsed, list):
        return parsed
    if not isinstance(parsed, dict):
        return None
    for key in _HIGHLIGHT_LIST_KEYS:
        value = parsed.get(key)
        if isinstance(value, list):
            return value
        if isinstance(value, dict):
            for inner in _HIGHLIGHT_LIST_KEYS:
                nested = value.get(inner)
                if isinstance(nested, list):
                    return nested
    # Last resort: the only list-valued key, whatever it happens to be called.
    lists = [v for v in parsed.values() if isinstance(v, list)]
    return lists[0] if len(lists) == 1 else None


def _sanitize_highlights(raw_highlights: object, duration: float) -> List[Dict]:
    """Normalize model output into the expected shape; skip invalid entries."""
    if not isinstance(raw_highlights, list):
        raw_highlights = _extract_highlights_list(raw_highlights)
    if not isinstance(raw_highlights, list):
        return []

    max_end = duration if duration > 0 else float("inf")
    cleaned: List[Dict] = []
    for item in raw_highlights:
        if not isinstance(item, dict):
            continue

        start = _coerce_time(item.get("start_time"))
        if start < 0:
            start = _coerce_time(item.get("start"))
        end = _coerce_time(item.get("end_time"))
        if end < 0:
            end = _coerce_time(item.get("end"))
        if start < 0 or end <= start:
            continue

        if max_end != float("inf"):
            start = min(start, max_end)
            end = min(end, max_end)
            if end <= start:
                continue

        score = _coerce_int(item.get("score", item.get("virality_score")), default=-1)
        if score < 0:
            score = 50  # missing score must not disqualify an otherwise good clip

        cleaned.append(
            {
                "title": str(item.get("title") or "Untitled Highlight").strip(),
                "start_time": start,
                "end_time": end,
                "score": max(0, min(100, score)),
                "hook_sentence": str(item.get("hook_sentence") or item.get("hook") or "").strip(),
                "voiceover_hook": str(item.get("voiceover_hook") or "").strip(),
                "headline_banner": str(
                    item.get("headline_banner") or item.get("headline") or item.get("banner") or ""
                ).strip(),
                "virality_reason": str(item.get("virality_reason") or item.get("reason") or "").strip(),
            }
        )

    return cleaned


def detect_content_type(transcript: Dict, llm_fn: LLMFn = call_muapi_llm) -> Dict[str, str]:
    segments = transcript.get("segments", [])
    sample = " ".join(s["text"] for s in segments[:25])[:3000]
    prompt = f"{CONTENT_TYPE_PROMPT}\n\nTranscript sample:\n{sample}"
    try:
        raw = llm_fn(prompt)
        return _parse_json_loose(raw)
    except Exception:
        return {"content_type": "other", "density": "medium"}


def build_transcript_text(transcript: Dict, time_offset: float = 0.0) -> str:
    """Render segments as ``[12.3s] text`` lines.

    Long videos are analysed in overlapping chunks. Pass the chunk's start as
    ``time_offset`` so the timestamps the model sees — and echoes back — are
    chunk-relative, matching the duration the answer is validated against.
    """
    segments = transcript.get("segments", [])
    return "\n".join(
        f"[{max(0.0, float(s['start']) - time_offset):.1f}s] {s['text'].strip()}"
        for s in segments
    )


def chunk_transcript(transcript: Dict) -> List[Dict]:
    segments = transcript.get("segments", [])
    duration = transcript.get("duration", segments[-1]["end"] if segments else 0)
    chunks = []
    start = 0
    while start < duration:
        end = min(start + CHUNK_SIZE_SECONDS, duration)
        chunk_segs = [
            s for s in segments
            if s["start"] >= start and s["end"] <= end + CHUNK_OVERLAP_SECONDS
        ]
        if chunk_segs:
            chunk = dict(transcript)
            chunk["segments"] = chunk_segs
            chunk["duration"] = end - start
            chunk["_offset"] = start
            chunks.append(chunk)
        start += CHUNK_SIZE_SECONDS - CHUNK_OVERLAP_SECONDS
    return chunks


def call_highlight_api(
    transcript_text: str,
    content_info: Dict,
    duration: float,
    num_clips: int,
    is_chunk: bool = False,
    llm_fn: LLMFn = call_muapi_llm,
) -> Dict:
    # Ask for ~2× the user's target so dedupe has headroom, but cap so the model
    # doesn't have to generate a huge JSON payload (which times out gpt-5-mini).
    target = max(num_clips * 2, 5)
    natural_max = max(2 if is_chunk else 3, int(duration / 90))
    min_clips = min(target, natural_max, 8)
    system = HIGHLIGHT_SYSTEM_PROMPT.format(
        virality_criteria=VIRALITY_CRITERIA,
        content_type=content_info.get("content_type", "other"),
        density=content_info.get("density", "medium"),
        num_clips_instruction=f"Generate at least {min_clips} highlights",
    )
    base_prompt = f"{system}\n\nTranscript:\n{transcript_text}"
    prompt = base_prompt
    last_error = "unknown"

    for attempt in range(1, MAX_HIGHLIGHT_API_ATTEMPTS + 1):
        raw = ""
        try:
            raw = llm_fn(prompt)
            parsed = _parse_json_loose(raw)
            highlights = _sanitize_highlights(
                parsed.get("highlights") if isinstance(parsed, dict) else parsed,
                duration=duration,
            )
            if highlights:
                return {"highlights": highlights}
            last_error = "no valid highlights in response"
        except Exception as e:  # includes transient LLM/API errors — both deserve a retry
            last_error = f"{type(e).__name__}: {e}"

        # Keep a trace of what the model actually said: rejections used to be invisible.
        preview = " ".join(str(raw).split())[:400] if raw else "(no reply)"
        preview = preview.encode("ascii", "replace").decode("ascii")
        print(
            f"[highlights] attempt {attempt}/{MAX_HIGHLIGHT_API_ATTEMPTS} rejected ({last_error})"
            f" | model said: {preview}",
            flush=True,
        )

        if attempt < MAX_HIGHLIGHT_API_ATTEMPTS:
            # Smaller asks are more reliable, so halve the count and spell out the schema.
            min_clips = max(1, min_clips // 2)
            prompt = (
                base_prompt
                + f"\n\nIMPORTANT: Return ONLY valid JSON with a top-level 'highlights' array containing"
                + f" at least {min_clips} items."
                + " Each item must include: title, start_time, end_time, score, hook_sentence, virality_reason."
                + " start_time and end_time must be plain numbers in seconds (e.g. 12.5), relative to the"
                + " transcript above — never clock strings, never minutes."
                + " No markdown fences, no commentary."
            )

    raise RuntimeError(
        f"Highlight generator produced invalid output after {MAX_HIGHLIGHT_API_ATTEMPTS} attempts: {last_error}"
    )


def dedupe_highlights(highlights: List[Dict]) -> List[Dict]:
    """Drop a highlight if it overlaps >50% with a higher-scoring one already kept."""
    highlights = sorted(highlights, key=lambda x: int(x.get("score", 0)), reverse=True)
    kept: List[Dict] = []
    for h in highlights:
        h_start = float(h["start_time"])
        h_end = float(h["end_time"])
        h_dur = h_end - h_start
        overlapping = False
        for k in kept:
            latest_start = max(h_start, float(k["start_time"]))
            earliest_end = min(h_end, float(k["end_time"]))
            overlap = earliest_end - latest_start
            if overlap > 0 and overlap > 0.5 * h_dur:
                overlapping = True
                break
        if not overlapping:
            kept.append(h)
    return kept


# --------------------------------------------------------------------------- #
# Boundary snapping + heuristic re-ranking
# --------------------------------------------------------------------------- #

_HOOK_KEYWORDS = (
    "secret", "nobody", "mistake", "never", "always", "truth", "actually",
    "wrong", "biggest", "worst", "best", "stop", "most", "proven", "science",
    "money", "million", "billion", "percent", "free", "why", "how", "you",
)


def _transcript_units(transcript: Dict) -> List[Dict]:
    """Flat list of timed units; each flags whether it ends a sentence."""
    units: List[Dict] = []
    for seg in transcript.get("segments", []):
        words = seg.get("words") or []
        if words:
            for w in words:
                text = str(w.get("word", "")).strip()
                if not text:
                    continue
                units.append({
                    "start": float(w["start"]),
                    "end": float(w["end"]),
                    "text": text,
                    "sent": text[-1:] in (".", "!", "?"),
                })
        else:
            text = str(seg.get("text", "")).strip()
            if text:
                units.append({
                    "start": float(seg["start"]),
                    "end": float(seg["end"]),
                    "text": text,
                    "sent": True,  # a caption segment is a complete line
                })
    units.sort(key=lambda u: u["start"])
    return units


def snap_highlights_to_transcript(
    highlights: List[Dict],
    transcript: Dict,
    max_pull: float = 4.0,
) -> List[Dict]:
    """Grow each clip to start/end on complete sentences.

    The model returns approximate times; without this an export can open on
    "and then I" or stop half-way through the payoff. We walk back to the
    start of the containing sentence and forward to its end, capped so a bad
    guess can't balloon the clip.
    """
    units = _transcript_units(transcript)
    if not units:
        return highlights
    duration = float(transcript.get("duration") or units[-1]["end"])
    out: List[Dict] = []

    for h in highlights:
        try:
            start = float(h["start_time"])
            end = float(h["end_time"])
        except (KeyError, TypeError, ValueError):
            continue

        i0 = next((i for i, u in enumerate(units) if u["end"] > start + 0.05), None)
        i1 = max((i for i, u in enumerate(units) if u["start"] < end), default=None)
        if i0 is None or i1 is None or i1 < i0:
            continue

        j = i0
        while j > 0 and not units[j - 1]["sent"] and (units[i0]["start"] - units[j - 1]["start"]) <= max_pull:
            j -= 1
        new_start = units[j]["start"]
        if 0 <= start - new_start <= max_pull:
            start = new_start

        k = i1
        while k + 1 < len(units) and not units[k]["sent"] and (units[k + 1]["end"] - units[i1]["end"]) <= max_pull:
            k += 1
        new_end = units[k]["end"]
        if 0 <= new_end - end <= max_pull:
            end = new_end

        start = max(0.0, start)
        end = min(end, duration)
        if end - start < 3.0:
            continue

        h = dict(h)
        h["start_time"] = round(start, 2)
        h["end_time"] = round(end, 2)
        out.append(h)
    return out


def rerank_highlights(highlights: List[Dict]) -> List[Dict]:
    """Nudge scores with cheap, proven virality signals from the text itself."""
    for h in highlights:
        score = int(h.get("score", 0))
        text = " ".join(str(h.get(k, "")) for k in ("title", "hook_sentence", "virality_reason")).lower()
        bonus = sum(1 for kw in _HOOK_KEYWORDS if kw in text)
        if re.search(r"\d", text):
            bonus += 2
        if "?" in str(h.get("hook_sentence", "")):
            bonus += 1
        try:
            dur = float(h["end_time"]) - float(h["start_time"])
        except (KeyError, TypeError, ValueError):
            dur = 0.0
        if not (12.0 <= dur <= 60.0):
            bonus -= 3
        h["score"] = max(0, min(100, score + max(-5, min(bonus, 8))))
    return highlights


def build_upload_kit(highlights: List[Dict], llm_fn: LLMFn) -> List[Dict]:
    """Ask the LLM for posting metadata (title / description / hashtags)."""
    if not highlights:
        return highlights

    def _defaults(h: Dict) -> Dict:
        h.setdefault("upload_title", h.get("title", ""))
        h.setdefault("upload_description", "")
        h.setdefault("hashtags", [])
        h.setdefault("hashtags_text", "")
        return h

    lines = []
    for i, h in enumerate(highlights, 1):
        try:
            dur = float(h["end_time"]) - float(h["start_time"])
        except (KeyError, TypeError, ValueError):
            dur = 0.0
        lines.append(
            f'{i}. title="{h.get("title", "")}" '
            f'hook="{h.get("hook_sentence", "")}" '
            f'reason="{h.get("virality_reason", "")}" duration={dur:.0f}s'
        )

    try:
        raw = llm_fn(UPLOAD_KIT_PROMPT.format(clips="\n".join(lines)))
        data = _parse_json_loose(raw)
        kits = {}
        for k in data.get("kits", []) or []:
            if isinstance(k, dict):
                try:
                    kits[int(k.get("index"))] = k
                except (TypeError, ValueError):
                    continue
        for i, h in enumerate(highlights, 1):
            k = kits.get(i) or {}
            h["upload_title"] = str(k.get("title") or h.get("title", "")).strip()
            h["upload_description"] = str(k.get("description") or "").strip()
            tags = k.get("hashtags") or []
            if isinstance(tags, str):
                tags = [t for t in re.split(r"[,\s]+", tags) if t]
            tags = [str(t).lstrip("#").strip() for t in tags if str(t).strip()][:8]
            h["hashtags"] = tags
            h["hashtags_text"] = " ".join("#" + t for t in tags)
            _defaults(h)
    except Exception as e:  # noqa: BLE001
        print(f"[highlights] upload-kit generation failed ({e}); using clip titles.", flush=True)
        for h in highlights:
            _defaults(h)
    return highlights


def build_direct_highlight(transcript: Dict, llm_fn: Optional[LLMFn] = None) -> Dict:
    """One synthetic highlight covering the whole source ("direct clip" mode).

    The creator already cut the clip, so nothing is picked or re-timed: the
    highlight spans 0 s to the full duration. A single best-effort LLM pass
    writes the hook, banner and posting kit; on any failure the transcript's
    opening line is used and the render still proceeds (no API dependency).
    """
    duration = _coerce_float(transcript.get("duration"), default=0.0)
    if duration <= 0:
        segments = transcript.get("segments") or []
        duration = _coerce_float(segments[-1].get("end"), default=0.0) if segments else 0.0

    opening = next((str(s.get("text", "")).strip() for s in transcript.get("segments", [])
                    if str(s.get("text", "")).strip()), "")
    title = opening[:60] or "Direct clip"
    highlight = {
        "title": title,
        "start_time": 0.0,
        "end_time": round(max(duration, 0.1), 2),
        "score": 100,
        "hook_sentence": "",
        "voiceover_hook": "",
        "headline_banner": "",
        "virality_reason": "Direct clip - source used as-is (no crop, no AI picking).",
        "upload_title": title,
        "upload_description": "",
        "hashtags": [],
        "hashtags_text": "",
    }
    if llm_fn is None or duration <= 0:
        return highlight

    try:
        raw = llm_fn(DIRECT_KIT_PROMPT.format(transcript=build_transcript_text(transcript)))
        data = _parse_json_loose(raw)
        highlight["hook_sentence"] = str(data.get("hook_sentence") or "").strip()
        highlight["voiceover_hook"] = str(data.get("voiceover_hook") or "").strip()
        highlight["headline_banner"] = str(data.get("headline_banner") or "").strip()
        if str(data.get("title") or "").strip():
            highlight["upload_title"] = str(data["title"]).strip()
        highlight["upload_description"] = str(data.get("description") or "").strip()
        tags = data.get("hashtags") or []
        if isinstance(tags, str):
            tags = [t for t in re.split(r"[,\s]+", tags) if t]
        tags = [str(t).lstrip("#").strip() for t in tags if str(t).strip()][:8]
        highlight["hashtags"] = tags
        highlight["hashtags_text"] = " ".join("#" + t for t in tags)
    except Exception as e:  # noqa: BLE001
        print(f"[highlights] direct-clip kit failed ({e}); using transcript defaults.", flush=True)
    return highlight


def get_highlights(
    transcript: Dict,
    num_clips: int = 3,
    llm_fn: Optional[LLMFn] = None,
) -> Dict:
    """Main entry point — returns {highlights: [...]} sorted by score.

    `llm_fn` swaps the underlying LLM. Defaults to MuAPI gpt-5-mini; local
    mode passes in a local LLM-backed callable.
    """
    llm_fn = llm_fn or call_muapi_llm
    duration = transcript.get("duration", 0)
    content_info = detect_content_type(transcript, llm_fn=llm_fn)
    print(f"[highlights] content={content_info.get('content_type')} density={content_info.get('density')} duration={duration:.0f}s", flush=True)

    if duration >= LONG_VIDEO_THRESHOLD:
        chunks = chunk_transcript(transcript)
        print(f"[highlights] long video — splitting into {len(chunks)} chunks", flush=True)
        all_highlights: List[Dict] = []
        for i, chunk in enumerate(chunks):
            offset = chunk.get("_offset", 0)
            text = build_transcript_text(chunk, time_offset=offset)
            print(f"[highlights] chunk {i + 1}/{len(chunks)} (offset {offset:.0f}s)", flush=True)
            result = call_highlight_api(text, content_info, chunk["duration"], num_clips=num_clips, is_chunk=True, llm_fn=llm_fn)
            for h in result.get("highlights", []):
                h["start_time"] = float(h["start_time"]) + offset
                h["end_time"] = float(h["end_time"]) + offset
                all_highlights.append(h)
        candidates = all_highlights
    else:
        text = build_transcript_text(transcript)
        result = call_highlight_api(text, content_info, duration, num_clips=num_clips, llm_fn=llm_fn)
        candidates = result.get("highlights", [])

    # Re-rank, collapse overlaps, then grow every clip to complete sentences.
    candidates = rerank_highlights(candidates)
    candidates = dedupe_highlights(candidates)
    snapped = snap_highlights_to_transcript(candidates, transcript)
    if snapped:
        candidates = dedupe_highlights(snapped)

    return {"highlights": candidates}
