"""Server-side preview renderer for the Studio UI.

Renders a single 1080x1920 PNG that shows exactly what the chosen caption
style and framing mode will look like, so the operator can tune the look before
spending GPU time on a render. Pure Pillow / stdlib — no video decode, safe to
call on every slider change.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional

from PIL import Image, ImageDraw, ImageFont

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FONTS_DIR = PROJECT_ROOT / "fonts"

# Display name -> filename. Mirrors the fonts shipped with the project.
KNOWN_FONTS = [
    ("The Bold Font", "TheBoldFont.ttf"),
    ("Anton", "Anton-Regular.ttf"),
    ("Bebas Neue", "BebasNeue-Regular.ttf"),
    ("Montserrat Black", "Montserrat-Variable.ttf"),
    ("Bangers", "Bangers-Regular.ttf"),
]

W, H = 1080, 1920


def list_fonts() -> List[Dict[str, str]]:
    out = []
    for name, filename in KNOWN_FONTS:
        path = FONTS_DIR / filename
        if path.exists():
            out.append({"name": name, "file": filename})
    if not out:  # fall back to whatever is actually on disk
        for p in sorted(FONTS_DIR.glob("*.ttf")):
            out.append({"name": p.stem, "file": p.name})
    return out


def _font_file(font_name: str) -> Optional[str]:
    for name, filename in KNOWN_FONTS:
        if name.lower() == (font_name or "").lower():
            path = FONTS_DIR / filename
            if path.exists():
                return str(path)
    # substring fallback
    for name, filename in KNOWN_FONTS:
        if name.lower() in (font_name or "").lower():
            path = FONTS_DIR / filename
            if path.exists():
                return str(path)
    fonts = list(FONTS_DIR.glob("*.ttf"))
    return str(fonts[0]) if fonts else None


@lru_cache(maxsize=128)
def _load_font(font_name: str, size: int) -> ImageFont.FreeTypeFont:
    path = _font_file(font_name)
    try:
        if path:
            return ImageFont.truetype(path, size)
    except Exception:
        pass
    try:
        return ImageFont.load_default(size)
    except Exception:
        return ImageFont.load_default()


def _hex_to_rgb(value: str, default=(255, 255, 255)):
    try:
        v = (value or "").strip().lstrip("#")
        if len(v) == 3:
            v = "".join(c * 2 for c in v)
        if len(v) != 6:
            return default
        return tuple(int(v[i:i + 2], 16) for i in (0, 2, 4))
    except Exception:
        return default


def _vertical_gradient(draw: ImageDraw.ImageDraw, w: int, h: int,
                       top=(22, 25, 33), bottom=(9, 10, 14)):
    for y in range(h):
        t = y / max(1, h - 1)
        color = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
        draw.line([(0, y), (w, y)], fill=color)


def _text_center(draw, cx, y, text, font, fill, stroke=0, stroke_fill=None,
                 anchor="mm"):
    draw.text((cx, y), text, font=font, fill=fill, anchor=anchor,
              stroke_width=stroke, stroke_fill=stroke_fill)


def _draw_layout_diagram(draw: ImageDraw.ImageDraw, layout_mode: str, font: ImageFont.FreeTypeFont,
                         width=W, height=H, aspect_ratio="9:16"):
    """Small schematic of how the source frame will be framed."""
    top, bottom = int(height * .225), int(height * .52)
    frame_w = min(900, int((bottom - top) * 16 / 9))
    frame_h = int(frame_w * 9 / 16)
    x0 = (width - frame_w) // 2
    inner_top = top + (bottom - top - frame_h) // 2

    draw.rounded_rectangle([x0, inner_top, x0 + frame_w, inner_top + frame_h],
                           radius=14, outline=(90, 98, 120), width=3)
    draw.text((x0 + 14, inner_top + 10), "SOURCE 16:9", font=font, fill=(120, 130, 155))

    label = {
        "auto": "AUTO  ·  per-shot",
        "track": "TRACK  ·  face crop",
        "wide": "WIDE  ·  full frame",
        "fit": "WIDE  ·  full frame",
        "general": "GENERAL  ·  blurred bed",
        "blur": "GENERAL  ·  blurred bed",
        "center": "CENTER  ·  fixed crop",
    }.get((layout_mode or "auto").lower(), "AUTO")

    if (layout_mode or "").lower() in ("track", "center"):
        rw, rh = map(int, aspect_ratio.split(":"))
        cw = int(frame_h * rw / rh)
        cx = x0 + frame_w // 2
        draw.rectangle([cx - cw // 2, inner_top, cx + cw // 2, inner_top + frame_h],
                       outline=(0, 240, 255), width=4)
        draw.ellipse([cx - 46, inner_top + frame_h // 2 - 60,
                      cx + 46, inner_top + frame_h // 2 + 32],
                     outline=(0, 240, 255), width=4)
    elif (layout_mode or "").lower() in ("wide", "fit"):
        draw.rectangle([x0 + 4, inner_top + 4, x0 + frame_w - 4, inner_top + frame_h - 4],
                       outline=(0, 240, 255), width=4)
    else:
        content_h = int(frame_h * 0.42)
        fy0 = inner_top + (frame_h - content_h) // 2
        draw.rectangle([x0 - 250, inner_top, x0 + frame_w + 250, inner_top + frame_h],
                       outline=(70, 80, 105), width=2)
        draw.rectangle([x0, fy0, x0 + frame_w, fy0 + content_h],
                       outline=(0, 240, 255), width=4)

    draw.text((x0, inner_top + frame_h + 22), f"→ {aspect_ratio} {width}x{height}   {label}",
              font=font, fill=(210, 216, 230))


def render_caption_preview(
    font_name: str = "The Bold Font",
    font_size: int = 72,
    primary_color: str = "#FFFFFF",
    highlight_color: str = "#FFE600",
    headline_banner: str = "HUGE MISTAKE",
    caption_text: str = "this one change fixed everything",
    active_word: int = 2,
    layout_mode: str = "auto",
    show_safe_zones: bool = True,
    aspect_ratio: str = "9:16",
    max_words: int = 4,
    caption_pos: Optional[float] = None,
) -> bytes:
    """Render the preview PNG and return its bytes."""
    rw, rh = map(int, aspect_ratio.split(":"))
    W, H = 1080, int(1080 * rh / rw)
    scale = H / 1920
    effective_size = max(24, int(font_size * scale))
    img = Image.new("RGB", (W, H), (10, 11, 15))
    draw = ImageDraw.Draw(img)
    _vertical_gradient(draw, W, H)

    ui_font = _load_font("Montserrat Black", max(16, int(30 * scale)))
    cap_font = _load_font(font_name, effective_size)
    banner_font = _load_font(font_name, max(20, int(effective_size * 0.66)))

    # Simulated phone safe zones (Shorts UI).
    if show_safe_zones:
        draw.rectangle([0, 0, W, int(150 * scale)], outline=(60, 66, 84), width=2)
        draw.rectangle([0, H - int(330 * scale), W, H], outline=(60, 66, 84), width=2)
        draw.text((24, int(108 * scale)), "TOP UI SAFE AREA", font=ui_font, fill=(90, 98, 120))
        draw.text((24, H - int(300 * scale)), "BOTTOM UI SAFE AREA", font=ui_font, fill=(90, 98, 120))

    _draw_layout_diagram(draw, layout_mode, ui_font, W, H, aspect_ratio)

    # Headline banner (top third).
    if headline_banner and headline_banner.strip():
        text = headline_banner.strip().upper()
        tw = draw.textlength(text, font=banner_font)
        if tw > W * .86:
            banner_font = _load_font(font_name, max(12, int(effective_size * .66 * W * .86 / tw)))
            tw = draw.textlength(text, font=banner_font)
        pad_x, pad_y = 34, 20
        bw, bh = tw + pad_x * 2, int(effective_size * 0.66) + pad_y * 2
        bx = (W - bw) / 2
        by = int(H * .156)
        draw.rounded_rectangle([bx, by, bx + bw, by + bh], radius=16, fill=(12, 12, 14))
        _text_center(draw, W / 2, by + bh / 2, text, banner_font, _hex_to_rgb("#FFE600"),
                     stroke=3, stroke_fill=(0, 0, 0))

    # Caption line (lower third) with a single highlighted active word.
    words = caption_text.split()
    if words:
        idx = max(0, min(active_word, len(words) - 1))
        # Show the caption block containing the selected word, like the render.
        block_start = (idx // max_words) * max_words
        words = words[block_start:block_start + max_words]
        idx -= block_start
        gap = max(8, int(effective_size * 0.22))
        max_line_w = int(W * 0.90)

        def measure(chunk):
            if not chunk:
                return 0.0
            return sum(draw.textlength(w.upper(), font=cap_font) for w in chunk) + gap * (len(chunk) - 1)

        # Split into up to two balanced lines when a single line would overflow.
        if measure(words) > max_line_w and len(words) > 2:
            split = min(range(1, len(words)),
                        key=lambda k: abs(measure(words[:k]) - measure(words[k:])))
            lines = [words[:split], words[split:]]
        else:
            lines = [words]

        # If it still overflows, shrink the effective size for this preview.
        worst = max(measure(line) for line in lines)
        if worst > max_line_w:
            scale = max_line_w / worst
            cap_font = _load_font(font_name, max(12, int(effective_size * scale)))

        line_h = int(effective_size * 1.18)
        if caption_pos is None:
            # Legacy lower-third: the last line sits at 80% of the canvas.
            center_y = int(H * 0.80) - (len(lines) - 1) * line_h // 2
        else:
            try:
                center_y = int(H * min(max(float(caption_pos), 0.0), 1.0))
            except (TypeError, ValueError):
                center_y = int(H * 0.80) - (len(lines) - 1) * line_h // 2
        for li, line in enumerate(lines):
            widths = [draw.textlength(w.upper(), font=cap_font) for w in line]
            total = sum(widths) + gap * (len(line) - 1)
            x = (W - total) / 2
            y = int(center_y + (li - (len(lines) - 1) / 2) * line_h)
            # Map this line's words back to the global active index.
            base = 0 if li == 0 else len(lines[0])
            for i, w in enumerate(line):
                gi = base + i
                color = _hex_to_rgb(highlight_color) if gi == idx else _hex_to_rgb(primary_color)
                draw.text((x, y), w.upper(), font=cap_font, fill=color, anchor="lm",
                          stroke_width=max(3, int(7 * H / 1920)), stroke_fill=(0, 0, 0))
                x += widths[i] + gap

    # Corner readout.
    readout = f"{font_name} · {int(font_size)}px · {layout_mode.upper()}"
    draw.text((24, int(54 * H / 1920)), readout, font=ui_font, fill=(150, 160, 185))

    import io
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=3)
    return buf.getvalue()
