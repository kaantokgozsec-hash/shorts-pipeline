"""Background Job Pipeline Worker.

Executes the end-to-end generation process in a detached background thread:
1. Ingestion (yt-dlp or local file)
2. Transcription (faster-whisper on CUDA RTX 4050)
3. Viral highlight ranking (DeepSeek 4.1 Flash / Gemini Flash)
4. MediaPipe Tasks BlazeFace 9:16 Centroid Cropping with EMA Pan
5. Kinetic Word-by-Word Subtitle Burn-In

Updates persistent disk state continuously so browser refresh (F5) preserves all progress.
"""

import os
import sys
import threading
import traceback
from typing import Dict, List, Optional

from . import data_manager
from .highlights import get_highlights
from .local.clipper import crop_highlights_local
from .local.downloader import download_youtube_local
from .local.llm import call_local_llm
from .local.transcriber import transcribe_local


def _execute_pipeline_job(job_id: str):
    """Worker function executed inside a background thread."""
    job = data_manager.get_job(job_id)
    if not job:
        return

    url = job["url"]
    num_clips = job.get("num_clips", 3)
    aspect_ratio = job.get("aspect_ratio", "9:16")
    font_name = job.get("font_name", "The Bold Font")
    bgm_type = job.get("bgm_type", "snowfall_ambient")
    voice_name = job.get("voice_name", "en-US-AndrewMultilingualNeural")

    data_manager.update_job(
        job_id,
        status="processing",
        progress=5,
        stage="Initializing local pipeline & hardware engines...",
        log_line="Initializing pipeline on RTX 4050 / CUDA...",
    )

    try:
        # Load latest settings (picks up any newly saved API keys)
        settings = data_manager.load_settings()

        # --- STEP 1: Ingestion ---
        def on_download_progress(pct: int, detail: str):
            p = 5 + int(pct * 0.15)
            data_manager.update_job(
                job_id,
                progress=p,
                stage=f"[1/5] Ingesting source video: {detail}",
            )

        data_manager.update_job(
            job_id,
            progress=5,
            stage="[1/5] Connecting to YouTube / preparing stream...",
            log_line=f"Fetching video source: {url}",
        )
        source_path = download_youtube_local(url, fmt="720", progress_callback=on_download_progress)
        source_name = os.path.basename(source_path)
        data_manager.update_job(
            job_id,
            progress=20,
            title=f"Shorts: {source_name}",
            log_line=f"Source video ready: {source_name}",
        )

        # --- STEP 2: Transcription ---
        def on_transcribe_progress(current_s: float, total_s: float):
            pct = int((current_s / total_s) * 100) if total_s > 0 else 0
            p = 20 + int(pct * 0.35)
            cur_min = int(current_s // 60)
            tot_min = int(total_s // 60)
            data_manager.update_job(
                job_id,
                progress=p,
                stage=f"[2/5] Transcribing audio (CUDA): {cur_min}m/{tot_min}m ({pct}%)...",
            )

        data_manager.update_job(
            job_id,
            progress=22,
            stage="[2/5] Initializing Whisper model on CUDA...",
            log_line="Running faster-whisper with millisecond word timestamps...",
        )
        transcript = transcribe_local(source_path, progress_callback=on_transcribe_progress)
        segments_count = len(transcript.get("segments", []))
        total_duration = transcript.get("duration", 0.0)
        data_manager.update_job(
            job_id,
            progress=55,
            log_line=f"Transcribed {segments_count} segments ({total_duration:.1f}s audio duration).",
        )

        # --- STEP 3: Highlight Scoring (DeepSeek 4.1 Flash) ---
        provider = settings.get("llm_provider", "deepseek")
        model_name = settings.get("deepseek_model", "deepseek-4.1-flash")
        data_manager.update_job(
            job_id,
            progress=60,
            stage=f"[3/5] Scoring viral hooks with {provider.upper()} ({model_name})...",
            log_line=f"Analyzing transcript for viral hooks using {provider}...",
        )

        highlights_res = get_highlights(transcript, num_clips=num_clips, llm_fn=call_local_llm)
        all_highlights: List[Dict] = highlights_res.get("highlights", [])
        if not all_highlights:
            raise RuntimeError("LLM highlight scoring returned 0 candidate clips.")

        top = sorted(all_highlights, key=lambda h: int(h.get("score", 0)), reverse=True)[:num_clips]
        data_manager.update_job(
            job_id,
            progress=70,
            log_line=f"Extracted top {len(top)} viral moments (Highest score: {top[0].get('score', 0)}/100).",
        )

        # --- STEP 4 & 5: MediaPipe Face Centroid Cropping & Subtitles ---
        data_manager.update_job(
            job_id,
            progress=75,
            stage="[4/5] MediaPipe BlazeFace tracking & dynamic 9:16 cropping...",
            log_line="Starting frame-by-frame face centroid tracking with EMA stabilization...",
        )

        # Process each clip with progress updates
        out_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "output"))
        os.makedirs(out_dir, exist_ok=True)
        rendered_shorts = []

        for idx, h in enumerate(top, 1):
            clip_title = h.get("title", f"Short {idx}")
            data_manager.update_job(
                job_id,
                progress=75 + int((idx / len(top)) * 20),
                stage=f"[4/5] Rendering Short {idx}/{len(top)}: '{clip_title}'...",
                log_line=f"Cropping & applying kinetic subtitles for #{idx} ({h.get('start_time'):.1f}s -> {h.get('end_time'):.1f}s)...",
            )
            out_filename = f"{job_id}_short_{idx:02d}.mp4"
            out_path = os.path.join(out_dir, out_filename)

            from .local.clipper import crop_clip_local
            v_hook = h.get("voiceover_hook") or h.get("hook_sentence") or ""
            banner = h.get("headline_banner") or h.get("title") or ""

            crop_clip_local(
                source_path=source_path,
                start_time=float(h["start_time"]),
                end_time=float(h["end_time"]),
                aspect_ratio=aspect_ratio,
                out_path=out_path,
                transcript=transcript,
                voiceover_hook=v_hook,
                headline_banner=banner,
                bgm_type=bgm_type,
                font_name=font_name,
                voice_name=voice_name,
            )

            rendered_shorts.append({
                "index": idx,
                "title": clip_title,
                "hook_sentence": h.get("hook_sentence", ""),
                "voiceover_hook": v_hook,
                "headline_banner": banner,
                "score": h.get("score", 90),
                "virality_reason": h.get("virality_reason", ""),
                "start_time": h.get("start_time"),
                "end_time": h.get("end_time"),
                "filename": out_filename,
                "file_path": out_path,
                "file_size": os.path.getsize(out_path) if os.path.exists(out_path) else 0,
            })

            data_manager.update_job(
                job_id,
                shorts=rendered_shorts,
                log_line=f"Short #{idx} rendered successfully ({os.path.getsize(out_path):,} bytes).",
            )

        # --- COMPLETE ---
        data_manager.update_job(
            job_id,
            status="completed",
            progress=100,
            stage="All Shorts Successfully Generated!",
            shorts=rendered_shorts,
            log_line=f"Pipeline complete! {len(rendered_shorts)} finalized Shorts ready in output directory.",
        )

    except Exception as e:
        err_msg = str(e)
        trace = traceback.format_exc()
        print(f"[pipeline_runner] Job {job_id} failed: {err_msg}\n{trace}", file=sys.stderr)
        data_manager.update_job(
            job_id,
            status="failed",
            error=err_msg,
            stage=f"Failed: {err_msg}",
            log_line=f"CRITICAL ERROR: {err_msg}",
        )


def launch_job_in_background(job_id: str):
    """Spawns execution in a detached daemon thread."""
    t = threading.Thread(target=_execute_pipeline_job, args=(job_id,), daemon=True)
    t.start()
