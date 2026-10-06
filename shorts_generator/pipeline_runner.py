"""Background Job Pipeline Worker.

Executes the end-to-end generation process in a detached background thread:
1. Ingestion (yt-dlp or local file)
2. Transcription (faster-whisper on CUDA RTX 4050)
3. Viral highlight ranking (DeepSeek 4.1 Flash / Gemini Flash)
4. MediaPipe Tasks BlazeFace 9:16 Centroid Cropping with EMA Pan
5. Kinetic Word-by-Word Subtitle Burn-In

Updates persistent disk state continuously so browser refresh (F5) preserves all progress.
"""

import json
import os
import sys
import traceback
import time
from pathlib import Path
from typing import Dict, List, Optional

from . import analysis_cache, caption_review, data_manager, presets
from .concurrency import MEDIA_QUEUE, JobCancelled, check_cancelled
from .highlights import build_direct_highlight, build_upload_kit, get_highlights
from .local.downloader import download_youtube_local
from .local.llm import call_local_llm
from .local.transcriber import transcribe_local

OUTPUT_DIR = Path(__file__).resolve().parent.parent / "output"


def _write_upload_sidecars(out_path: str, short: Dict) -> Dict[str, str]:
    """Write the posting kit next to the clip as .json + .txt."""
    base = os.path.splitext(out_path)[0]
    json_path = base + ".upload.json"
    txt_path = base + ".upload.txt"
    kit = {
        "title": short.get("upload_title") or short.get("title", ""),
        "description": short.get("upload_description", ""),
        "hashtags": short.get("hashtags", []),
        "hashtags_text": short.get("hashtags_text", ""),
        "score": short.get("score"),
        "hook_sentence": short.get("hook_sentence", ""),
        "virality_reason": short.get("virality_reason", ""),
        "start_time": short.get("start_time"),
        "end_time": short.get("end_time"),
        "clip_file": os.path.basename(out_path),
    }
    written = {}
    try:
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(kit, f, ensure_ascii=False, indent=2)
        written["upload_json"] = json_path
    except Exception as e:  # noqa: BLE001
        print(f"[pipeline] could not write upload json: {e}", flush=True)

    try:
        text = "\n".join([
            f"TITLE: {kit['title']}",
            "",
            f"DESCRIPTION:\n{kit['description']}" if kit["description"] else "DESCRIPTION:",
            "",
            f"HASHTAGS: {kit['hashtags_text'] or ' '.join('#' + t for t in kit['hashtags'])}",
            "",
            f"HOOK: {kit['hook_sentence']}",
            f"WHY IT WORKS: {kit['virality_reason']}",
            f"VIRAL SCORE: {kit['score']}",
        ])
        with open(txt_path, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        written["upload_txt"] = txt_path
    except Exception as e:  # noqa: BLE001
        print(f"[pipeline] could not write upload txt: {e}", flush=True)
    return written


def _execute_pipeline_job(job_id: str):
    """Worker function executed inside a background thread."""
    job = data_manager.get_job(job_id)
    if not job:
        return

    url = job["url"]
    num_clips = job.get("num_clips", 3)
    aspect_ratio = job.get("aspect_ratio", "9:16")
    bgm_type = job.get("bgm_type", "snowfall_ambient")
    bgm_volume = float(job.get("bgm_volume") if job.get("bgm_volume") is not None else 0.07)
    bgm_start = float(job.get("bgm_start", 0.0) or 0.0)
    bgm_fade = float(job.get("bgm_fade") if job.get("bgm_fade") is not None else 0.6)
    voice_name = job.get("voice_name", "en-US-AndrewMultilingualNeural")
    layout_mode = job.get("layout_mode", "auto")
    direct_clip = bool(job.get("direct_clip"))
    review_captions = bool(job.get("review_captions"))
    caption_pos = job.get("caption_pos")
    caption_pos = float(caption_pos) if caption_pos is not None else None
    # Manual on-screen text overrides whatever the AI wrote for every clip.
    manual_headline = (job.get("headline_text") or "").strip()
    manual_hook = (job.get("hook_text") or "").strip()
    # Caption preset supplies the base style; explicit job fields override it.
    style = presets.resolve_style(job)
    font_name = style["font_name"]

    data_manager.update_job(
        job_id,
        status="processing",
        progress=5,
        stage="Initializing local pipeline & hardware engines...",
        log_line="Initializing pipeline on RTX 4050 / CUDA...",
    )

    try:
        check_cancelled(data_manager, job_id)
        # Load latest settings (picks up any newly saved API keys)
        settings = data_manager.load_settings()

        # Careful captions: an approved review resumes straight to rendering.
        review = caption_review.load(job_id) if review_captions else None
        resumed = bool(review and job.get("captions_approved"))

        # --- STEP 1: Ingestion ---
        last_download_update = 0.0
        def on_download_progress(pct: int, detail: str):
            nonlocal last_download_update
            now = time.monotonic()
            if now - last_download_update < 1.0 and pct < 100:
                return
            last_download_update = now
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
        source_path = download_youtube_local(url, fmt="1080", progress_callback=on_download_progress)
        source_name = os.path.basename(source_path)
        data_manager.update_job(
            job_id,
            progress=20,
            title=f"Shorts: {source_name}",
            log_line=f"Source video ready: {source_name}",
        )

        check_cancelled(data_manager, job_id)
        # --- STEP 2: Transcription (skipped when resuming an approved review) ---
        transcript = None
        if resumed:
            data_manager.update_job(
                job_id,
                progress=55,
                stage="[2/5] Reviewed captions approved - skipping transcription...",
                log_line="Reusing the approved caption review; no transcription needed.",
            )
        else:
            def on_transcribe_progress(current_s: float, total_s: float):
                pct = int((current_s / total_s) * 100) if total_s > 0 else 0
                p = 20 + int(pct * 0.35)
                cur_min = int(current_s // 60)
                tot_min = int(total_s // 60)
                data_manager.update_job(
                    job_id,
                    progress=p,
                    stage=f"[2/5] Transcribing audio: {cur_min}m/{tot_min}m ({pct}%)...",
                )

            data_manager.update_job(
                job_id,
                progress=22,
                stage="[2/5] Loading the configured Whisper model...",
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

        check_cancelled(data_manager, job_id)
        # --- STEP 3: Highlight Scoring (direct clips skip the AI entirely) ---
        provider = settings.get("llm_provider", "deepseek")
        model_name = settings.get(provider + "_model", provider)
        if resumed:
            top = [clip.get("highlight") or {} for clip in review.get("clips", [])]
            data_manager.update_job(
                job_id,
                progress=70,
                stage=f"[3/5] Rendering {len(top)} approved clip(s)...",
                log_line="Using the approved caption script (word timings unchanged).",
            )
        elif direct_clip:
            data_manager.update_job(
                job_id,
                progress=60,
                stage="[3/5] Preparing direct clip - using the whole file as one short...",
                log_line="Direct clip: no AI moment picking and no reframe; captions and audio still apply.",
            )
            # One synthetic highlight spans the entire source. The LLM only writes
            # the hook + posting kit (best effort), never the timing.
            top = [build_direct_highlight(transcript, call_local_llm)]
            data_manager.update_job(
                job_id,
                progress=70,
                log_line=f"Direct clip ready: {top[0].get('end_time', 0):.1f}s, one short, no crop.",
            )
        else:
            data_manager.update_job(
                job_id,
                progress=60,
                stage=f"[3/5] Scoring viral hooks with {provider.upper()} ({model_name})...",
                log_line=f"Analyzing transcript for viral hooks using {provider}...",
            )

            analysis_path, highlights_res = analysis_cache.lookup(
                transcript, num_clips, settings, force=bool(job.get("force_analysis"))
            )
            if highlights_res is not None:
                data_manager.update_job(job_id, log_line="Reusing matching AI picks from cache (no ranking API call).")
            else:
                highlights_res = get_highlights(transcript, num_clips=num_clips, llm_fn=call_local_llm)
            all_highlights: List[Dict] = highlights_res.get("highlights", [])
            if not all_highlights:
                raise RuntimeError("LLM highlight scoring returned 0 candidate clips.")

            top = sorted(all_highlights, key=lambda h: int(h.get("score", 0)), reverse=True)[:num_clips]

            check_cancelled(data_manager, job_id)
            # Best-effort posting kit (title / description / hashtags) for each clip.
            try:
                data_manager.update_job(
                    job_id,
                    stage=f"[3/5] Writing upload titles & hashtags with {provider.upper()}...",
                )
                if not all(h.get("upload_title") for h in top):
                    build_upload_kit(top, call_local_llm)
                else:
                    data_manager.update_job(job_id, log_line="Reusing cached posting kits (no writing API call).")
            except Exception as e:  # noqa: BLE001
                print(f"[pipeline] upload kit failed: {e}", flush=True)

            try:
                analysis_cache.save(analysis_path, all_highlights)
            except OSError as exc:
                data_manager.update_job(job_id, log_line=f"Analysis cache unavailable; continuing render: {exc}")

            data_manager.update_job(
                job_id,
                progress=70,
                log_line=f"Extracted top {len(top)} viral moments (Highest score: {top[0].get('score', 0)}/100).",
            )

        # Careful captions: pause here so the operator can fix names before render.
        if review_captions and not resumed:
            review = caption_review.build_from_transcript(
                job_id, top, transcript or {"segments": [], "duration": 0}, style["max_words"])
            line_count = sum(len(clip.get("lines", [])) for clip in review.get("clips", []))
            data_manager.update_job(
                job_id,
                status="awaiting_review",
                progress=70,
                stage=f"Careful captions: review {line_count} line(s), fix names, then Approve & render",
                log_line="Paused before render. Editing a line keeps its timing; the video is not re-cut.",
            )
            return

        # --- STEP 4 & 5: Framing fit & subtitles ---
        data_manager.update_job(
            job_id,
            progress=75,
            stage=("[4/5] Direct fit (no crop) & kinetic captions..." if direct_clip
                   else "[4/5] MediaPipe BlazeFace tracking & dynamic 9:16 cropping..."),
            log_line=("Starting direct fit and caption rendering (no analysis)..."
                      if direct_clip else "Starting scene-aware framing and caption rendering..."),
        )

        # Process each clip with progress updates
        out_dir = str(OUTPUT_DIR)
        os.makedirs(out_dir, exist_ok=True)
        rendered_shorts = []

        for idx, h in enumerate(top, 1):
            check_cancelled(data_manager, job_id)
            clip_title = h.get("title", f"Short {idx}")
            data_manager.update_job(
                job_id,
                progress=75 + int((idx / len(top)) * 20),
                stage=f"[4/5] Rendering Short {idx}/{len(top)}: '{clip_title}'...",
                log_line=f"{'Fitting' if direct_clip else 'Cropping'} & applying kinetic subtitles for #{idx} ({h.get('start_time'):.1f}s -> {h.get('end_time'):.1f}s)...",
            )
            out_filename = f"{job_id}_short_{idx:02d}.mp4"
            out_path = os.path.join(out_dir, out_filename)

            from .local.clipper import crop_clip_local
            v_hook = manual_hook or h.get("voiceover_hook") or h.get("hook_sentence") or ""
            banner = manual_headline or h.get("headline_banner") or h.get("title") or ""

            caption_lines = None
            if resumed:
                approved = (review.get("clips") or [])[idx - 1] if idx - 1 < len(review.get("clips") or []) else {}
                caption_lines = [
                    {"start": line["start"], "end": line["end"],
                     "text": " ".join(w["word"] for w in line.get("words", [])),
                     "words": line.get("words", [])}
                    for line in approved.get("lines", [])
                ]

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
                layout_mode=layout_mode,
                caption_size=style["font_size"],
                caption_color=style["caption_color"],
                highlight_color=style["highlight_color"],
                caption_max_words=style["max_words"],
                caption_margin_v=style["margin_v"],
                caption_banner_size=style["banner_size"],
                bgm_volume=bgm_volume,
                bgm_start=bgm_start,
                bgm_fade=bgm_fade,
                punch_in=job.get("punch_in", True),
                smoothing_factor=job.get("smoothing_factor"),
                direct=direct_clip,
                caption_pos=caption_pos,
                caption_lines=caption_lines,
            )

            # Fixed screen overlay(s) - composited last so they stay on the glass.
            try:
                from .overlay import apply_overlay_in_place, specs_from_settings
                overlay_specs = specs_from_settings(settings)
                if any(s.get("enabled") and s.get("image") for s in overlay_specs):
                    apply_overlay_in_place(out_path, overlay_specs)
                    n = sum(1 for s in overlay_specs if s.get("enabled") and s.get("image"))
                    data_manager.update_job(job_id, log_line=f"Applied {n} fixed screen overlay(s).")
            except Exception as e:  # noqa: BLE001
                print(f"[pipeline] overlay failed: {e}", flush=True)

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
                "upload_title": h.get("upload_title", ""),
                "upload_description": h.get("upload_description", ""),
                "hashtags": h.get("hashtags", []),
                "hashtags_text": h.get("hashtags_text", ""),
                "filename": out_filename,
                "file_path": out_path,
                "file_size": os.path.getsize(out_path) if os.path.exists(out_path) else 0,
            })

            sidecars = _write_upload_sidecars(out_path, rendered_shorts[-1])
            rendered_shorts[-1].update(sidecars)

            data_manager.update_job(
                job_id,
                shorts=rendered_shorts,
                log_line=f"Short #{idx} rendered successfully ({os.path.getsize(out_path):,} bytes).",
            )

        check_cancelled(data_manager, job_id)
        # --- COMPLETE ---
        data_manager.update_job(
            job_id,
            status="completed",
            progress=100,
            stage="All Shorts Successfully Generated!",
            shorts=rendered_shorts,
            log_line=f"Pipeline complete! {len(rendered_shorts)} finalized Shorts ready in output directory.",
        )

    except JobCancelled:
        data_manager.update_job(job_id, status="cancelled", stage="Cancelled. Finished clips were kept.",
                                log_line="Stopped at a safe boundary; finished files preserved.")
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
    """Submit to the shared FIFO media queue."""
    MEDIA_QUEUE.submit(data_manager, job_id, _execute_pipeline_job)
