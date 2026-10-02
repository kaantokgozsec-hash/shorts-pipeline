"""Fixed screen overlay ("on the glass") compositor.

Pastes an image (e.g. a cockroach PNG) at a fixed position on the **finished**
9:16 frame, *after* all reframing/cropping. Because it is composited last, it
stays perfectly still on screen even while the video underneath pans or zooms —
so it reads as if it were stuck to the viewer's phone glass.

Position is expressed as the image's **centre** in output pixels (cx, cy) on a
1080x1920 canvas, plus width, rotation and opacity. Centre-based placement keeps
the CSS preview and the FFmpeg render identical under rotation.
"""

from __future__ import annotations

import math
import os
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
UPLOAD_DIR = PROJECT_ROOT / "assets" / "overlays"

# Primary source of overlay images: the user's PNG folder. Uploads land in
# assets/overlays and are merged in.
DEFAULT_OVERLAY_DIR = os.getenv("OVERLAY_DIR", r"C:\Users\Kaan\Desktop\JUPITER_MATERIALS\PNG")
IMAGE_EXTS = {".png", ".webp", ".gif", ".apng"}

CANVAS_W, CANVAS_H = 1080, 1920


def _overlay_dirs() -> List[Path]:
    dirs = []
    for d in (DEFAULT_OVERLAY_DIR, str(UPLOAD_DIR)):
        p = Path(d)
        if p.is_dir():
            dirs.append(p)
    return dirs


def list_overlays() -> List[Dict[str, object]]:
    """List available overlay images (name, path, width, height)."""
    seen = set()
    out: List[Dict[str, object]] = []
    for d in _overlay_dirs():
        for f in sorted(d.iterdir()):
            if not f.is_file() or f.suffix.lower() not in IMAGE_EXTS:
                continue
            key = f.name.lower()
            if key in seen:
                continue
            seen.add(key)
            size = probe_image_size(str(f))
            out.append({"name": f.name, "path": str(f), "width": size[0], "height": size[1]})
    return out


def save_overlay(filename: str, data: bytes) -> Dict[str, object]:
    """Save an uploaded overlay image into assets/overlays."""
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    safe = "".join(c for c in filename if c.isalnum() or c in ("-", "_", ".", " ")).strip() or "overlay.png"
    dest = UPLOAD_DIR / safe
    dest.write_bytes(data)
    size = probe_image_size(str(dest))
    return {"name": dest.name, "path": str(dest), "width": size[0], "height": size[1]}


def resolve_image(spec) -> Optional[str]:
    """Return an absolute image path from a spec dict, or from a bare name/path."""
    if isinstance(spec, str):
        value = spec
    else:
        value = (spec or {}).get("image") or ""
    value = (value or "").strip()
    if not value:
        return None
    p = Path(value)
    if p.is_file():
        return str(p)
    for d in _overlay_dirs():
        cand = d / value
        if cand.is_file():
            return str(cand)
    return None


def probe_image_size(path: str) -> tuple:
    try:
        from PIL import Image
        with Image.open(path) as im:
            return int(im.width), int(im.height)
    except Exception:
        return 0, 0


def probe_video_size(path: str) -> tuple:
    """Return (width, height) of a video, defaulting to the 9:16 canvas."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height", "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=60, check=True,
            encoding="utf-8", errors="replace",
        )
        w, h = out.stdout.strip().split(",")[:2]
        return int(w), int(h)
    except Exception:
        return CANVAS_W, CANVAS_H


def _rotated_size(w: float, h: float, deg: float) -> tuple:
    r = math.radians(deg)
    rw = abs(w * math.cos(r)) + abs(h * math.sin(r))
    rh = abs(w * math.sin(r)) + abs(h * math.cos(r))
    return rw, rh


def _even(x) -> int:
    v = int(round(x))
    return v - (v % 2)


def _clamp01(v, default):
    try:
        return max(0.0, min(1.0, float(v)))
    except (TypeError, ValueError):
        return default


def overlay_geometry(spec: Dict, frame_w: int = CANVAS_W, frame_h: int = CANVAS_H) -> Optional[Dict]:
    """Resolve a spec into pixel geometry for the given frame size.

    Position/size are **normalized** (0..1 of the frame) so the overlay lands in
    the same place regardless of the output resolution (9:16, 4:5, 1:1…).
    """
    img = resolve_image(spec)
    if not img:
        return None
    iw, ih = probe_image_size(img)
    if iw <= 0 or ih <= 0:
        return None

    width_n = _clamp01(spec.get("width", 0.30), 0.30) or 0.30
    cx_n = _clamp01(spec.get("cx", 0.5), 0.5)
    cy_n = _clamp01(spec.get("cy", 0.5), 0.5)
    deg = float(spec.get("rotation") or 0)
    opacity = _clamp01(spec.get("opacity", 1.0), 1.0)

    width = width_n * frame_w
    height = width * ih / iw
    cx = cx_n * frame_w
    cy = cy_n * frame_h

    rw, rh = _rotated_size(width, height, deg)
    x = round(cx - rw / 2)
    y = round(cy - rh / 2)
    return {
        "image": img,
        "width": _even(width),
        "height": _even(height),
        "x": int(x),
        "y": int(y),
        "rotation": deg,
        "opacity": opacity,
        "rotated_w": _even(rw),
        "rotated_h": _even(rh),
    }


def apply_overlay(video_path: str, out_path: str, spec: Dict, verbose: bool = True) -> str:
    """Composite the overlay onto a finished video (video re-encoded, audio copied)."""
    frame_w, frame_h = probe_video_size(video_path)
    geo = overlay_geometry(spec, frame_w, frame_h)
    if not geo:
        raise RuntimeError("overlay: no valid image resolved")

    rad = math.radians(geo["rotation"])
    chain = (
        f"[1:v]format=rgba,scale={geo['width']}:-1,"
        f"colorchannelmixer=aa={geo['opacity']:.3f},"
        f"rotate={rad:.6f}:ow=rotw(iw):oh=roth(ih):c=none[ov];"
        f"[0:v][ov]overlay={geo['x']}:{geo['y']}:format=auto[v]"
    )

    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-i", video_path,
        "-i", geo["image"],
        "-filter_complex", chain,
        "-map", "[v]", "-map", "0:a?",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
        "-c:a", "copy",
        "-movflags", "+faststart",
        out_path,
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    if verbose:
        print(f"[overlay] {os.path.basename(out_path)} | {Path(geo['image']).name} "
              f"@ ({geo['x']},{geo['y']}) {geo['width']}px rot={geo['rotation']}deg "
              f"op={geo['opacity']} frame={frame_w}x{frame_h}", flush=True)
    return out_path


def apply_overlay_in_place(video_path: str, spec: Dict) -> str:
    """Apply the overlay to a file, replacing it (best-effort)."""
    tmp = video_path + ".ov.mp4"
    try:
        apply_overlay(video_path, tmp, spec)
        os.replace(tmp, video_path)
        return video_path
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


__all__ = ["list_overlays", "save_overlay", "resolve_image", "apply_overlay",
           "apply_overlay_in_place", "overlay_geometry", "DEFAULT_OVERLAY_DIR"]
