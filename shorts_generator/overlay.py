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
    import io
    import uuid
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.verify()
    except (OSError, ValueError) as e:
        raise ValueError("Choose a valid PNG, WebP, GIF or APNG image") from e
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    safe = "".join(c for c in filename if c.isalnum() or c in ("-", "_", ".", " ")).strip() or "overlay.png"
    dest = UPLOAD_DIR / safe
    while True:
        if resolve_image(dest.name):
            dest = UPLOAD_DIR / f"{Path(safe).stem}_{uuid.uuid4().hex[:8]}{Path(safe).suffix}"
        try:
            with dest.open("xb") as handle:
                handle.write(data)
            break
        except FileExistsError:
            dest = UPLOAD_DIR / f"{Path(safe).stem}_{uuid.uuid4().hex[:8]}{Path(safe).suffix}"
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

    The rotated canvas is computed here and passed to FFmpeg as **explicit
    ow/oh integers**. (The `rotate` filter's `rotw()`/`roth()` helpers take the
    *angle* as their argument — using `rotw(iw)` asked FFmpeg to rotate by `iw`
    radians, which produced a garbage canvas and cropped the image.)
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

    # Match FFmpeg's scale=W:-1 (round to nearest int, aspect preserved).
    width = _even(width_n * frame_w)
    height = max(1, int(round(width * ih / float(iw))))
    cx = cx_n * frame_w
    cy = cy_n * frame_h

    rw, rh = _rotated_size(width, height, deg)
    rw_i = max(1, int(round(rw)))
    rh_i = max(1, int(round(rh)))
    x = int(round(cx - rw_i / 2.0))
    y = int(round(cy - rh_i / 2.0))
    return {
        "image": img,
        "width": width,
        "height": height,
        "x": x,
        "y": y,
        "rotation": deg,
        "opacity": opacity,
        "rotated_w": rw_i,
        "rotated_h": rh_i,
    }


def specs_from_settings(settings: Dict) -> List[Dict]:
    """Return the overlay list from a settings dict (new list, or legacy single).

    An explicit ``overlays`` list is authoritative even when empty: deleting
    every overlay must never resurrect the legacy single slot (that is how an
    "old overlay kept appearing" after the operator removed it).
    """
    if not isinstance(settings, dict):
        return []
    ov = settings.get("overlays")
    if isinstance(ov, list):
        return [s for s in ov if isinstance(s, dict)]
    single = settings.get("overlay")
    if isinstance(single, dict):
        return [single]
    return []


def _active_specs(spec) -> List[Dict]:
    """Normalise anything we're handed into a list of usable specs."""
    if isinstance(spec, list):
        items = spec
    elif isinstance(spec, dict) and isinstance(spec.get("overlays"), list):
        items = spec["overlays"]
    elif isinstance(spec, dict):
        items = [spec]
    else:
        items = []
    out = []
    for s in items:
        if not isinstance(s, dict):
            continue
        if s.get("enabled") is False:
            continue
        if not s.get("image"):
            continue
        out.append(s)
    return out


def apply_overlay(video_path: str, out_path: str, spec, verbose: bool = True) -> str:
    """Composite one or more overlays onto a finished video (audio copied).

    ``spec`` may be a single spec dict, a list of specs, or a settings-shaped
    dict with an ``overlays`` list.
    """
    specs = _active_specs(spec)
    if not specs:
        raise RuntimeError("overlay: no enabled image resolved")

    frame_w, frame_h = probe_video_size(video_path)
    geos = []
    for s in specs:
        g = overlay_geometry(s, frame_w, frame_h)
        if g:
            geos.append(g)
    if not geos:
        raise RuntimeError("overlay: no valid image resolved")

    inputs: List[str] = ["-i", video_path]
    for g in geos:
        inputs += ["-i", g["image"]]

    parts: List[str] = []
    prev = "[0:v]"
    for i, g in enumerate(geos, start=1):
        rad = math.radians(g["rotation"])
        parts.append(
            f"[{i}:v]format=rgba,scale={g['width']}:-1,"
            f"colorchannelmixer=aa={g['opacity']:.3f},"
            f"rotate={rad:.6f}:ow={g['rotated_w']}:oh={g['rotated_h']}:c=none[ov{i}]"
        )
        nxt = f"[v{i}]"
        parts.append(f"{prev}[ov{i}]overlay={g['x']}:{g['y']}:format=auto{nxt}")
        prev = nxt

    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        *inputs,
        "-filter_complex", ";".join(parts),
        "-map", prev, "-map", "0:a?",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
        "-c:a", "copy",
        "-movflags", "+faststart",
        out_path,
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    if verbose:
        names = ", ".join(f"{Path(g['image']).name}@({g['x']},{g['y']})/{g['width']}px"
                          for g in geos)
        print(f"[overlay] {os.path.basename(out_path)} | {len(geos)} overlay(s): {names} "
              f"| frame={frame_w}x{frame_h}", flush=True)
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
