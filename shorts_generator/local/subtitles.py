"""Kinetic Word-by-Word Subtitle Generator for Vertical Shorts.

Improvements over the v1 fixed-3-word renderer:

1. **Semantic chunking** — captions break on punctuation, a character budget and
   a max on-screen duration instead of blindly every 3 words, so lines never
   dangle a single orphan word or sit on screen for 4 seconds.
2. **Single-word karaoke highlight** with a scale pop (90% -> 108% over ~110 ms),
   the style the big retention channels use.
3. **Correct caption size.** The old stylesheet used 64 px at a 1920-tall
   PlayRes, which renders tiny; the defaults here are tuned for a native
   1080x1920 frame.
4. **Pop-in hook banner** for the first seconds.
5. Frame-accurate ASS burned directly via FFmpeg.
"""

import os
import subprocess
from typing import Dict, List, Optional

# Native output canvas. Keeping PlayRes == render size means 1 script px == 1
# screen px, so the sizes below are literally on-screen pixels.
PLAY_RES_X = 1080
PLAY_RES_Y = 1920

DEFAULT_FONT_SIZE = 72
DEFAULT_BANNER_SIZE = 54
DEFAULT_MARGIN_V = 360         # lower third, clear of the Shorts UI
MAX_WORDS_PER_BLOCK = 4        # punchy 1-line blocks
MAX_CHARS_PER_BLOCK = 16
MAX_BLOCK_DURATION = 1.6


def _format_ass_timestamp(seconds: float) -> str:
    total_cs = max(0, int(round(seconds * 100)))
    cs = total_cs % 100
    total_s = total_cs // 100
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _ass_escape(text: str) -> str:
    """Escape characters that would break an ASS Dialogue line."""
    return (
        text.replace("\\", "\\\\")
        .replace("{", "(")
        .replace("}", ")")
        .replace("\n", " ")
    )


def _chunk_words(
    words: List[Dict],
    max_chars: int = MAX_CHARS_PER_BLOCK,
    max_duration: float = MAX_BLOCK_DURATION,
    max_words: int = MAX_WORDS_PER_BLOCK,
) -> List[List[Dict]]:
    """Group words into short 1-line caption blocks.

    Breaks on sentence punctuation, a word budget, a character budget and a
    max on-screen duration — whichever comes first. Keeping blocks to ~4 words
    is what makes the caption read as a caption instead of a paragraph.
    """
    blocks: List[List[Dict]] = []
    current: List[Dict] = []
    block_start = 0.0

    for w in words:
        text = str(w.get("word", "")).strip()
        if not text:
            continue
        if not current:
            block_start = float(w["start"])

        candidate_len = sum(len(str(x.get("word", "")).strip()) + 1 for x in current) + len(text)
        candidate_dur = float(w["end"]) - block_start

        if current and (
            candidate_len > max_chars
            or candidate_dur > max_duration
            or len(current) >= max_words
        ):
            blocks.append(current)
            current = []
            block_start = float(w["start"])

        current.append(w)

        if text and text[-1] in ".!?":
            blocks.append(current)
            current = []

    if current:
        blocks.append(current)
    return blocks


def _wrap_two_lines(block: List[Dict]) -> str:
    return " ".join(str(w.get("word", "")).strip() for w in block).strip().upper()


def _to_ass_color(value: str, default: str = "#FFFFFF") -> str:
    """Accept '#RRGGBB' or an existing '&HAABBGGRR' and return ASS '&HAABBGGRR'."""
    v = (value or "").strip()
    if v.upper().startswith("&H"):
        return v
    v = v.lstrip("#")
    if len(v) == 3:
        v = "".join(c * 2 for c in v)
    if len(v) != 6:
        v = default.lstrip("#")
    r, g, b = v[0:2], v[2:4], v[4:6]
    return f"&H00{b}{g}{r}".upper()


def _to_ass_inline(value: str, default: str = "#FFFFFF") -> str:
    """ASS inline colour tag body, e.g. '&HBBGGRR&'."""
    ass = _to_ass_color(value, default)      # &HAABBGGRR
    return "&H" + ass[4:] + "&"


