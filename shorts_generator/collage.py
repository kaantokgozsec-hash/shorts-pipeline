"""Collage / split-screen ("brainrot") builder.

A standalone tool, completely separate from the main clipper. It stacks two
sources into one 9:16 video (typically gameplay on the bottom, a meme or clip
on top), with per-track mute, optional captions and a guaranteed finite length.

Rules implemented here:
  * Output is always 9:16 (1080x1920) at a chosen fps (default 60).
  * Each source is cover-cropped to fill its half so the layout looks full.
  * One source is the "main": when it ends, the whole collage ends.
  * The other source loops (video AND audio) until the main finishes, so a
    3-second meme or a short gameplay clip never freezes or runs forever.
  * Each track can be muted; the remaining track(s) are mixed. If everything is
    muted the collage is silent.
  * Optionally burns captions transcribed from the final mixed audio.

Nothing in this module touches `clipper.py` or the main pipeline.
"""

from __future__ import annotations

import json
import os
import random
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional, Sequence

DEFAULT_ROOT = os.getenv("COLLAGE_ROOT", r"C:\Users\Kaan\Desktop\JUPITER_MATERIALS")
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
DEFAULT_FPS = 60
OUT_W, OUT_H = 1080, 1920
MAX_SECONDS = float(os.getenv("COLLAGE_MAX_SECONDS", "180"))
CRF = os.getenv("COLLAGE_CRF", "18")
PRESET = os.getenv("COLLAGE_PRESET", "veryfast")

_probe_cache: Dict[str, Dict] = {}
_crop_cache: Dict[str, Optional[str]] = {}


def _even(x: float) -> int:
    v = int(round(x))
    return v - (v % 2)


# --------------------------------------------------------------------------- #
# Probing + discovery
# --------------------------------------------------------------------------- #

def _ffprobe() -> str:
    from shutil import which
    return which("ffprobe") or "ffprobe"


def probe_media(path: str) -> Dict:
    """Return {duration, width, height, fps, has_audio} (cached)."""
    try:
        key = f"{path}:{os.path.getmtime(path)}"
    except OSError:
        key = path
    if key in _probe_cache:
        return _probe_cache[key]

    info = {"duration": 0.0, "width": 0, "height": 0, "fps": 0.0, "has_audio": False}
    try:
        out = subprocess.run(
            [_ffprobe(), "-v", "error", "-print_format", "json",
             "-show_format", "-show_streams", path],
            capture_output=True, text=True, timeout=60,
            encoding="utf-8", errors="replace",
        )
        data = json.loads(out.stdout or "{}")
        info["duration"] = float(data.get("format", {}).get("duration") or 0.0)
        for st in data.get("streams", []):
            if st.get("codec_type") == "video" and not info["width"]:
                info["width"] = int(st.get("width") or 0)
                info["height"] = int(st.get("height") or 0)
                rate = st.get("avg_frame_rate") or st.get("r_frame_rate") or "0/1"
                try:
                    num, den = rate.split("/")
                    info["fps"] = float(num) / float(den) if float(den) else 0.0
                except Exception:
                    info["fps"] = 0.0
            elif st.get("codec_type") == "audio":
                info["has_audio"] = True
    except Exception:
        pass

    _probe_cache[key] = info
    return info


def list_materials(root: Optional[str] = None) -> Dict:
    """Scan the materials root and return its folders with their videos."""
    root = root or DEFAULT_ROOT
    root_path = Path(root)
    result = {"root": root, "exists": root_path.is_dir(), "folders": []}
    if not root_path.is_dir():
        return result

    for sub in sorted(p for p in root_path.iterdir() if p.is_dir()):
        files = [f for f in sorted(sub.iterdir()) if f.is_file() and f.suffix.lower() in VIDEO_EXTS]
        if not files:
            continue
        with ThreadPoolExecutor(max_workers=8) as pool:
            probes = list(pool.map(lambda f: probe_media(str(f)), files))
        videos = []
        for f, pr in zip(files, probes):
            videos.append({
                "name": f.name,
                "path": str(f),
                "duration": round(pr["duration"], 2),
                "width": pr["width"],
                "height": pr["height"],
                "fps": round(pr["fps"], 2),
                "has_audio": pr["has_audio"],
            })
        result["folders"].append({
            "name": sub.name,
            "count": len(videos),
            "videos": videos,
        })
    return result


