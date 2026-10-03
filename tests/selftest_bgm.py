import os
import subprocess
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from shorts_generator import bgm_manager
from shorts_generator.local import voiceover

FF = os.environ.get("FFMPEG_BIN", "ffmpeg")
TMP = os.path.join(os.environ.get("TEMP", "."), "bgm_selftest")
os.makedirs(TMP, exist_ok=True)


def test_library():
    tracks = bgm_manager.list_bgm_tracks()
    assert tracks and tracks[0]["id"] == "none"
    real = [t for t in tracks if t["filename"]]
    assert real, "no bgm tracks found in assets/bgm"
    t = real[0]
    assert "duration" in t and t["duration"] > 0, t
    path = bgm_manager.resolve_bgm_file(t["filename"])
    assert path and path.is_file(), path
    # resolve by id (stem) too
    assert bgm_manager.resolve_bgm_file(t["id"]) is not None
    print(f"  library OK ({len(real)} tracks, first duration {t['duration']}s)")


def test_mix_with_start_and_fade():
    src = os.path.join(TMP, "v.mp4")
    subprocess.run([FF, "-y", "-loglevel", "error",
                    "-f", "lavfi", "-i", "testsrc=size=640x360:rate=30:duration=5",
                    "-f", "lavfi", "-i", "sine=frequency=300:duration=5",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", src],
                   check=True)
    out = os.path.join(TMP, "mixed.mp4")
    voiceover.mix_background_music(src, out, bgm_type="snowfall_ambient",
                                   volume=0.25, start=10.0, fade=0.6)
    assert os.path.exists(out) and os.path.getsize(out) > 0
    dur = voiceover.get_media_duration(out)
    assert abs(dur - 5.0) < 0.4, dur        # length follows the video
    res = subprocess.run([os.environ.get("FFPROBE_BIN", "ffprobe"), "-v", "error",
                          "-select_streams", "a:0", "-show_entries", "stream=codec_name",
                          "-of", "csv=p=0", out],
                         capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert "aac" in res.stdout, res.stdout
    print(f"  mix OK ({dur:.1f}s, start=10s, volume=0.25)")


def test_none_is_copy():
    src = os.path.join(TMP, "v.mp4")
    out = os.path.join(TMP, "none.mp4")
    voiceover.mix_background_music(src, out, bgm_type="none")
    assert os.path.exists(out) and os.path.getsize(out) == os.path.getsize(src)
    print("  none OK (passthrough copy)")


if __name__ == "__main__":
    print("bgm self-test")
    test_library()
    test_mix_with_start_and_fade()
    test_none_is_copy()
    print("ALL PASS")
