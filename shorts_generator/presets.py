"""Named caption styles shared by the render pipeline, API and Studio preview."""

from __future__ import annotations

from typing import Dict, Optional

DEFAULT_PRESET = "classic"


def _base_style() -> Dict:
    """The known-good caption style shared by every preset for now."""
    return {
        "font_name": "The Bold Font",
        "font_size": 72,
        "caption_color": "#FFFFFF",
        "highlight_color": "#FFE600",
        "max_words": 4,        # words per caption block (short, one-line)
        "margin_v": 360,       # distance from the bottom edge
        "banner_size": 54,     # headline sticker size
    }


def _preset(key: str, label: str, description: str, **overrides) -> Dict:
    style = _base_style()
    style.update(overrides)
    style.update({"key": key, "label": label, "description": description})
    return style


PRESETS: Dict[str, Dict] = {
    "classic": _preset(
        "classic", "Classic",
        "72px · white text · yellow active word · 4-word lower-third lines",
    ),
    "hormozi": _preset(
        "hormozi", "Hormozi",
        "92px · Anton · lime active word · bold, short 3-word phrases",
        font_name="Anton", font_size=92, highlight_color="#B6FF4D", max_words=3,
    ),
    "minimal": _preset(
        "minimal", "Minimal",
        "50px · Montserrat · soft white · calm 6-word lines",
        font_name="Montserrat Black", font_size=50, highlight_color="#C7D2FE", max_words=6,
    ),
    "documentary": _preset(
        "documentary", "Documentary",
        "60px · Bebas Neue · ice blue active word · 7-word narrative lines",
        font_name="Bebas Neue", font_size=60, highlight_color="#80DEEA", max_words=7,
    ),
}


def get_preset(key: Optional[str]) -> Dict:
    """Return a preset by key, falling back to the default."""
    return dict(PRESETS.get((key or "").strip().lower(), PRESETS[DEFAULT_PRESET]))


def list_presets() -> list:
    """Ordered list of presets for the UI (default first)."""
    order = [DEFAULT_PRESET] + [k for k in PRESETS if k != DEFAULT_PRESET]
    return [dict(PRESETS[k]) for k in order]


def resolve_style(job: Dict) -> Dict:
    """Merge a job's preset with any explicit per-job overrides.

    A preset supplies the base; explicit `caption_size` / `caption_color` /
    `highlight_color` / `font_name` on the job win when present. This keeps the
    Studio (which sends explicit values) and headless API callers (which may
    send only a preset) consistent.
    """
    style = get_preset(job.get("caption_preset"))
    if job.get("font_name"):
        style["font_name"] = job["font_name"]
    if job.get("caption_size"):
        style["font_size"] = int(job["caption_size"])
    if job.get("caption_color"):
        style["caption_color"] = job["caption_color"]
    if job.get("highlight_color"):
        style["highlight_color"] = job["highlight_color"]
    if job.get("caption_max_words"):
        style["max_words"] = int(job["caption_max_words"])
    if job.get("caption_margin_v"):
        style["margin_v"] = int(job["caption_margin_v"])
    return style