def videos_in_folder(root: str, folder: str) -> List[Dict]:
    for f in list_materials(root)["folders"]:
        if f["name"].lower() == (folder or "").lower():
            return f["videos"]
    return []


def detect_content_crop(path: str, sample_seconds: float = 3.0) -> Optional[str]:
    """Detect baked-in black bars and return a 'w:h:x:y' crop, or None.

    Messenger/WhatsApp clips and screen recordings often carry permanent
    letterbox bars. Cropping them out first is what makes the source actually
    fill its half of the collage.
    """
    if not _detect_bars_enabled():
        return None
    if path in _crop_cache:
        return _crop_cache[path]

    result: Optional[str] = None
    try:
        proc = subprocess.run(
            ["ffmpeg", "-nostdin", "-ss", "1", "-t", f"{sample_seconds}", "-i", path,
             "-vf", "cropdetect=limit=24:round=2:reset=0", "-f", "null", "-"],
            capture_output=True, text=True, timeout=120,
            encoding="utf-8", errors="replace",
        )
        matches = [ln for ln in (proc.stderr or "").splitlines() if "crop=" in ln]
        if matches:
            raw = matches[-1].split("crop=")[-1].strip().split()[0]
            parts = raw.split(":")
            if len(parts) == 4:
                result = raw
    except Exception:
        result = None

    _crop_cache[path] = result
    return result


def _detect_bars_enabled() -> bool:
    return os.getenv("COLLAGE_DETECT_BARS", "1").strip().lower() != "false"


# --------------------------------------------------------------------------- #
# Planning
# --------------------------------------------------------------------------- #

def plan_pairs(top_videos: Sequence[Dict], bottom_videos: Sequence[Dict],
               count: int, seed: Optional[int] = None) -> List[Dict]:
    """Pick `count` (top, bottom) pairs at random, avoiding immediate repeats.

    Falls back gracefully when a side has fewer videos than requested.
    """
    if not top_videos and not bottom_videos:
        return []
    rng = random.Random(seed)
    tops = list(top_videos) or list(bottom_videos)
    bottoms = list(bottom_videos) or list(top_videos)

    pairs: List[Dict] = []
    last_top = last_bottom = None
    for _ in range(max(1, count)):
        top = rng.choice(tops)
        bottom = rng.choice(bottoms)
        for _attempt in range(6):
            if len(tops) > 1 and top["path"] == last_top:
                top = rng.choice(tops)
                continue
            if len(bottoms) > 1 and bottom["path"] == last_bottom:
                bottom = rng.choice(bottoms)
                continue
            break
        last_top, last_bottom = top["path"], bottom["path"]
        pairs.append({"top": top, "bottom": bottom})
    return pairs


# --------------------------------------------------------------------------- #
# Build
# --------------------------------------------------------------------------- #

def _half(out_w: int, half_h: int, pre_crop: Optional[str] = None) -> str:
    """Cover-crop a source into one half of the vertical frame.

    ``pre_crop`` (from cropdetect) removes baked-in letterbox bars first so the
    remaining content actually fills the half.
    """
    prefix = f"crop={pre_crop}," if pre_crop else ""
    return (f"{prefix}scale={out_w}:{half_h}:force_original_aspect_ratio=increase,"
            f"crop={out_w}:{half_h},setsar=1")


def _split_heights(height: int, split: float) -> tuple:
    """Top/bottom pixel heights for a top fraction in (0,1), summing to height."""
    split = max(0.2, min(0.8, float(split or 0.5)))
    top_h = _even(height * split)
    top_h = max(2, min(top_h, height - 2))
    bot_h = height - top_h
    if bot_h % 2:
        bot_h -= 1
        top_h += 1
    return top_h, bot_h


def _random_start(src_dur: float, out_dur: float, enabled: bool) -> float:
    """A random start offset so repeated collages don't reuse the same slice."""
    if not enabled or src_dur <= out_dur + 0.5:
        return 0.0
    return round(random.uniform(0.0, src_dur - out_dur), 3)


