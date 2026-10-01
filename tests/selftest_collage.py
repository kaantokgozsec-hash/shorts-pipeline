import os
import subprocess
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

FF = os.environ.get("FFMPEG_BIN", "ffmpeg")
TMP = os.path.join(os.environ.get("TEMP", "."), "collage_selftest")
os.makedirs(TMP, exist_ok=True)
os.environ.setdefault("COLLAGE_MAX_SECONDS", "4")

from shorts_generator import collage


def make_video(path, seconds, size, pattern="testsrc", audio=True):
    cmd = [FF, "-y", "-loglevel", "error",
           "-f", "lavfi", "-i", f"{pattern}=size={size}:rate=30:duration={seconds}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p"]
    if audio:
        cmd += ["-c:a", "aac", "-shortest"]
    cmd += [path]
    subprocess.run(cmd, check=True)


def test_plan_pairs():
    tops = [{"path": f"m{i}.mp4"} for i in range(5)]
    bottoms = [{"path": f"g{i}.mp4"} for i in range(2)]
    pairs = collage.plan_pairs(tops, bottoms, 7, seed=1)
    assert len(pairs) == 7
    assert all(p["top"]["path"].startswith("m") and p["bottom"]["path"].startswith("g") for p in pairs)
    # empty side falls back to the other
    assert len(collage.plan_pairs(tops, [], 3)) == 3
    assert collage.plan_pairs([], [], 3) == []
    print("  plan_pairs OK")


def test_build():
    top = os.path.join(TMP, "meme.mp4")       # short
    bottom = os.path.join(TMP, "game.mp4")    # long -> main
    make_video(top, 2, "320x240", "testsrc")
    make_video(bottom, 5, "640x360", "smptebars")
    out = os.path.join(TMP, "collage.mp4")
    collage.build_collage(top, bottom, out, main_slot="auto", fps=60, verbose=False)

    pr = collage.probe_media(out)
    assert pr["width"] == 1080 and pr["height"] == 1920, (pr["width"], pr["height"])
    assert abs(pr["fps"] - 60) < 0.5, pr["fps"]
    # main = longer (bottom, 5s) but capped by COLLAGE_MAX_SECONDS=4
    assert 3.5 <= pr["duration"] <= 4.5, pr["duration"]
    assert pr["has_audio"], "collage lost audio"
    print(f"  build OK ({pr['duration']}s {pr['width']}x{pr['height']} {pr['fps']:.0f}fps)")


def test_mute():
    top = os.path.join(TMP, "meme.mp4")
    bottom = os.path.join(TMP, "game.mp4")
    out = os.path.join(TMP, "muted.mp4")
    collage.build_collage(top, bottom, out, top_muted=True, bottom_muted=True,
                          main_slot="top", fps=30, verbose=False)
    pr = collage.probe_media(out)
    # both muted -> no audio stream
    assert not pr["has_audio"], "expected a silent collage when both sides are muted"
    assert abs(pr["fps"] - 30) < 0.5, pr["fps"]
    print("  mute OK (silent, 30fps)")


def test_split():
    from shorts_generator.collage import _split_heights
    assert _split_heights(1920, 0.5) == (960, 960)
    th, bh = _split_heights(1920, 0.65)
    assert th + bh == 1920 and th > bh, (th, bh)
    th2, bh2 = _split_heights(1920, 0.30)
    assert th2 + bh2 == 1920 and th2 < bh2, (th2, bh2)
    assert _split_heights(1920, 0.05)[0] >= 2  # clamped, never degenerate
    print("  split OK")


def test_length_follows_top():
    top = os.path.join(TMP, "meme_short.mp4")   # 2s -> defines length
    bottom = os.path.join(TMP, "game_long.mp4")  # 5s -> trimmed + randomized
    make_video(top, 2, "320x240", "testsrc")
    make_video(bottom, 5, "640x360", "smptebars")
    out = os.path.join(TMP, "len_top.mp4")
    collage.build_collage(top, bottom, out, main_slot="top", fps=30,
                          randomize="bottom", split=0.65, verbose=False)
    pr = collage.probe_media(out)
    assert abs(pr["duration"] - 2.0) < 0.4, pr["duration"]
    print(f"  length-follows-meme OK ({pr['duration']}s)")


if __name__ == "__main__":
    print("collage self-test")
    test_plan_pairs()
    test_split()
    test_build()
    test_length_follows_top()
    test_mute()
    print("ALL PASS")
