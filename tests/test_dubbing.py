"""Dubbing regressions: actual media assembly, isolated stores, no paid APIs."""
import hashlib
import json
import math
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient
import server
from shorts_generator import dubbing, voice_studio
from shorts_generator.concurrency import JobCancelled
from shorts_generator.local.subtitles import generate_kinetic_ass_subtitles


def write_audio(path, duration=1.5):
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        audio.writeframes(b"\x00\x08" * round(duration * 24000))


class DubbingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="studio-dubbing-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for field, value in {"DATA_DIR": self.root / "data", "OUTPUT_DIR": self.root / "out",
            "VOICES_FILE": self.root / "data/voices.json", "JOBS_FILE": self.root / "data/jobs.json"}.items():
            handle = patch.object(dubbing, field, value)
            handle.start()
            self.addCleanup(handle.stop)
        dubbing.init_storage()
        self.client = TestClient(server.app)
        self.addCleanup(self.client.close)
        self.reference = self.root / "reference.wav"
        write_audio(self.reference, 4)
        self.voice = dubbing.save_voice(self.reference, "Test narrator", "en", "A clean reference.", length=4)

    def make_job(self):
        source = self.root / "source.mp4"
        if not source.exists():
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=320x180:r=24:d=8",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=8", "-c:v", "libx264", "-c:a", "aac",
                "-shortest", str(source)], check=True, capture_output=True)
        job = dubbing.create_job({"source_path": str(source), "voice_id": self.voice["id"],
            "target_language": "en", "source_language": "en", "translate": False,
            "captions": False, "keep_background": False, "engine": "omnivoice-subprocess", "caption_preset": "classic"})
        segments = [{"id": 1, "start": 1., "end": 3., "text_original": "Hello there.", "text": "Hello there."},
                    {"id": 2, "start": 5., "end": 7., "text_original": "Welcome back.", "text": "Welcome back."}]
        dubbing.write_script(job["id"], segments)
        dubbing.update_job(job["id"], status="ready", phase="render")
        return dubbing.get_job(job["id"])

    def test_multiple_voices_rename_delete_and_original_preserved(self):
        second = dubbing.save_voice(self.reference, "Test narrator", "en", "Other voice.", length=4)
        self.assertNotEqual(second["id"], self.voice["id"])
        response = self.client.put("/api/dubbing/voices/" + self.voice["id"],
            json={"name": "Renamed person", "language": "en", "ref_text": "A clean reference."})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["name"], "Renamed person")
        original = self.reference.read_bytes()
        self.assertEqual(self.client.delete("/api/dubbing/voices/" + second["id"]).status_code, 200)
        self.assertEqual(self.reference.read_bytes(), original)
        self.assertTrue(Path(self.voice["path"]).is_file())
        self.assertNotIn("path", self.client.get("/api/dubbing/voices").json()[0])

    def test_active_voice_cannot_be_deleted_or_changed(self):
        job = self.make_job()
        dubbing.update_job(job["id"], status="processing")
        url = "/api/dubbing/voices/" + self.voice["id"]
        self.assertEqual(self.client.delete(url).status_code, 409)
        self.assertEqual(self.client.put(url, json={"name": "New", "language": "en"}).status_code, 409)

    def test_script_edits_validate_timings_and_revision(self):
        job = self.make_job()
        url = "/api/dubbing/jobs/" + job["id"] + "/script"
        script = self.client.get(url).json()
        script["segments"][1]["start"] = 2
        self.assertEqual(self.client.put(url, json=script).status_code, 400)
        script["segments"][1]["start"] = 5
        script["segments"][0]["text"] = "Updated speech."
        self.assertEqual(self.client.put(url, json=script).status_code, 200)
        self.assertEqual(self.client.put(url, json=script).status_code, 409)
        self.assertEqual(self.client.get(url).json()["segments"][0]["text"], "Updated speech.")

    def test_timing_keeps_long_video_gaps_without_accumulated_drift(self):
        chunk = self.root / "one.wav"
        write_audio(chunk, .5)
        destination = self.root / "assembled.wav"
        dubbing._assemble([(0., chunk), (119.75, chunk)], 180.123, destination)
        with wave.open(str(destination), "rb") as audio:
            self.assertEqual(audio.getnframes(), round(180.123 * 24000))
            audio.setpos(round(119.75 * 24000))
            self.assertEqual(audio.readframes(1), b"\x00\x08")

    def test_rotated_video_uses_its_display_dimensions(self):
        job = self.make_job()
        rotated = self.root / "rotated.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-display_rotation", "90", "-i", job["config"]["source_path"],
            "-c", "copy", str(rotated)], check=True, capture_output=True)
        self.assertEqual((dubbing.probe_media(rotated)["width"], dubbing.probe_media(rotated)["height"]), (180, 320))

    def test_overlap_and_overlong_speech_are_rejected_without_trimming(self):
        chunk = self.root / "one.wav"
        write_audio(chunk, 2)
        with self.assertRaises(ValueError):
            dubbing._assemble([(0., chunk), (1., chunk)], 5, self.root / "bad.wav")
        job = self.make_job()
        target = self.root / "fitted.wav"
        with self.assertRaises(ValueError):
            dubbing._fit_pcm(chunk, target, 1, job["id"])
        self.assertFalse(target.exists())

    def test_failed_fitting_never_publishes_a_cached_partial(self):
        job = self.make_job()
        raw = self.root / "raw.wav"
        write_audio(raw, 1)
        target = self.root / "fit.wav"
        def wrong_length(command, job_id):
            write_audio(Path(command[-1]), 2)
        with patch.object(dubbing, "_run_command", side_effect=wrong_length):
            with self.assertRaises(ValueError):
                dubbing._fit_pcm(raw, target, 1.5, job["id"])
        self.assertFalse(target.exists())

    def test_cancelled_queue_token_cannot_cancel_or_run_its_retry(self):
        job = self.make_job()
        dubbing.update_job(job["id"], queue_token="new")
        self.assertIsNone(dubbing._QueuedStore.get_job(job["id"] + ":old"))
        dubbing._QueuedStore.update_job(job["id"] + ":old", status="cancelled")
        self.assertEqual(dubbing.get_job(job["id"])["status"], "ready")

    def test_submission_failure_does_not_leave_a_phantom_queued_job(self):
        job = self.make_job()
        with patch.object(voice_studio, "status", return_value={"connected": True}), \
             patch.object(dubbing.MEDIA_QUEUE, "submit", side_effect=RuntimeError("queue unavailable")):
            response = self.client.post("/api/dubbing/jobs/" + job["id"] + "/render", json={})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(dubbing.get_job(job["id"])["status"], "failed")

    def test_windows_sharing_violation_retries_atomic_publication(self):
        from shorts_generator import storage
        target = self.root / "state.json"
        target.write_text("previous", encoding="utf-8")
        replace = storage.os.replace
        busy = PermissionError("brief sharing violation")
        busy.winerror = 5
        calls = []
        def locked_once(source, destination):
            calls.append(destination)
            if len(calls) == 1:
                raise busy
            replace(source, destination)
        with patch.object(storage.os, "replace", side_effect=locked_once), patch.object(storage.time, "sleep"):
            storage.atomic_write_text(target, "complete")
        self.assertEqual(len(calls), 2)
        self.assertEqual(target.read_text(), "complete")

    def test_long_dialogue_splits_without_concatenating_words(self):
        words = [{"start": i, "end": i + .8, "word": word} for i, word in enumerate(
            ["Hello", "there,"] + ["word"] * 25 + ["goodbye."])]
        segments = dubbing._build_segments({"segments": [{"start": 0, "end": 28,
            "text": "Hello there, " + "word " * 25 + "goodbye.", "words": words}]}, 30)
        self.assertGreater(len(segments), 1)
        self.assertTrue(segments[0]["text"].startswith("Hello there, word"))
        dubbing.validate_segments(segments, 30)
        self.assertEqual(dubbing._join_words([{"word": "你好"}, {"word": "世界"}]), "你好世界")

    def test_switching_to_voice_without_reference_text_transcribes_it(self):
        job = self.make_job()
        dubbing.update_voice(self.voice["id"], ref_text="")
        with patch.object(voice_studio, "status", return_value={"connected": True}), \
             patch.object(voice_studio, "unload"), \
             patch.object(voice_studio, "create_profile", return_value="test-profile") as profile, \
             patch.object(voice_studio, "synthesize", side_effect=lambda *args: write_audio(args[-1])), \
             patch.object(dubbing.transcriber, "transcribe_local", return_value={"segments": [{"text": "Exact sample words."}]}) as transcribe:
            dubbing._render(job)
        self.assertEqual(transcribe.call_args[0][0], self.voice["path"])
        self.assertEqual(profile.call_args[0][0]["ref_text"], "Exact sample words.")
        self.assertEqual(dubbing.get_voice(self.voice["id"])["ref_text"], "Exact sample words.")

    def test_translation_retries_reuse_completed_batches(self):
        job = self.make_job()
        segments = [{"id": i + 1, "start": i * 2., "end": i * 2. + 1.,
            "text": "Hello.", "text_original": "Hello."} for i in range(21)]
        first = json.dumps({"segments": [{"id": i + 1, "text": "Merhaba."} for i in range(20)]})
        last = json.dumps({"segments": [{"id": 21, "text": "Merhaba."}]})
        with patch("shorts_generator.local.llm.call_local_llm", side_effect=[first, RuntimeError("connection failed")]):
            with self.assertRaises(RuntimeError):
                dubbing._translate(segments, "tr", job["id"])
        with patch("shorts_generator.local.llm.call_local_llm", return_value=last) as translate:
            result = dubbing._translate(segments, "tr", job["id"])
            self.assertEqual(translate.call_count, 1)
            self.assertEqual([s["text"] for s in result], ["Merhaba."] * 21)

    def test_uploaded_voice_reference_and_invalid_video(self):
        response = self.client.post("/api/dubbing/voices", data={"name": "Uploaded", "language": "en"},
            files={"file": ("reference.wav", self.reference.read_bytes(), "audio/wav")})
        self.assertEqual(response.status_code, 200)
        voice_id = response.json()["id"]
        self.assertEqual(self.client.get("/api/dubbing/voices/" + voice_id + "/audio").status_code, 200)
        response = self.client.post("/api/dubbing/upload", files={"file": ("fake.mp4", b"not video", "video/mp4")})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(list((dubbing.DATA_DIR / "sources").glob("*.mp4")))

    def test_full_video_render_and_retry_reuse_unchanged_speech(self):
        job = self.make_job()
        source = Path(job["config"]["source_path"])
        checksum = hashlib.sha256(source.read_bytes()).hexdigest()
        calls = []
        def synthesize(text, profile, language, engine, duration, destination):
            calls.append(text)
            write_audio(destination)
        with patch.object(voice_studio, "status", return_value={"connected": True}), \
             patch.object(voice_studio, "unload"), \
             patch.object(voice_studio, "create_profile", return_value="test-profile"), \
             patch.object(voice_studio, "synthesize", side_effect=synthesize), \
             patch.object(dubbing.transcriber, "transcribe_local") as transcribe:
            dubbing._render(job)
            self.assertFalse(transcribe.called, "Captions off must skip the final ASR pass")
            final = dubbing.get_job(job["id"])
            result = final["results"][0]
            media = dubbing.probe_media(dubbing.OUTPUT_DIR / result["filename"])
            self.assertEqual((media["width"], media["height"]), (320, 180))
            self.assertAlmostEqual(media["duration"], 8, delta=.1)
            self.assertEqual(self.client.get("/api/dubbing/media/" + result["filename"]).status_code, 200)
            script = dubbing.read_script(job["id"])
            script["segments"][1]["text"] = "Changed second line."
            dubbing.write_script(job["id"], script["segments"])
            dubbing._render(dubbing.get_job(job["id"]))
            self.assertEqual(len(calls), 3, "Only the edited segment should be regenerated")
            self.assertEqual(len(dubbing.get_job(job["id"])["results"]), 2)
        self.assertEqual(checksum, hashlib.sha256(source.read_bytes()).hexdigest())

    def test_optional_captions_use_native_landscape_canvas(self):
        job = self.make_job()
        job["config"]["captions"] = True
        transcript = {"segments": [{"start": 1., "end": 2.5, "text": "Hello there.", "words": [
            {"start": 1., "end": 1.7, "word": "Hello"}, {"start": 1.7, "end": 2.5, "word": "there."}]}]}
        with patch.object(voice_studio, "status", return_value={"connected": True}), \
             patch.object(voice_studio, "unload"), \
             patch.object(voice_studio, "create_profile", return_value="test-profile"), \
             patch.object(voice_studio, "synthesize", side_effect=lambda *args: write_audio(args[-1])), \
             patch.object(dubbing.transcriber, "transcribe_local", return_value=transcript) as transcribe:
            dubbing._render(job)
            self.assertTrue(transcribe.called)
        ass = (dubbing.work_dir(job["id"]) / "captions.ass").read_text(encoding="utf-8")
        self.assertIn("PlayResX: 320", ass)
        self.assertIn("PlayResY: 180", ass)
        self.assertTrue(dubbing.get_job(job["id"])["results"][0]["captions"])

    def test_captions_stay_inside_generated_speech_windows(self):
        segments = [{"start": 0., "end": 5., "text": "Hello, welcome.", "words": [
            {"start": 0., "end": 2., "word": "Hello"},
            {"start": 2.8, "end": 3.2, "word": "hallucination"},
            {"start": 4., "end": 5., "word": "welcome."}]}]
        result = dubbing._bound_captions(segments, [(1., 2.5), (4., 6.)])
        self.assertEqual([w["word"] for w in result[0]["words"]], ["Hello", "welcome."])
        self.assertEqual(result[0]["words"][0]["start"], 1.)

    def test_export_publication_never_overwrites_existing_video(self):
        original, new = self.root / "keep.mp4", self.root / "new.mp4"
        original.write_bytes(b"keep")
        new.write_bytes(b"new")
        with self.assertRaises(FileExistsError):
            dubbing._publish(new, original)
        self.assertEqual(original.read_bytes(), b"keep")


if __name__ == "__main__":
    unittest.main()
