import os
import sys
import subprocess
import tempfile

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

FF = os.environ.get("FFMPEG_BIN", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE_BIN", "ffprobe")
TMP = tempfile.mkdtemp(prefix="clipper_selftest_")
os.makedirs(TMP, exist_ok=True)

from shorts_generator.local import reframe as rf


def make_landscape(path, seconds=8):
    subprocess.run([FF, "-y", "-loglevel", "error",
                    "-f", "lavfi", "-i", f"testsrc=size=1280x720:rate=30:duration={seconds}",
                    "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", path],
                   check=True)


def make_vertical(path, seconds=6):
    subprocess.run([FF, "-y", "-loglevel", "error",
                    "-f", "lavfi", "-i", f"testsrc=size=720x1280:rate=30:duration={seconds}",
                    "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", path],
                   check=True)


def has_audio(path):
    res = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "a:0",
                          "-show_entries", "stream=codec_type", "-of", "csv=p=0", path],
                         capture_output=True, text=True, check=True,
                         encoding="utf-8", errors="replace")
    return "audio" in res.stdout


def main():
    src = os.path.join(TMP, "source.mp4")
    make_landscape(src, seconds=8)

    # Fake a moving face so the TRACK camera path (and punch-ins) are exercised.
    class FakeDet:
        def __init__(self, *a, **k):
            self.n = 0

        def detect(self, frame):
            self.n += 1
            cx = 200 + (self.n * 5) % 500
            return [{"box": [cx, 150, 110, 110], "score": 12100}]

        def close(self):
            pass

    rf.FaceDetector = FakeDet

    transcript = {
        "duration": 8.0,
        "segments": [{
            "start": 0.0, "end": 6.0, "text": "This one trick changed everything.",
            "words": [
                {"word": "This", "start": 0.2, "end": 0.5},
                {"word": "one", "start": 0.5, "end": 0.7},
                {"word": "trick", "start": 0.7, "end": 1.1},
                {"word": "changed", "start": 1.1, "end": 1.5},
                {"word": "everything.", "start": 1.5, "end": 2.2},
            ],
        }],
    }

    out = os.path.join(TMP, "short_01.mp4")
    # voice_name="none" used to crash crop_clip_local with NameError: shutil
    from shorts_generator.local.clipper import crop_clip_local
    crop_clip_local(
        source_path=src,
        start_time=0.0,
        end_time=6.0,
        aspect_ratio="9:16",
        out_path=out,
        transcript=transcript,
        voiceover_hook="You need to hear this",
        headline_banner="HUGE MISTAKE",
        bgm_type="snowfall_ambient",
        font_name="The Bold Font",
        voice_name="none",
    )

    assert os.path.exists(out) and os.path.getsize(out) > 10000, "no output"
    w, h, fps, n = rf.probe_video(out)
    assert (w, h) == (1080, 1920), (w, h)
    assert has_audio(out), "final clip has no audio"
    assert n > 0
    print(f"clipper end-to-end OK ({w}x{h}, {n} frames, audio present, {os.path.getsize(out):,} bytes)")

    # --- Direct clip mode: the whole file is fitted with no analysis and no crop. ---
    class ExplodingDetector:
        def __init__(self, *args, **kwargs):
            raise AssertionError("direct mode must not run face analysis")

        def detect(self, frame):
            raise AssertionError("direct mode must not run face detection")

        def close(self):
            pass

    rf.FaceDetector = ExplodingDetector
    vertical_src = os.path.join(TMP, "vertical.mp4")
    make_vertical(vertical_src, seconds=6)
    direct_out = os.path.join(TMP, "short_direct.mp4")
    crop_clip_local(
        source_path=vertical_src,
        start_time=0.0,
        end_time=6.0,
        aspect_ratio="9:16",
        out_path=direct_out,
        transcript=transcript,
        voiceover_hook="",
        headline_banner="",
        bgm_type="none",
        font_name="The Bold Font",
        voice_name="none",
        direct=True,
        caption_pos=0.5,
    )

    assert os.path.exists(direct_out) and os.path.getsize(direct_out) > 10000, "no direct output"
    w, h, fps, n = rf.probe_video(direct_out)
    assert (w, h) == (1080, 1920), (w, h)
    assert has_audio(direct_out), "direct clip has no audio"
    print(f"direct clip OK ({w}x{h}, audio present, {os.path.getsize(direct_out):,} bytes, no analysis)")


if __name__ == "__main__":
    main()
