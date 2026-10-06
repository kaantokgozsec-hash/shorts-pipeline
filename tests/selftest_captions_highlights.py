import os
import sys
import subprocess

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

FF = os.environ.get("FFMPEG_BIN", "ffmpeg")
TMP = os.path.join(os.environ.get("TEMP", "."), "reframe_selftest")
os.makedirs(TMP, exist_ok=True)

from shorts_generator.local import subtitles as subs
from shorts_generator import highlights as hl


def test_subtitle_chunking():
    words = [
        {"word": " Hey", "start": 0.0, "end": 0.3},
        {"word": " everyone", "start": 0.3, "end": 0.8},
        {"word": " welcome", "start": 0.8, "end": 1.2},
        {"word": " back", "start": 1.2, "end": 1.5},
        {"word": " to", "start": 1.5, "end": 1.6},
        {"word": " the", "start": 1.6, "end": 1.7},
        {"word": " channel.", "start": 1.7, "end": 2.4},
        {"word": " Today", "start": 2.6, "end": 3.0},
        {"word": " we", "start": 3.0, "end": 3.1},
        {"word": " talk", "start": 3.1, "end": 3.4},
        {"word": " money.", "start": 3.4, "end": 3.9},
    ]
    blocks = subs._chunk_words(words, max_chars=18, max_duration=1.8)
    assert len(blocks) >= 3, blocks
    # punctuation must force a break
    joined = [" ".join(w["word"].strip() for w in b) for b in blocks]
    assert any("channel." in j for j in joined)
    print("  chunking OK ->", joined)


def test_ass_render():
    segs = [{"start": 0.0, "end": 2.0, "text": "Hello world", "words": [
        {"word": "Hello", "start": 0.0, "end": 0.5},
        {"word": "world", "start": 0.5, "end": 1.0},
    ]}]
    ass = os.path.join(TMP, "test.ass")
    subs.generate_kinetic_ass_subtitles(segs, ass, headline_banner="BIG SECRET", font_name="The Bold Font")
    txt = open(ass, encoding="utf-8").read()
    assert "PlayResY: 1920" in txt
    assert "BIG SECRET" in txt
    assert r"\fscx90" in txt  # pop animation present
    assert txt.count("Dialogue:") >= 3
    print("  ASS generation OK")


def test_caption_position():
    segs = [{"start": 0.0, "end": 1.0, "text": "Hello world", "words": [
        {"word": "Hello", "start": 0.0, "end": 0.5},
        {"word": "world", "start": 0.5, "end": 1.0},
    ]}]
    middle = os.path.join(TMP, "middle.ass")
    subs.generate_kinetic_ass_subtitles(segs, middle, caption_pos=0.5)
    assert r"\an5\pos(540,960)" in open(middle, encoding="utf-8").read()
    low = os.path.join(TMP, "low.ass")
    subs.generate_kinetic_ass_subtitles(segs, low, caption_pos=0.8)
    assert r"\an5\pos(540,1536)" in open(low, encoding="utf-8").read()
    legacy = os.path.join(TMP, "legacy.ass")
    subs.generate_kinetic_ass_subtitles(segs, legacy)
    assert r"\an5\pos" not in open(legacy, encoding="utf-8").read()
    print("  caption position OK (0.5 -> 540,960 · 0.8 -> 540,1536 · default legacy)")


def test_boundary_snapping():
    transcript = {
        "duration": 30.0,
        "segments": [
            {"start": 0.0, "end": 3.0, "text": "So anyway I was thinking.", "words": [
                {"word": "So", "start": 0.0, "end": 0.3},
                {"word": "anyway", "start": 0.3, "end": 0.9},
                {"word": "I", "start": 0.9, "end": 1.0},
                {"word": "was", "start": 1.0, "end": 1.2},
                {"word": "thinking.", "start": 1.2, "end": 3.0},
            ]},
            {"start": 3.0, "end": 8.0, "text": "The secret nobody tells you.", "words": [
                {"word": "The", "start": 3.0, "end": 3.2},
                {"word": "secret", "start": 3.2, "end": 3.8},
                {"word": "nobody", "start": 3.8, "end": 4.4},
                {"word": "tells", "start": 4.4, "end": 4.8},
                {"word": "you.", "start": 4.8, "end": 8.0},
            ]},
        ],
    }
    # Model cut starts mid-sentence ("nobody") and ends mid-sentence.
    raw = [{"title": "t", "start_time": 3.9, "end_time": 4.7, "score": 70,
            "hook_sentence": "nobody tells", "virality_reason": "secret",
            "voiceover_hook": "", "headline_banner": ""}]
    snapped = hl.snap_highlights_to_transcript(raw, transcript)
    assert snapped, "clip was dropped"
    h = snapped[0]
    assert h["start_time"] <= 3.0 + 1e-6, h  # pulled back to sentence start
    assert h["end_time"] >= 8.0 - 1e-6, h    # grown to sentence end
    print("  boundary snapping OK ->", h["start_time"], h["end_time"])


def test_rerank():
    hs = [{"title": "The money mistake", "hook_sentence": "Why do 90% fail?",
           "virality_reason": "numbers", "score": 50, "start_time": 0, "end_time": 30}]
    out = hl.rerank_highlights(hs)
    assert out[0]["score"] > 50, out
    print("  rerank OK ->", out[0]["score"])


def test_loudnorm():
    src = os.path.join(TMP, "loud_in.mp4")
    subprocess.run([FF, "-y", "-loglevel", "error", "-f", "lavfi",
                    "-i", "testsrc=size=320x180:rate=30:duration=2",
                    "-f", "lavfi", "-i", "sine=frequency=300:duration=2",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", src],
                   check=True)
    from shorts_generator.local.voiceover import normalize_loudness
    out = os.path.join(TMP, "loud_out.mp4")
    normalize_loudness(src, out)
    assert os.path.getsize(out) > 0
    print("  loudnorm OK")


if __name__ == "__main__":
    print("subtitle + highlight self-test")
    test_subtitle_chunking()
    test_ass_render()
    test_caption_position()
    test_boundary_snapping()
    test_rerank()
    test_loudnorm()
    print("ALL PASS")