def build_collage(
    top_path: str,
    bottom_path: str,
    out_path: str,
    *,
    top_muted: bool = False,
    bottom_muted: bool = False,
    main_slot: str = "auto",          # auto | top | bottom
    captions: bool = False,
    fps: int = DEFAULT_FPS,
    width: int = OUT_W,
    height: int = OUT_H,
    split: float = 0.5,               # top share of the frame (0.2–0.8)
    randomize: str = "bottom",        # none | top | bottom | both
    verbose: bool = True,
) -> str:
    """Render one split-screen collage. Returns out_path."""
    top_pr = probe_media(top_path)
    bot_pr = probe_media(bottom_path)

    # Decide which side is the "main" (defines total length).
    if main_slot == "top":
        main_is_top, main_dur = True, top_pr["duration"]
    elif main_slot == "bottom":
        main_is_top, main_dur = False, bot_pr["duration"]
    else:
        main_is_top = top_pr["duration"] >= bot_pr["duration"]
        main_dur = max(top_pr["duration"], bot_pr["duration"])

    if main_dur <= 0:
        main_dur = max(top_pr["duration"], bot_pr["duration"], 1.0)
    main_dur = min(main_dur, MAX_SECONDS)

    loop_top = top_pr["duration"] < main_dur - 0.05
    loop_bottom = bot_pr["duration"] < main_dur - 0.05

    rand = (randomize or "none").lower()
    top_start = _random_start(top_pr["duration"], main_dur, rand in ("top", "both"))
    bot_start = _random_start(bot_pr["duration"], main_dur, rand in ("bottom", "both"))

    def inputs(path: str, loop: bool, start: float) -> List[str]:
        args: List[str] = []
        if start > 0.05:
            args += ["-ss", f"{start:.3f}"]
        if loop:
            args += ["-stream_loop", "-1"]
        return args + ["-i", path]

    top_h, bot_h = _split_heights(height, split)
    vf = (
        f"[0:v]{_half(width, top_h, detect_content_crop(top_path))},fps={fps}[t];"
        f"[1:v]{_half(width, bot_h, detect_content_crop(bottom_path))},fps={fps}[b];"
        f"[t][b]vstack=inputs=2,format=yuv420p[v]"
    )

    # Audio: only from unmuted tracks that actually have audio.
    audio_inputs = []
    if not top_muted and top_pr["has_audio"]:
        audio_inputs.append(0)
    if not bottom_muted and bot_pr["has_audio"]:
        audio_inputs.append(1)

    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    cmd += inputs(top_path, loop_top, top_start)
    cmd += inputs(bottom_path, loop_bottom, bot_start)

    if len(audio_inputs) == 2:
        graph = (vf + ";"
                 "[0:a]aformat=sample_rates=48000:channel_layouts=stereo[ta];"
                 "[1:a]aformat=sample_rates=48000:channel_layouts=stereo[ba];"
                 "[ta][ba]amix=inputs=2:duration=longest:dropout_transition=0[aout]")
        cmd += ["-filter_complex", graph, "-map", "[v]", "-map", "[aout]"]
    elif len(audio_inputs) == 1:
        graph = vf
        cmd += ["-filter_complex", graph, "-map", "[v]", "-map", f"{audio_inputs[0]}:a:0"]
    else:
        cmd += ["-filter_complex", vf, "-map", "[v]", "-an"]

    cmd += [
        "-t", f"{main_dur:.3f}",
        "-r", str(fps),
        "-c:v", "libx264", "-preset", PRESET, "-crf", CRF, "-pix_fmt", "yuv420p",
    ]
    if audio_inputs:
        cmd += ["-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k"]
    cmd += ["-movflags", "+faststart", out_path]

    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    if verbose:
        who = "top" if main_is_top else "bottom"
        print(f"[collage] {os.path.basename(out_path)} | main={who} "
              f"({main_dur:.1f}s) | split={top_h}/{bot_h} | "
              f"starts=({top_start},{bot_start}) | mute=({top_muted},{bottom_muted}) | {fps}fps", flush=True)

    if captions:
        _burn_captions(out_path)

    return out_path


def _burn_captions(video_path: str) -> None:
    """Transcribe the collage audio and burn captions in place (best-effort)."""
    try:
        from .local.transcriber import transcribe_local
        from .local.subtitles import apply_kinetic_captions
        transcript = transcribe_local(video_path)
        segments = transcript.get("segments", [])
        if not segments:
            return
        tmp = video_path + ".captioned.mp4"
        apply_kinetic_captions(video_path, segments, tmp)
        os.replace(tmp, video_path)
    except Exception as e:  # noqa: BLE001
        print(f"[collage] caption burn skipped: {e}", flush=True)


__all__ = [
    "list_materials", "videos_in_folder", "plan_pairs", "build_collage",
    "probe_media", "DEFAULT_ROOT", "DEFAULT_FPS",
]
