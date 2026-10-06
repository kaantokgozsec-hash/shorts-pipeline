"""Production Local Clipping Engine.

Pipeline per highlight:
1. Precise FFmpeg cut to [start, end].
2. MediaPipe Centroid Face Tracking & 9:16 vertical reframe with smooth EMA camera motion.
3. Word-level kinetic subtitle generation & overlay (Captacity / ASS).
"""

import os
import shutil
import tempfile
import uuid
from typing import Any, Dict, List, Optional

from ..config import LOCAL_OUTPUT_DIR, SMOOTHING_FACTOR
from .mediapipe_cropper import crop_vertical_mediapipe, cut_subclip, fit_vertical
from .subtitles import apply_kinetic_captions


def _publish_output(source_path: str, out_path: str) -> None:
    """Publish without copying on NTFS, refusing even a concurrent overwrite."""
    try:
        os.link(source_path, out_path)
    except FileExistsError:
        raise
    except OSError:
        # Filesystems without hard links still get an exclusive destination.
        with open(source_path, "rb") as source, open(out_path, "xb") as destination:
            shutil.copyfileobj(source, destination)


def _slice_transcript_for_clip(
    transcript: Optional[Dict],
    start_time: float,
    end_time: float,
) -> List[Dict]:
    """Extract and re-index words/segments that fall within the clip interval."""
    if not transcript or "segments" not in transcript:
        return []

    clip_segments = []
    for s in transcript["segments"]:
        s_start = float(s["start"])
        s_end = float(s["end"])

        # Check overlap
        if s_end < start_time or s_start > end_time:
            continue

        # Adjust segment boundaries relative to clip start (t=0)
        rel_start = max(0.0, s_start - start_time)
        rel_end = max(rel_start + 0.1, min(end_time - start_time, s_end - start_time))

        words = []
        if "words" in s and s["words"]:
            for w in s["words"]:
                w_start = float(w["start"])
                w_end = float(w["end"])
                if w_end < start_time or w_start > end_time:
                    continue
                rel_w_start = max(0.0, w_start - start_time)
                rel_w_end = max(rel_w_start + 0.05, min(end_time - start_time, w_end - start_time))
                words.append({
                    "start": rel_w_start,
                    "end": rel_w_end,
                    "word": w["word"],
                })

        clip_segments.append({
            "start": rel_start,
            "end": rel_end,
            "text": s.get("text", ""),
            "words": words,
        })

    return clip_segments


