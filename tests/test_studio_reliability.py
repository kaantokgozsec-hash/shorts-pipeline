"""Offline regression tests; all writes and fake media live in temporary folders."""
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient
from PIL import Image
import server
import run_dashboard
from shorts_generator import analysis_cache, bgm_manager, caption_review, collage_jobs, data_manager, meme_downloader, overlay, overlay_video, pipeline_runner, presets
from shorts_generator.concurrency import MediaQueue
from shorts_generator.local import transcriber, clipper, reframe
from shorts_generator.storage import atomic_write_text, read_json, write_json


class StudioTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="studio-regression-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.stack = []
        self.replace(data_manager, DATA_DIR=self.root, SETTINGS_FILE=self.root / "settings.json",
                     JOBS_FILE=self.root / "jobs.json", ENV_FILE=self.root / ".env")
        self.replace(collage_jobs, DATA_DIR=self.root, JOBS_FILE=self.root / "collage_jobs.json",
                     OUTPUT_DIR=self.root / "collage")
        self.replace(meme_downloader, DATA_DIR=self.root, JOBS_FILE=self.root / "downloads.json")
        self.replace(transcriber, LOCAL_OUTPUT_DIR=str(self.root / "cache"), _MODEL=None, _MODEL_KEY=None)
        self.replace(server, OUTPUT_DIR=self.root)
        self.replace(pipeline_runner, OUTPUT_DIR=self.root)
        self.replace(analysis_cache, CACHE_DIR=self.root / "analysis_cache")
        self.replace(caption_review, REVIEW_DIR=self.root / "caption_reviews")
        self.replace(overlay_video, DATA_DIR=self.root / "overlay_video",
                     UPLOAD_DIR=self.root / "overlay_video/uploads",
                     OUTPUT_DIR=self.root / "overlay_out",
                     JOBS_FILE=self.root / "overlay_video/jobs.json")
        env = patch.dict(os.environ, {"LOCAL_WHISPER_MODEL":"base", "LOCAL_WHISPER_DEVICE":"cpu"})
        env.start()
        self.addCleanup(env.stop)
        for store in (data_manager, collage_jobs, meme_downloader):
            store.init_storage()
        # No lifespan context: do not invoke startup recovery against the real app.
        self.client = TestClient(server.app)
        self.addCleanup(self.client.close)

    def replace(self, module, **values):
        for key, value in values.items():
            handle = patch.object(module, key, value)
            handle.start()
            self.addCleanup(handle.stop)

    def test_atomic_failure_preserves_previous_file(self):
        path = self.root / "state.json"
        write_json(path, {"saved": True})
        before = path.read_bytes()
        with patch("shorts_generator.storage.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                write_json(path, {"saved": False})
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse(list(self.root.glob(".state.json.*.tmp")))

    def test_corrupt_history_never_becomes_empty_history(self):
        atomic_write_text(data_manager.JOBS_FILE, "[broken")
        with self.assertRaises(RuntimeError):
            data_manager.create_job("video.mp4", 3, "9:16")
        self.assertEqual(data_manager.JOBS_FILE.read_text(), "[broken")

    def test_cache_is_isolated_and_notices_external_edits(self):
        path = self.root / "cache.json"
        write_json(path, [{"value": 1}])
        first = read_json(path, list)
        first[0]["value"] = 99
        self.assertEqual(read_json(path, list)[0]["value"], 1)
        atomic_write_text(path, '[{"value": 123}]')
        self.assertEqual(read_json(path, list)[0]["value"], 123)

    def test_settings_keep_unknown_env_values_and_clear_saved_key(self):
        atomic_write_text(data_manager.ENV_FILE, '# creator settings\nMUAPI_API_KEY=keep-me\nCOLLAGE_ROOT="custom"\nLOCAL_OUTPUT_DIR="my-clips"\n')
        with patch.dict(os.environ, {"OPENAI_API_KEY": "old"}):
            data_manager.save_settings({"openai_api_key":"", "openai_model":"custom-model", "whisper_model":"small"})
            text = data_manager.ENV_FILE.read_text()
            self.assertIn("MUAPI_API_KEY=keep-me", text)
            self.assertIn('LOCAL_OUTPUT_DIR="my-clips"', text)
            self.assertIn('# creator settings', text)
            self.assertEqual(os.environ["OPENAI_API_KEY"], "")
            self.assertEqual(os.environ["OPENAI_MODEL"], "custom-model")
            self.assertEqual(os.environ["LOCAL_WHISPER_MODEL"], "small")

    def test_concurrent_job_writes_do_not_lose_updates(self):
        job = data_manager.create_job("video.mp4", 3, "9:16")
        threads = [threading.Thread(target=data_manager.update_job, args=(job["id"],),
                                    kwargs={"log_line":f"event {i}"}) for i in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(data_manager.get_job(job["id"])["logs"]), 21)

    def test_legacy_settings_keep_models_inherited_from_env(self):
        write_json(data_manager.SETTINGS_FILE, {"llm_provider":"openai"})
        with patch.dict(os.environ, {"OPENAI_MODEL":"model-from-env"}):
            settings = data_manager.load_settings()
            self.assertEqual(settings["openai_model"], "model-from-env")
            self.assertEqual(os.environ["OPENAI_MODEL"], "model-from-env")

    def test_retry_copies_options_and_keeps_old_output(self):
        path = self.root / "original.mp4"
        path.write_bytes(b"original video")
        job = data_manager.create_job("video.mp4", 4, "9:16", bgm_volume=0, bgm_fade=0,
                                      punch_in=False, smoothing_factor=0.2, direct_clip=True)
        data_manager.update_job(job["id"], status="failed", shorts=[{"filename":path.name}])
        with patch.object(pipeline_runner, "launch_job_in_background"):
            response = self.client.post(f'/api/jobs/{job["id"]}/retry')
        self.assertEqual(response.status_code, 200)
        new = response.json()
        self.assertNotEqual(new["id"], job["id"])
        self.assertEqual(new["bgm_volume"], 0)
        self.assertEqual(new["bgm_fade"], 0)
        self.assertFalse(new["punch_in"])
        self.assertEqual(new["smoothing_factor"], 0.2)
        self.assertTrue(new["direct_clip"])
        self.assertEqual(path.read_bytes(), b"original video")
        self.assertEqual(data_manager.get_job(job["id"])["status"], "failed")

    def test_active_job_cannot_be_removed_or_retried(self):
        job = data_manager.create_job("video.mp4", 3, "9:16")
        url = f'/api/jobs/{job["id"]}'
        self.assertEqual(self.client.delete(url).status_code, 409)
        self.assertEqual(self.client.post(url + '/retry').status_code, 409)
        self.assertEqual(self.client.post(url + '/cancel').json()["status"], "cancelled")
        self.assertEqual(self.client.post(url + '/cancel').json()["status"], "cancelled")
        data_manager.update_job(job["id"], status="processing")
        self.assertEqual(data_manager.get_job(job["id"])["status"], "cancelled")

    def test_running_cancellation_keeps_partial_results(self):
        job = collage_jobs.create_job({"count": 2})
        collage_jobs.update_job(job["id"], status="processing")
        url = f'/api/collage/jobs/{job["id"]}/cancel'
        self.assertEqual(self.client.post(url).json()["status"], "cancelling")
        collage_jobs.update_job(job["id"], status="completed", results=[{"filename":"done.mp4"}])
        final = collage_jobs.get_job(job["id"])
        self.assertEqual(final["status"], "cancelled")
        self.assertEqual(final["results"][0]["filename"], "done.mp4")

    def test_fifo_queue_skips_cancelled_jobs_and_duplicate_launches(self):
        queue = MediaQueue(heavy=False)
        started, release = threading.Event(), threading.Event()
        seen = []
        jobs = {str(i): {"status":"queued"} for i in range(3)}
        store = SimpleNamespace(get_job=lambda job_id: jobs[job_id],
                                update_job=lambda job_id, **fields: jobs[job_id].update(fields))
        def run(job_id):
            if job_id == "0":
                started.set()
                release.wait(3)
            seen.append(job_id)
        queue.submit(store, "0", run)
        self.assertTrue(started.wait(3))
        queue.submit(store, "0", run)
        queue.submit(store, "1", run)
        queue.submit(store, "2", run)
        jobs["1"]["status"] = "cancelled"
        release.set()
        queue._queue.join()
        self.assertEqual(seen, ["0", "2"])

    def test_transcript_identity_and_model_reuse(self):
        first, second = self.root / "one" / "video.mp4", self.root / "two" / "video.mp4"
        for path in (first, second):
            path.parent.mkdir()
            path.write_bytes(b"fake source")
        self.assertNotEqual(transcriber._transcript_cache_path(str(first)), transcriber._transcript_cache_path(str(second)))
        calls = []
        class FakeModel:
            def transcribe(self, **options):
                calls.append(options["language"])
                word = SimpleNamespace(start=0., end=1., word="hello")
                return iter([SimpleNamespace(start=0., end=1., text="hello", words=[word])]), SimpleNamespace(duration=1.)
        with patch.object(transcriber, "_get_model", return_value=FakeModel()):
            a = transcriber.transcribe_local(str(first), "en")
            b = transcriber.transcribe_local(str(first), "en")
            transcriber.transcribe_local(str(first), "fr")
            first.write_bytes(b"changed source")
            transcriber.transcribe_local(str(first), "fr")
        self.assertEqual(a["segments"], b["segments"])
        self.assertEqual(calls, ["en", "fr", "fr"])
        with patch("faster_whisper.WhisperModel", return_value=FakeModel()) as constructor:
            self.assertIs(transcriber._get_model("base", "cpu", "int8"), transcriber._get_model("base", "cpu", "int8"))
            self.assertEqual(constructor.call_count, 1)

    def test_outputs_and_duplicate_png_uploads_are_preserved(self):
        out = self.root / "keep.mp4"
        out.write_bytes(b"keep video")
        with self.assertRaises(FileExistsError):
            clipper.crop_clip_local("source.mp4", 0, 1, "9:16", str(out))
        self.assertEqual(out.read_bytes(), b"keep video")
        self.replace(overlay, UPLOAD_DIR=self.root / "overlays")
        with patch.object(overlay, "_overlay_dirs", return_value=[overlay.UPLOAD_DIR]):
            data = io.BytesIO()
            Image.new("RGBA", (8,8), "red").save(data, format="PNG")
            first = overlay.save_overlay("brand.png", data.getvalue())
            second = overlay.save_overlay("brand.png", data.getvalue())
        self.assertNotEqual(first["name"], second["name"])
        self.assertEqual(Path(first["path"]).read_bytes(), data.getvalue())

    def test_final_publication_refuses_a_concurrent_overwrite(self):
        source, destination = self.root / "new.mp4", self.root / "existing.mp4"
        source.write_bytes(b"new video")
        destination.write_bytes(b"existing video")
        with self.assertRaises(FileExistsError):
            clipper._publish_output(str(source), str(destination))
        self.assertEqual(destination.read_bytes(), b"existing video")

    def test_disabled_punch_in_skips_audio_analysis(self):
        analysis = SimpleNamespace(orig_w=1280, orig_h=720)
        with patch.object(reframe, "analyze", return_value=analysis), \
             patch.object(reframe, "build_trajectory", return_value=([], None)), \
             patch.object(reframe, "render_reframe", return_value="done.mp4") as render, \
             patch.object(reframe, "emphasis_times") as beats:
            reframe.reframe_vertical("source.mp4", "done.mp4", verbose=False, punch_in=False)
        beats.assert_not_called()
        self.assertEqual(render.call_args.kwargs["punch_beats"], [])

    def test_invalid_requests_and_compact_logs(self):
        for options in ({"num_clips":0}, {"aspect_ratio":"0:16"}, {"bgm_volume":2}, {"caption_color":"bad"}):
            self.assertEqual(self.client.post('/api/jobs', json={"url":"video.mp4", **options}).status_code, 422)
        self.assertEqual(self.client.post('/api/collage/jobs', json={"fps":1000}).status_code, 422)
        job = data_manager.create_job("video.mp4", 3, "9:16")
        for i in range(5):
            data_manager.update_job(job["id"], log_line=f"event {i}")
        summary = self.client.get('/api/jobs?log_limit=2').json()[0]
        self.assertEqual(len(summary["logs"]), 2)
        self.assertEqual(summary["log_count"], 6)
        self.assertEqual(len(data_manager.get_job(job["id"])["logs"]), 6)

    def test_pipeline_throttles_progress_and_honours_zero_music(self):
        job = data_manager.create_job("demo.mp4", 1, "9:16", bgm_volume=0, bgm_fade=0,
                                      punch_in=False, smoothing_factor=0.2, voice_name="none")
        def download(url, **options):
            for _ in range(500):
                options["progress_callback"](30, "30%")
            options["progress_callback"](100, "100%")
            return str(self.root / "source.mp4")
        def render(**options):
            Path(options["out_path"]).write_bytes(b"rendered")
        highlight = {"start_time":0., "end_time":3., "title":"demo", "score":90}
        with patch.object(pipeline_runner, "download_youtube_local", side_effect=download), \
             patch.object(pipeline_runner, "transcribe_local", return_value={"segments":[], "duration":3}), \
             patch.object(pipeline_runner, "get_highlights", return_value={"highlights":[highlight]}), \
             patch.object(pipeline_runner, "build_upload_kit"), \
             patch.object(clipper, "crop_clip_local", side_effect=render) as crop, \
             patch.object(data_manager, "update_job", wraps=data_manager.update_job) as updates:
            pipeline_runner._execute_pipeline_job(job["id"])
        progress = [c for c in updates.call_args_list if c.kwargs.get("stage", "").startswith("[1/5] Ingesting")]
        self.assertEqual(len(progress), 2)
        self.assertEqual(crop.call_args.kwargs["bgm_volume"], 0)
        self.assertEqual(crop.call_args.kwargs["bgm_fade"], 0)
        self.assertFalse(crop.call_args.kwargs["punch_in"])
        self.assertEqual(data_manager.get_job(job["id"])["status"], "completed")

    def test_direct_highlight_covers_the_whole_transcript(self):
        from shorts_generator import highlights as hl
        transcript = {"duration": 12.5,
                      "segments": [{"start": 0, "end": 12.5, "text": "Stop doing this one thing."}]}

        def fake_llm(prompt):
            self.assertIn("ALREADY cut", prompt)
            return json.dumps({"hook_sentence": "Stop doing this one thing.",
                               "voiceover_hook": "Stop doing this now",
                               "headline_banner": "STOP THIS",
                               "title": "The one thing to stop",
                               "description": "Why it matters.",
                               "hashtags": ["habits", "#Focus"]})

        highlight = hl.build_direct_highlight(transcript, fake_llm)
        self.assertEqual((highlight["start_time"], highlight["end_time"]), (0.0, 12.5))
        self.assertEqual(highlight["score"], 100)
        self.assertEqual(highlight["headline_banner"], "STOP THIS")
        self.assertEqual(highlight["upload_title"], "The one thing to stop")
        self.assertEqual(highlight["hashtags"], ["habits", "Focus"])
        # A broken model must never break the render.
        fallback = hl.build_direct_highlight(transcript, lambda prompt: "not json")
        self.assertEqual(fallback["title"], "Stop doing this one thing.")
        self.assertEqual(fallback["upload_title"], "Stop doing this one thing.")
        self.assertEqual(fallback["end_time"], 12.5)

    def test_direct_job_skips_ai_picks_and_reframe(self):
        job = data_manager.create_job("clip.mp4", 3, "9:16", direct_clip=True, voice_name="none")

        def render(**options):
            Path(options["out_path"]).write_bytes(b"rendered")

        transcript = {"duration": 10, "segments": [{"start": 0, "end": 10, "text": "hello"}]}
        with patch.object(pipeline_runner, "download_youtube_local", return_value="source.mp4"), \
             patch.object(pipeline_runner, "transcribe_local", return_value=transcript), \
             patch.object(pipeline_runner, "get_highlights") as ranking, \
             patch.object(pipeline_runner, "build_upload_kit") as kit, \
             patch.object(pipeline_runner, "build_direct_highlight",
                          return_value={"start_time": 0., "end_time": 10., "title": "clip", "score": 100}) as direct_build, \
             patch.object(clipper, "crop_clip_local", side_effect=render) as crop:
            pipeline_runner._execute_pipeline_job(job["id"])
        ranking.assert_not_called()
        kit.assert_not_called()
        direct_build.assert_called_once()
        self.assertTrue(crop.call_args.kwargs["direct"])
        self.assertEqual(crop.call_args.kwargs["start_time"], 0.0)
        self.assertEqual(crop.call_args.kwargs["end_time"], 10.0)
        self.assertEqual(data_manager.get_job(job["id"])["status"], "completed")

    def test_manual_text_and_caption_position_reach_the_render(self):
        job = data_manager.create_job("demo.mp4", 1, "9:16", direct_clip=True, voice_name="none",
                                      caption_pos=0.5, headline_text="MY BANNER", hook_text="MY HOOK")

        def render(**options):
            Path(options["out_path"]).write_bytes(b"rendered")

        transcript = {"duration": 5, "segments": [{"start": 0, "end": 5, "text": "hello"}]}
        ai = {"start_time": 0., "end_time": 5., "title": "clip", "score": 100,
              "voiceover_hook": "AI HOOK", "headline_banner": "AI BANNER"}
        with patch.object(pipeline_runner, "download_youtube_local", return_value="source.mp4"), \
             patch.object(pipeline_runner, "transcribe_local", return_value=transcript), \
             patch.object(pipeline_runner, "build_direct_highlight", return_value=ai), \
             patch.object(clipper, "crop_clip_local", side_effect=render) as crop:
            pipeline_runner._execute_pipeline_job(job["id"])
        self.assertEqual(crop.call_args.kwargs["headline_banner"], "MY BANNER")
        self.assertEqual(crop.call_args.kwargs["voiceover_hook"], "MY HOOK")
        self.assertEqual(crop.call_args.kwargs["caption_pos"], 0.5)
        short = data_manager.get_job(job["id"])["shorts"][0]
        self.assertEqual(short["headline_banner"], "MY BANNER")
        self.assertEqual(short["voiceover_hook"], "MY HOOK")

    def test_caption_review_retimes_only_changed_words(self):
        words = [{"word": "hello", "start": 0.0, "end": 0.5},
                 {"word": "jupitah", "start": 0.5, "end": 1.0}]
        renamed = caption_review._retime(words, ["Hello", "Jupiter"])
        self.assertEqual(renamed[0], {"word": "Hello", "start": 0.0, "end": 0.5})
        self.assertEqual(renamed[1], {"word": "Jupiter", "start": 0.5, "end": 1.0})
        added = caption_review._retime(words, ["Hello", "Jupiter", "now"])
        self.assertEqual((added[1]["start"], added[1]["end"]), (0.5, 0.75))
        self.assertEqual((added[2]["start"], added[2]["end"]), (0.75, 1.0))

    def test_careful_captions_pauses_then_renders_approved_text(self):
        job = data_manager.create_job("demo.mp4", 1, "9:16", direct_clip=True,
                                      voice_name="none", review_captions=True)
        transcript = {"duration": 4, "segments": [{
            "start": 0.0, "end": 2.0, "text": "jupitah is great",
            "words": [{"word": "jupitah", "start": 0.0, "end": 1.0},
                      {"word": "is", "start": 1.0, "end": 1.5},
                      {"word": "great", "start": 1.5, "end": 2.0}]}]}
        ai = {"start_time": 0., "end_time": 4., "title": "demo", "score": 100}

        def render(**options):
            Path(options["out_path"]).write_bytes(b"rendered")

        with patch.object(pipeline_runner, "download_youtube_local", return_value="source.mp4"), \
             patch.object(pipeline_runner, "transcribe_local", return_value=transcript), \
             patch.object(pipeline_runner, "build_direct_highlight", return_value=ai), \
             patch.object(clipper, "crop_clip_local", side_effect=render) as crop:
            pipeline_runner._execute_pipeline_job(job["id"])
            self.assertEqual(data_manager.get_job(job["id"])["status"], "awaiting_review")
            crop.assert_not_called()
            review = self.client.get(f'/api/jobs/{job["id"]}/captions').json()
            lines = review["clips"][0]["lines"]
            self.assertEqual([line["text"] for line in lines], ["jupitah is", "great"])
            payload = {"revision": review["revision"],
                       "clips": [{"index": 1, "lines": [{"text": "Jupiter is"}, {"text": "great"}]}]}
            self.assertEqual(self.client.put(f'/api/jobs/{job["id"]}/captions', json=payload).status_code, 200)
            self.assertEqual(self.client.put(f'/api/jobs/{job["id"]}/captions', json=payload).status_code, 409)
            with patch.object(pipeline_runner, "launch_job_in_background") as launch:
                approved = self.client.post(f'/api/jobs/{job["id"]}/approve')
            self.assertEqual(approved.status_code, 200)
            self.assertEqual(approved.json()["status"], "queued")
            launch.assert_called_once()
            # Resume renders the approved wording; the name fix keeps the original timing.
            with patch.object(pipeline_runner, "transcribe_local") as transcribe:
                pipeline_runner._execute_pipeline_job(job["id"])
                transcribe.assert_not_called()
            approved_lines = crop.call_args.kwargs["caption_lines"]
            self.assertEqual(" ".join(w["word"] for w in approved_lines[0]["words"]), "Jupiter is")
            self.assertEqual((approved_lines[0]["words"][0]["start"], approved_lines[0]["words"][0]["end"]), (0.0, 1.0))
            self.assertEqual(approved_lines[0]["words"][1]["start"], 1.0)
        self.assertEqual(data_manager.get_job(job["id"])["status"], "completed")

    def test_overlay_video_returns_exact_copy_without_overlays(self):
        source = self.root / "input.mp4"
        source.write_bytes(b"\x00\x01fake-video-bytes")
        meta = {"duration": 1.0, "has_audio": True, "width": 2, "height": 2, "video_codec": "h264"}
        job = overlay_video.create_job(str(source), "input.mp4", [], meta)
        overlay_video._execute(job["id"])
        final = overlay_video.get_job(job["id"])
        self.assertEqual(final["status"], "completed")
        self.assertEqual(final["result"], "copy")
        self.assertEqual((overlay_video.OUTPUT_DIR / final["filename"]).read_bytes(), source.read_bytes())

    def test_overlay_video_applies_only_enabled_specs(self):
        source = self.root / "input.mp4"
        source.write_bytes(b"bytes")
        meta = {"duration": 1.0, "has_audio": True, "width": 2, "height": 2, "video_codec": "h264"}
        disabled = overlay_video.create_job(str(source), "input.mp4", [{"image": "x.png", "enabled": False}], meta)
        with patch.object(overlay, "apply_overlay") as apply:
            overlay_video._execute(disabled["id"])
        apply.assert_not_called()
        self.assertEqual(overlay_video.get_job(disabled["id"])["result"], "copy")

        active = overlay_video.create_job(str(source), "input.mp4", [{"image": "x.png"}], meta)
        def fake(src, out, specs, verbose=False):
            Path(out).write_bytes(b"overlaid")
        with patch.object(overlay, "apply_overlay", side_effect=fake) as apply_active:
            overlay_video._execute(active["id"])
        apply_active.assert_called_once()
        self.assertEqual((overlay_video.OUTPUT_DIR / active["filename"]).read_bytes(), b"overlaid")

    def test_overlay_video_api_validates_paths(self):
        response = self.client.post("/api/overlay-video", json={"path": str(self.root / "missing.mp4")})
        self.assertEqual(response.status_code, 404)

    def test_launcher_reuses_studio_and_protects_active_jobs(self):
        expected = str(Path(run_dashboard.__file__).resolve().parent / "output")
        for restart in (False, True):
            with self.subTest(restart=restart), \
                 patch.object(run_dashboard, "_setup_logging"), \
                 patch.object(run_dashboard, "_quiet_asyncio"), \
                 patch.object(run_dashboard, "_port_in_use", return_value=True), \
                 patch.object(run_dashboard, "urlopen"), \
                 patch.object(run_dashboard.json, "load", side_effect=[{"output_directory":expected}, [{"status":"processing"}]]), \
                 patch.object(run_dashboard, "free_port") as kill, \
                 patch.object(run_dashboard.webbrowser, "open") as browser, \
                 patch.object(run_dashboard.uvicorn, "run") as launch, \
                 patch.object(sys, "argv", ["run_dashboard.py"] + (["--restart"] if restart else [])):
                run_dashboard.main()
                kill.assert_not_called()
                launch.assert_not_called()
                browser.assert_called_once()

    def test_launcher_does_not_kill_unrelated_port_owner(self):
        with patch.object(run_dashboard, "_setup_logging"), \
             patch.object(run_dashboard, "_quiet_asyncio"), \
             patch.object(run_dashboard, "_port_in_use", return_value=True), \
             patch.object(run_dashboard, "urlopen"), \
             patch.object(run_dashboard.json, "load", return_value={"output_directory":"some-other-app"}), \
             patch.object(run_dashboard, "free_port") as kill, \
             patch.object(sys, "argv", ["run_dashboard.py", "--restart"]):
            with self.assertRaises(SystemExit):
                run_dashboard.main()
            kill.assert_not_called()

    def test_collage_and_download_retry_keep_configuration(self):
        for store, endpoint, config in ((collage_jobs, "/api/collage/jobs", {"count":2, "seed":42, "top_muted":True}),
                                        (meme_downloader, "/api/downloader/jobs", {"urls":["https://example.com/demo"], "force":False})):
            with self.subTest(endpoint=endpoint):
                old = store.create_job(config)
                store.update_job(old["id"], status="failed")
                with patch.object(store, "launch"):
                    new = self.client.post(f'{endpoint}/{old["id"]}/retry').json()
                self.assertNotEqual(old["id"], new["id"])
                for key, value in config.items():
                    self.assertEqual(new["config"][key], value)
                cancelled = self.client.post(f'{endpoint}/{new["id"]}/cancel')
                self.assertEqual(cancelled.json()["status"], "cancelled")

    def test_ai_analysis_cache_tracks_inputs_and_supports_fresh_picks(self):
        transcript = {"duration":3, "segments":[{"start":0, "end":3, "text":"hello"}]}
        settings = {"llm_provider":"deepseek", "deepseek_model":"demo", "deepseek_base_url":"https://example.com"}
        path, cached = analysis_cache.lookup(transcript, 3, settings)
        self.assertIsNone(cached)
        analysis_cache.save(path, [{"start_time":0, "end_time":3, "upload_title":"hello"}])
        same_path, cached = analysis_cache.lookup(transcript, 3, settings)
        self.assertEqual(path, same_path)
        self.assertEqual(cached["highlights"][0]["upload_title"], "hello")
        self.assertIsNone(analysis_cache.lookup(transcript, 3, settings, force=True)[1])
        self.assertIsNone(analysis_cache.lookup(transcript, 4, settings)[1])
        self.assertIsNone(analysis_cache.lookup(transcript, 3, {**settings,"deepseek_model":"new-model"})[1])
        self.assertIsNone(analysis_cache.lookup({**transcript,"duration":4}, 3, settings)[1])
        atomic_write_text(path, "broken cache")
        self.assertIsNone(analysis_cache.lookup(transcript, 3, settings)[1])

    def test_cached_pipeline_does_not_call_ai_again(self):
        transcript = {"duration":3, "segments":[]}
        settings = data_manager.load_settings()
        path, _ = analysis_cache.lookup(transcript, 1, settings)
        analysis_cache.save(path, [{"start_time":0., "end_time":3., "title":"demo", "score":90,
                                    "upload_title":"cached title"}])
        job = data_manager.create_job("demo.mp4", 1, "9:16")
        def render(**options):
            Path(options["out_path"]).write_bytes(b"rendered")
        with patch.object(pipeline_runner, "download_youtube_local", return_value="source.mp4"), \
             patch.object(pipeline_runner, "transcribe_local", return_value=transcript), \
             patch.object(pipeline_runner, "get_highlights") as ranking, \
             patch.object(pipeline_runner, "build_upload_kit") as kit, \
             patch.object(clipper, "crop_clip_local", side_effect=render):
            pipeline_runner._execute_pipeline_job(job["id"])
        ranking.assert_not_called()
        kit.assert_not_called()
        self.assertEqual(data_manager.get_job(job["id"])["status"], "completed")

    def test_caption_presets_apply_to_api_jobs_and_allow_overrides(self):
        with patch.object(pipeline_runner, "launch_job_in_background"):
            for style in presets.list_presets():
                response = self.client.post('/api/jobs', json={"url":"demo.mp4","caption_preset":style["key"]})
                self.assertEqual(response.status_code,200)
                job = response.json()
                self.assertEqual(job["caption_size"],style["font_size"])
                self.assertEqual(job["font_name"],style["font_name"])
                self.assertEqual(presets.resolve_style(job)["max_words"],style["max_words"])
            job = self.client.post('/api/jobs',json={"url":"demo.mp4","caption_preset":"hormozi","caption_size":80,"highlight_color":"#FF0000"}).json()
            self.assertEqual(job["caption_size"],80)
            self.assertEqual(job["highlight_color"],"#FF0000")

    def test_preview_supports_each_output_shape_and_style(self):
        for ratio, dimensions in (("9:16",(1080,1920)),("4:5",(1080,1350)),("1:1",(1080,1080))):
            response=self.client.post('/api/preview-caption',json={"aspect_ratio":ratio,"caption_preset":"minimal","font_size":50})
            self.assertEqual(response.status_code,200)
            with Image.open(io.BytesIO(response.content)) as image:
                self.assertEqual(image.size,dimensions)
        self.assertEqual(self.client.post('/api/preview-caption',json={"aspect_ratio":"invalid"}).status_code,422)

    def test_duplicate_audio_upload_keeps_existing_track(self):
        self.replace(bgm_manager,BGM_DIR=self.root/'bgm')
        bgm_manager.BGM_DIR.mkdir()
        original=bgm_manager.BGM_DIR/'my-track.wav'; original.write_bytes(b'original')
        response=self.client.post('/api/upload-bgm',files={"file":('my-track.wav',b'new audio','audio/wav')})
        self.assertEqual(response.status_code,200)
        self.assertNotEqual(response.json()["track"]["filename"],original.name)
        self.assertEqual(original.read_bytes(),b'original')
        self.assertEqual(self.client.post('/api/upload-bgm',files={"file":('empty.wav',b'','audio/wav')}).status_code,400)

    def test_invalid_overlay_upload_does_not_create_file(self):
        self.replace(overlay,UPLOAD_DIR=self.root/'overlays')
        response=self.client.post('/api/upload-overlay',files={"file":('bad.png',b'not an image','image/png')})
        self.assertEqual(response.status_code,400)
        self.assertFalse(overlay.UPLOAD_DIR.exists())

    def test_removing_last_overlay_clears_legacy_image(self):
        data_manager.save_settings({"overlay":{"enabled":True,"image":"legacy.png"}})
        response=self.client.post('/api/settings',json={"overlays":[],"overlay":{"enabled":False,"image":""}})
        self.assertEqual(response.status_code,200)
        self.assertFalse(any(item.get("enabled") and item.get("image") for item in overlay.specs_from_settings(data_manager.load_settings())))


if __name__ == "__main__":
    unittest.main(verbosity=2)
