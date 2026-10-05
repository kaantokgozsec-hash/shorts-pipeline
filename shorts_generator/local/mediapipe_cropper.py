"""Backwards-compatible entry points for the vertical reframe stage.

The heavy lifting now lives in :mod:`shorts_generator.local.reframe`, which
replaced the old per-frame OpenCV EMA cropper. This module keeps the historical
names (`cut_subclip`, `crop_vertical_mediapipe`) so the rest of the pipeline and
any external callers keep working unchanged.

What changed and why:
  * Scene-aware virtual camera with a safe zone (no more EMA lag / snapping on
    shot changes).
  * Sticky speaker tracking (no more two-face flicker).
  * Blurred-background layout for shots with no usable subject (animation,
    slides, gameplay, screen recordings) instead of a random 9:16 slice.
  * One native FFmpeg render via `sendcmd`, so no more lossy `mp4v`
    intermediate and no more sub-HD upscaling artefacts.
"""

from __future__ import annotations

import os
import subprocess
from typing import Optional

from .reframe import (
    analyze,
    build_trajectory,
    delivery_size,
    ensure_model_exists,
    fit_vertical,
    parse_ratio,
    reframe_vertical,
)

# Legacy alias kept for callers that referenced the old private helper.
_ensure_model_exists = ensure_model_exists

# Re-exported for callers/tests that referenced the old symbol.
__all__ = [
    "cut_subclip",
    "crop_vertical_mediapipe",
    "fit_vertical",
    "render_reframe_segment",
    "_ensure_model_exists",
    "parse_ratio",
]


def cut_subclip(source_path: str, start: float, end: float, out_path: str,
                crf: int = 16) -> str:
    """Cut the source to [start, end] with frame-accurate a/v sync.

    Audio is normalised to 48 kHz stereo so the later concat/mix stages never
    have to resample and desync.
    """
    dur = max(0.5, end - start)
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-ss", f"{start:.3f}",
        "-i", source_path,
        "-t", f"{dur:.3f}",
        "-avoid_negative_ts", "make_zero",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf),
        "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k",
        "-movflags", "+faststart",
        out_path,
    ]
    subprocess.run(cmd, check=True)
    return out_path


def _smoothing_to_safe_zone(smoothing_factor: Optional[float]) -> float:
    """Map the legacy 0.02-0.25 'smoothing factor' slider to a safe-zone width.

    Old meaning: EMA alpha. New meaning: how far the subject may drift before
    the camera moves. Higher value = calmer, wider dead zone.
    """
    if smoothing_factor is None:
        return 0.22
    try:
        s = float(smoothing_factor)
    except (TypeError, ValueError):
        return 0.22
    return max(0.12, min(0.40, 0.10 + s * 1.5))


def crop_vertical_mediapipe(
    in_path: str,
    out_path: str,
    aspect_ratio: str = "9:16",
    smoothing_factor: float = 0.08,
    layout_mode: str = "auto",
    punch_in: Optional[bool] = None,
) -> str:
    """Reframe a landscape subclip into the target vertical aspect ratio.

    ``layout_mode`` is one of ``auto`` (local content classifier),
    ``track``, ``general``/``blur``, ``wide``/``fit``, or ``center``.
    Signature kept for backwards compatibility; ``smoothing_factor`` tunes the
    camera's safe-zone width instead of an EMA alpha.
    """
    return reframe_vertical(
        in_path,
        out_path,
        aspect_ratio=aspect_ratio,
        safe_zone_ratio=_smoothing_to_safe_zone(smoothing_factor),
        force_layout=layout_mode,
        punch_in=punch_in,
    )


def render_reframe_segment(in_path: str, out_path: str, start: float, end: float,
                           aspect_ratio: str = "9:16") -> str:
    """Convenience: cut + reframe in one call (used by tests/tools)."""
    tmp = out_path + ".cut.mp4"
    try:
        cut_subclip(in_path, start, end, tmp)
        crop_vertical_mediapipe(tmp, out_path, aspect_ratio=aspect_ratio)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    return out_path
