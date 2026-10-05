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
import queue
import traceback
from contextlib import nullcontext

# One media job at a time, process-wide.
HEAVY_LOCK = threading.RLock()


def acquire_heavy(timeout: float | None = None) -> bool:
    return HEAVY_LOCK.acquire(timeout=timeout) if timeout else HEAVY_LOCK.acquire()


def release_heavy() -> None:
    try:
        HEAVY_LOCK.release()
    except RuntimeError:
        pass


class JobCancelled(Exception):
    """Raised only at a safe boundary; completed output files stay on disk."""


def check_cancelled(store, job_id: str) -> None:
    job = store.get_job(job_id)
    if not job or job.get("status") in ("cancelled", "cancelling"):
        raise JobCancelled("Cancelled by creator")


class MediaQueue:
    """One FIFO worker for native media work; never spawn a waiting thread per job."""

    def __init__(self, heavy=True):
        self._heavy = heavy
        self._queue = queue.Queue()
        self._lock = threading.Lock()
        self._pending = set()
        self._worker = None

    def submit(self, store, job_id, execute):
        with self._lock:
            if job_id in self._pending:
                return
            self._pending.add(job_id)
            self._queue.put((store, job_id, execute))
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._run, name="studio-media-queue", daemon=True)
                self._worker.start()

    def _run(self):
        while True:
            store, job_id, execute = self._queue.get()
            try:
                check_cancelled(store, job_id)
                with HEAVY_LOCK if self._heavy else nullcontext():
                    check_cancelled(store, job_id)
                    execute(job_id)
            except JobCancelled:
                store.update_job(job_id, status="cancelled")
            except Exception as exc:
                traceback.print_exc()
                try:
                    store.update_job(job_id, status="failed", error=str(exc))
                except Exception:
                    traceback.print_exc()
            finally:
                with self._lock:
                    self._pending.discard(job_id)
                self._queue.task_done()


MEDIA_QUEUE = MediaQueue()
DOWNLOAD_QUEUE = MediaQueue(heavy=False)
