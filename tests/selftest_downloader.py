import os
import sys
import tempfile

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

os.environ.setdefault("MEME_ROOT", tempfile.mkdtemp(prefix="memes_"))
from shorts_generator import meme_downloader as md


def test_normalize():
    assert md.normalize_urls("instagram.com/somepage/") == ["https://instagram.com/somepage/reels/"]
    # already a reel -> untouched
    assert md.normalize_urls("https://www.instagram.com/reel/ABC123/") == ["https://www.instagram.com/reel/ABC123/"]
    # reels_only off -> untouched
    assert md.normalize_urls("instagram.com/somepage/", reels_only=False) == ["https://instagram.com/somepage/"]
    # non-IG untouched
    assert md.normalize_urls("https://www.tiktok.com/@user") == ["https://www.tiktok.com/@user"]
    assert md.normalize_urls("") == []
    print("  normalize_urls OK")


def test_format():
    fmt = md._quality_format("1080")
    assert "1080" in fmt
    assert "avc1" in fmt, "should prefer H.264 at the source"
    assert "avc1" in md._quality_format("best")
    assert "720" in md._quality_format("720p")
    print("  quality format OK (prefers avc1/mp4a)")


def test_targets():
    root = os.environ["MEME_ROOT"]
    os.makedirs(os.path.join(root, "Memes"), exist_ok=True)
    open(os.path.join(root, "Memes", "x.mp4"), "wb").close()
    info = md.list_targets()
    names = [t["name"] for t in info["targets"]]
    assert "Memes" in names, names
    memes = next(t for t in info["targets"] if t["name"] == "Memes")
    assert memes["count"] == 1, memes
    assert info["default"] == "Memes"
    dest = md.resolve_target("Memes")
    assert dest.is_dir()
    # relative name resolves under root; absolute path is honoured
    absdest = md.resolve_target(os.path.join(root, "Custom"))
    assert absdest.is_dir()
    print("  targets OK")


def test_job_store():
    job = md.create_job({"urls": ["https://x/y"], "target": "Memes"})
    assert job["status"] == "queued"
    md.update_job(job["id"], progress=50, log_line="half")
    got = md.get_job(job["id"])
    assert got["progress"] == 50 and any("half" in l for l in got["logs"])
    assert md.delete_job(job["id"]) is True
    assert md.get_job(job["id"]) is None
    print("  job store OK")


if __name__ == "__main__":
    print("downloader self-test")
    test_normalize()
    test_format()
    test_targets()
    test_job_store()
    print("ALL PASS")
