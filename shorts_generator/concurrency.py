"""Global concurrency gate for heavy media jobs.

MediaPipe / TFLite, OpenCV and CTranslate2 are native C/C++ libraries. Their
graphs and model instances are **not thread-safe**, and running two of them at
once from different threads has been observed to corrupt the heap and hard-crash
the whole process (`0xc0000409` in `ucrtbase.dll`) — which kills the FastAPI
server with no Python traceback.

The GPU is a single 6 GB RTX 4050 anyway, so there is nothing to gain from
parallel heavy jobs. This module provides one process-wide lock that the clipper
and the collage runner acquire, so only one native-heavy job ever runs at a time.
Network-only work (the meme downloader) does not take this lock.
"""

from __future__ import annotations

import threading

# One media job at a time, process-wide.
HEAVY_LOCK = threading.RLock()


def acquire_heavy(timeout: float | None = None) -> bool:
    return HEAVY_LOCK.acquire(timeout=timeout) if timeout else HEAVY_LOCK.acquire()


def release_heavy() -> None:
    try:
        HEAVY_LOCK.release()
    except RuntimeError:
        pass
