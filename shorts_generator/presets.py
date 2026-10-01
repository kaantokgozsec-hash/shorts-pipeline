"""Caption style presets.

Every preset currently resolves to the **same** proven "Classic" styling
(72 px, white text, yellow active word, 4-word lower-third lines). The presets
exist so the render pipeline, the REST API and the Studio UI already understand
a *named* caption style — you can give any of them different values later
without touching any other code.

To differentiate a preset, edit its values below. Everything downstream
(rendering, API, preview) reads from here.
"""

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


def _preset(key: str, label: str, description: str) -> Dict:
    style = _base_style()
    style.update({"key": key, "label": label, "description": description})
    return style


PRESETS: Dict[str, Dict] = {
    "classic": _preset(
        "classic", "Classic",
        "72px · white text · yellow active word · 4-word lower-third lines",
    ),
    "hormozi": _preset(
        "hormozi", "Hormozi",
        "Placeholder — currently identical to Classic (will be upgraded)",
    ),
    "minimal": _preset(
        "minimal", "Minimal",
        "Placeholder — currently identical to Classic (will be upgraded)",
    ),
    "documentary": _preset(
        "documentary", "Documentary",
        "Placeholder — currently identical to Classic (will be upgraded)",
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