def crop_clip_local(
    source_path: str,
    start_time: float,
    end_time: float,
    aspect_ratio: str,
    out_path: str,
    transcript: Optional[Dict] = None,
    voiceover_hook: Optional[str] = None,
    headline_banner: Optional[str] = None,
    bgm_type: str = "snowfall_ambient",
    font_name: str = "The Bold Font",
    voice_name: str = "en-US-AndrewMultilingualNeural",
    layout_mode: str = "auto",
    caption_size: int = 72,
    caption_color: str = "#FFFFFF",
    highlight_color: str = "#FFE600",
    caption_max_words: int = 4,
    caption_margin_v: int = 360,
    caption_banner_size: int = 54,
    bgm_volume: float = 0.07,
    bgm_start: float = 0.0,
    bgm_fade: float = 0.6,
    punch_in: Optional[bool] = None,
    smoothing_factor: Optional[float] = None,
    direct: bool = False,
    caption_pos: Optional[float] = None,
    caption_lines: Optional[List[Dict]] = None,
) -> str:
    """Cut, reframe, burn kinetic subtitles, mix subtle BGM, and prepend hyped hook intro card.

    ``direct=True`` skips the analysis/reframe stage entirely: the whole frame is
    fitted without cropping (for sources that are already cut and framed).
    ``caption_lines`` (Careful captions mode) are pre-reviewed lines whose word
    timings must be burned exactly as approved instead of re-slicing the
    transcript.
    """
    if os.path.exists(out_path):
        raise FileExistsError(f"Output already exists and was preserved: {out_path}")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    scratch = tempfile.TemporaryDirectory(prefix=".render-", dir=os.path.dirname(os.path.abspath(out_path)))
    cut_path, reframed_path, subbed_path, bgm_path, intro_path, staged_path, loud_path = (
        os.path.join(scratch.name, name + ".mp4")
        for name in ("cut", "reframed", "subbed", "bgm", "intro", "staged", "loud")
    )

    try:
        # Step 1: Subclip extraction with sample-accurate audio sync
        print(f"[clip] Cutting {start_time:.1f}s to {end_time:.1f}s...", flush=True)
        cut_subclip(source_path, start_time, end_time, cut_path)

        # Step 2: Scene-aware face tracking & 9:16 vertical reframe (or direct fit)
        if direct:
            print("[clip] Direct clip - fitting the whole frame, no crop, no analysis...", flush=True)
            fit_vertical(cut_path, reframed_path, aspect_ratio=aspect_ratio)
        else:
            print(f"[clip] Reframing with scene-aware virtual camera (layout={layout_mode})...", flush=True)
            crop_vertical_mediapipe(
                cut_path,
                reframed_path,
                aspect_ratio=aspect_ratio,
                smoothing_factor=smoothing_factor if smoothing_factor is not None else float(os.getenv("SMOOTHING_FACTOR", str(SMOOTHING_FACTOR))),
                layout_mode=layout_mode,
                punch_in=punch_in,
            )

        # Step 3: Kinetic Subtitle Burn-In (Dynamic font, word-level pop & highlight)
        print(f"[clip] Burning viral kinetic subtitles & headline banner ({font_name})...", flush=True)
        if caption_lines is not None:
            clip_segments = caption_lines
            reviewed = True
        else:
            clip_segments = _slice_transcript_for_clip(transcript, start_time, end_time)
            reviewed = False
        apply_kinetic_captions(
            reframed_path,
            clip_segments,
            subbed_path,
            headline_banner=headline_banner,
            font_name=font_name,
            font_size=caption_size,
            primary_color=caption_color,
            highlight_color=highlight_color,
            margin_v=caption_margin_v,
            banner_size=caption_banner_size,
            max_words=caption_max_words,
            caption_pos=caption_pos,
            chunk=not reviewed,
        )

        # Step 4: Layer Background Music (volume / start offset / fades)
        print(f"[clip] Layering background music ({bgm_type}) at {bgm_volume:.0%} from {bgm_start:.1f}s...", flush=True)
        from .voiceover import create_hook_intro_card, mix_background_music, prepend_hook_to_video
        mix_background_music(
            subbed_path, bgm_path,
            bgm_type=bgm_type, volume=bgm_volume, start=bgm_start, fade=bgm_fade,
        )

        # Step 5: Fast Hyped Viral Hook Pre-Roll Card (Zero audio clash, zero mouth mismatch)
        staged = staged_path
        if voiceover_hook and voiceover_hook.strip() and voice_name.lower() != "none":
            print(f"[clip] Synthesizing hyped AI hook pre-roll ({voice_name}): '{voiceover_hook}'...", flush=True)
            intro_card = create_hook_intro_card(
                video_path=reframed_path,
                hook_text=voiceover_hook,
                headline=headline_banner or voiceover_hook,
                out_intro_path=intro_path,
                voice=voice_name,
            )
            if intro_card and os.path.exists(intro_card):
                print("[clip] Prepending fast hook intro card to short...", flush=True)
                prepend_hook_to_video(intro_card, bgm_path, staged)
            else:
                staged = bgm_path
        else:
            staged = bgm_path

        # Step 6: Social loudness normalization (-14 LUFS, video stream-copied)
        try:
            from .voiceover import normalize_loudness
            normalize_loudness(staged, loud_path, target_lufs=-14.0)
            ready = loud_path
        except Exception as e:  # noqa: BLE001
            print(f"[clip] Loudness normalization skipped ({e}).", flush=True)
            ready = staged
        _publish_output(ready, out_path)

    finally:
        # Only this invocation's private scratch directory is cleaned up.
        scratch.cleanup()

    return out_path


def crop_highlights_local(
    source_path: str,
    highlights: List[Dict],
    aspect_ratio: str = "9:16",
    out_dir: Optional[str] = None,
    transcript: Optional[Dict] = None,
    bgm_type: str = "snowfall_ambient",
    font_name: str = "The Bold Font",
    voice_name: str = "en-US-AndrewMultilingualNeural",
    layout_mode: str = "auto",
) -> List[Dict]:
    """Process all highlights sequentially and output finalized Shorts."""
    out_dir = out_dir or LOCAL_OUTPUT_DIR
    os.makedirs(out_dir, exist_ok=True)
    results: List[Dict] = []

    run_id = uuid.uuid4().hex[:12]
    for i, h in enumerate(highlights, 1):
        out_path = os.path.join(out_dir, f"short_{run_id}_{i:02d}.mp4")
        title = h.get("title", f"Short {i}")
        voiceover_hook = h.get("voiceover_hook")
        headline_banner = h.get("headline_banner")

        print(f"\n[clip/local] === Producing Short {i}/{len(highlights)}: '{title}' ===", flush=True)
        if voiceover_hook:
            print(f"[clip/local] Hook: '{voiceover_hook}' | Banner: '{headline_banner}'", flush=True)

        try:
            crop_clip_local(
                source_path=source_path,
                start_time=float(h["start_time"]),
                end_time=float(h["end_time"]),
                aspect_ratio=aspect_ratio,
                out_path=out_path,
                transcript=transcript,
                voiceover_hook=voiceover_hook,
                headline_banner=headline_banner,
                bgm_type=bgm_type,
                font_name=font_name,
                voice_name=voice_name,
                layout_mode=layout_mode,
            )
            results.append({**h, "clip_url": out_path})
            print(f"[clip/local] Successfully produced: {out_path}", flush=True)
        except Exception as e:
            print(f"[clip/local] Error producing short {i}: {e}", flush=True)
            results.append({**h, "clip_url": None, "error": str(e)})

    return results