def generate_kinetic_ass_subtitles(
    segments: List[Dict],
    out_ass_path: str,
    headline_banner: Optional[str] = None,
    font_name: str = "The Bold Font",
    font_size: int = DEFAULT_FONT_SIZE,
    primary_color: str = "#FFFFFF",
    highlight_color: str = "#FFE600",
    outline_color: str = "&H00000000",     # Deep Black Outline
    alignment: int = 2,                    # Bottom Center
    margin_v: int = DEFAULT_MARGIN_V,
    banner_size: int = DEFAULT_BANNER_SIZE,
    max_words: int = MAX_WORDS_PER_BLOCK,
    canvas_width: int = PLAY_RES_X,
    canvas_height: int = PLAY_RES_Y,
    caption_pos: Optional[float] = None,
    chunk: bool = True,
) -> str:
    """Generate an Advanced SubStation Alpha script with word-level pop animation.

    ``caption_pos`` (0..1 of the canvas height) anchors the caption block's
    **center** anywhere on screen (e.g. ``0.5`` = middle line). ``None`` keeps
    the legacy bottom-third ``alignment``/``margin_v`` placement.
    ``chunk=False`` burns each supplied segment as exactly one reviewed line
    (used by the Careful captions flow so the approved text is what appears).
    """
    primary_ass = _to_ass_color(primary_color, "#FFFFFF")
    outline = max(1, round(7 * canvas_height / PLAY_RES_Y))
    shadow = max(1, round(3 * canvas_height / PLAY_RES_Y))
    highlight_ass = _to_ass_color(highlight_color, "#FFE600")
    # Inline colour tags use &HBBGGRR& (no alpha), unlike the style colours.
    primary_inline = _to_ass_inline(primary_color, "#FFFFFF")
    highlight_inline = _to_ass_inline(highlight_color, "#FFE600")

    # Arbitrary on-screen placement: \an5 puts the block's center on \pos.
    pos_tag = ""
    if caption_pos is not None:
        try:
            position = min(max(float(caption_pos), 0.0), 1.0)
            pos_tag = "{\\an5\\pos(%d,%d)}" % (round(canvas_width / 2), round(position * canvas_height))
        except (TypeError, ValueError):
            pos_tag = ""

    header = f"""[Script Info]
Title: Viral Kinetic Subtitles
ScriptType: v4.00+
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.601
PlayResX: {canvas_width}
PlayResY: {canvas_height}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font_name},{font_size},{primary_ass},&H000000FF,{outline_color},&H80000000,-1,0,0,0,100,100,1,0,1,{outline},{shadow},{alignment},40,40,{margin_v},1
Style: HeadlineBanner,{font_name},{banner_size},{highlight_ass},&H000000FF,&H00000000,&HA0000000,-1,0,0,0,100,100,1,0,3,9,0,8,50,50,190,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events: List[str] = []

    # Viral hook headline banner for the first ~3.6s, with a quick pop.
    if headline_banner and headline_banner.strip():
        banner_clean = _ass_escape(headline_banner.strip().upper())
        pop = r"{\fad(120,150)\fscx80\fscy80\t(0,140,\fscx104\fscy104)\t(140,220,\fscx100\fscy100)}"
        events.append(f"Dialogue: 1,0:00:00.00,0:00:03.60,HeadlineBanner,,0,0,0,,{pop}{banner_clean}")

    for seg in segments:
        words = seg.get("words", [])
        if not words:
            text = _ass_escape(str(seg.get("text", "")).strip().upper())
            if text:
                events.append(
                    f"Dialogue: 0,{_format_ass_timestamp(float(seg['start']))},"
                    f"{_format_ass_timestamp(float(seg['end']))},Default,,0,0,0,,{pos_tag}{text}"
                )
            continue

        clean_words = [
            {"word": str(w.get("word", "")).strip(), "start": float(w["start"]), "end": float(w["end"])}
            for w in words
            if str(w.get("word", "")).strip()
        ]
        if not clean_words:
            continue

        for block in (_chunk_words(clean_words, max_words=max_words) if chunk else [clean_words]):
            line_plain = _wrap_two_lines(block)
            for idx, active in enumerate(block):
                w_start = active["start"]
                if idx + 1 < len(block):
                    w_end = max(w_start + 0.05, block[idx + 1]["start"])
                else:
                    w_end = max(w_start + 0.10, active["end"])

                parts = []
                for j, w in enumerate(block):
                    token = _ass_escape(w["word"].upper())
                    if j == idx:
                        parts.append(
                            r"{\c" + highlight_inline +
                            r"\fscx90\fscy90\t(0,110,\fscx108\fscy108)}" + token + r"{\r}"
                        )
                    else:
                        parts.append(r"{\c" + primary_inline + r"}" + token)

                events.append(
                    f"Dialogue: 0,{_format_ass_timestamp(w_start)},"
                    f"{_format_ass_timestamp(w_end)},Default,,0,0,0,,{pos_tag}{' '.join(parts)}"
                )

    content = header + "\n".join(events) + "\n"
    with open(out_ass_path, "w", encoding="utf-8") as f:
        f.write(content)
    return out_ass_path


def apply_ass_subtitles(
    video_path: str,
    segments: List[Dict],
    out_path: str,
    headline_banner: Optional[str] = None,
    font_name: str = "The Bold Font",
    font_size: int = DEFAULT_FONT_SIZE,
    primary_color: str = "#FFFFFF",
    highlight_color: str = "#FFE600",
    margin_v: int = DEFAULT_MARGIN_V,
    banner_size: int = DEFAULT_BANNER_SIZE,
    max_words: int = MAX_WORDS_PER_BLOCK,
    caption_pos: Optional[float] = None,
    chunk: bool = True,
) -> str:
    """Burn kinetic ASS subtitles directly using FFmpeg with fontsdir."""
    ass_path = video_path + ".kinetic.ass"
    fonts_dir = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..", "fonts")
    ).replace("\\", "/").replace(":", "\\:")
    try:
        generate_kinetic_ass_subtitles(
            segments, ass_path, headline_banner=headline_banner, font_name=font_name,
            font_size=font_size, primary_color=primary_color, highlight_color=highlight_color,
            margin_v=margin_v, banner_size=banner_size, max_words=max_words,
            caption_pos=caption_pos, chunk=chunk,
        )
        escaped_ass = ass_path.replace("\\", "/").replace(":", "\\:")
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", video_path,
            "-vf", f"subtitles='{escaped_ass}':fontsdir='{fonts_dir}'",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
            "-pix_fmt", "yuv420p",
            "-c:a", "copy",
            "-movflags", "+faststart",
            out_path,
        ]
        subprocess.run(cmd, check=True)
    finally:
        if os.path.exists(ass_path):
            os.remove(ass_path)
    return out_path


def apply_kinetic_captions(
    video_path: str,
    segments: Optional[List[Dict]],
    out_path: str,
    headline_banner: Optional[str] = None,
    font_name: str = "The Bold Font",
    font_size: int = DEFAULT_FONT_SIZE,
    primary_color: str = "#FFFFFF",
    highlight_color: str = "#FFE600",
    margin_v: int = DEFAULT_MARGIN_V,
    banner_size: int = DEFAULT_BANNER_SIZE,
    max_words: int = MAX_WORDS_PER_BLOCK,
    caption_pos: Optional[float] = None,
    chunk: bool = True,
) -> str:
    """Master entry point: ultra-fast, perfectly-synced kinetic ASS subtitle engine."""
    return apply_ass_subtitles(
        video_path, segments or [], out_path,
        headline_banner=headline_banner, font_name=font_name,
        font_size=font_size, primary_color=primary_color, highlight_color=highlight_color,
        margin_v=margin_v, banner_size=banner_size, max_words=max_words,
        caption_pos=caption_pos, chunk=chunk,
    )
