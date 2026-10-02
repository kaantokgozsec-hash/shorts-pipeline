"""Convert non-H.264 videos in the material folders to H.264 / AAC.

WhatsApp, CapCut, phones and most editors only accept H.264 (or H.265) — but
Instagram/TikTok downloads often arrive as VP9 or AV1 inside an .mp4 container.
This walks a folder (default: the whole materials root) and re-encodes anything
that isn't broadly playable.

Usage:
    python tools/make_compatible.py                 # whole materials root
    python tools/make_compatible.py "path/to/folder"
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from shorts_generator import meme_downloader as md  # noqa: E402

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}


def main() -> int:
    root = sys.argv[1] if len(sys.argv) > 1 else md.DEFAULT_ROOT
    root_path = Path(root)
    if not root_path.is_dir():
        print(f"not a folder: {root}")
        return 1

    files = [f for f in root_path.rglob("*") if f.is_file() and f.suffix.lower() in VIDEO_EXTS]
    print(f"scanning {len(files)} video(s) under {root_path}")

    converted = skipped = failed = 0
    for i, f in enumerate(files, 1):
        codecs = md.probe_codecs(str(f))
        if codecs["v"] in ("h264", "hevc"):
            skipped += 1
            continue
        print(f"[{i}/{len(files)}] {f.name} ({codecs['v'] or '?'}) -> ", end="", flush=True)
        try:
            if md.ensure_compatible(str(f), verbose=False):
                converted += 1
                print("H.264 ok")
            else:
                skipped += 1
                print("already fine")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"FAILED: {e}")

    print(f"\ndone: converted={converted} already-ok={skipped} failed={failed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
