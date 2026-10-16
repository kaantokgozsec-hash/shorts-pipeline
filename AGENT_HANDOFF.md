# AGENT HANDOFF — read this first

> **Purpose:** everything a fresh session (or another agent) needs to continue work on
> Autonomous Shorts Studio without re-deriving it. Pair it with `TECH_HANDOUT.md`
> (architecture + API) and `IMPROVEMENTS.md` (roadmap).
>
> **Last updated:** 2026-10-07 · **Version:** 3.5.0

---

## 1. How to resume in a new chat

Paste this:

> Read `AGENT_HANDOFF.md`, `TECH_HANDOUT.md` and `IMPROVEMENTS.md`, then continue.

Then state the task. The repo is the source of truth — the doc tells you where to look.

**A findable copy also sits on the Desktop:** `C:\Users\Kaan\Desktop\shorts_pipeline_HANDOFF.md`.
It is refreshed automatically on every dashboard launch by `tools/sync_handoff.py`
(also runnable by hand). The **repo copy is canonical**; edit that one.

**Launching the dashboard is non-destructive.** `python run_dashboard.py` detects an
already-running Studio and just opens it (it does not kill it). To load code changes:
`python run_dashboard.py --restart` — and even then it refuses to restart while jobs are
`queued`/`processing`/`cancelling`, so nothing in flight is lost.

---

## 2. What this project is

A local, zero-cloud-cost pipeline that turns long videos (YouTube, podcasts, local MP4s)
into **1080x1920 vertical shorts**, plus the extra tools the creator actually uses:

| Tool | Tab | What it does |
|---|---|---|
| **Clipper** | Create | Long video → N ranked viral shorts (scene-aware reframe, captions anywhere on screen, manual hook/banner, **Careful captions** review, hook card, BGM) |
| **Collage** | Collage | Split-screen "brainrot": meme/clip on top, gameplay below, per-side mute, 60 fps |
| **Meme Downloader** | Downloader | Stock the material folders from Instagram/TikTok/Shorts (yt-dlp) |
| **Fixed overlay(s)** | Overlay | Images stuck to the "glass" over every output (logo, bug sticker…) |
| **Overlay Video** | Overlay Video | Upload any video → same video back with only the overlay preset (no captions/crop/music; unchanged copy if no overlay) |
| **Voice & Dub** | Voice & Dub | Full-length voiceover: saved cloned voices, optional LLM translation, editable timed script, optional captions |
| **HyperFrames** | HyperFrames | Native HeyGen HyperFrames timeline, local Codex chat, and MP4 exports into the Library |

**Run it:** double-click `Launch_Shorts_Studio.bat` → http://127.0.0.1:8555
(the .bat frees the port itself via `run_dashboard.py`).

---

## 3. Where everything lives

```
shorts_pipeline/
├─ server.py                 FastAPI: all HTTP endpoints (clipper, collage, downloader, overlay, motion, preview)
├─ run_dashboard.py          Launcher: frees port 8555, faulthandler + server.log/crash.log, asyncio noise filter
├─ motion_studio.py          HyperFrames router (/api/motion/*) + config in data/motion_config.json
├─ shorts_generator/
│  ├─ concurrency.py         MediaQueue + HEAVY_LOCK + JobCancelled  ← one native media job at a time
│  ├─ storage.py             Atomic JSON writes + snapshot reads (crash-safe persistence)
│  ├─ analysis_cache.py      Reuse highlight analysis when transcript+model+prompts match
│  ├─ data_manager.py        settings.json / jobs.json (clipper)
│  ├─ collage.py             Split-screen builder (scene-free: top/bottom, split, randomize, bar-trim)
│  ├─ collage_jobs.py        Collage job store + runner
│  ├─ meme_downloader.py     yt-dlp wrapper + job store (WhatsApp-safe transcode, force re-download)
│  ├─ dubbing.py             Full-length dubbing store + runner (timed segments, resumable speech, captions)
│  ├─ dubbing_api.py         /api/dubbing/* router (voices, jobs, script edits, render, media)
│  ├─ voice_studio.py        Bridge to the external local VoiceStudio TTS service (127.0.0.1:3900)
│  ├─ overlay.py             Fixed screen overlay compositor (normalized, multi, rotation-safe)
│  ├─ overlay_video.py       Overlay Video jobs: exact video in → overlay preset out (copy when none active)
│  ├─ caption_review.py      Careful captions: editable review of the exact lines before render (timings kept)
│  ├─ presets.py             Caption presets (all currently == Classic)
│  ├─ preview.py             Server-rendered 1080x1920 caption/framing preview (Pillow)
│  ├─ pipeline_runner.py     Clipper job runner (gated by MediaQueue/HEAVY_LOCK)
│  └─ local/
│     ├─ reframe.py          ★ Scene-aware virtual camera: shot detection, TRACK/GENERAL/WIDE, punch-ins
│     ├─ clipper.py          Per-clip staging: cut → reframe/direct-fit → captions → BGM → intro → loudnorm
│     ├─ subtitles.py        Kinetic karaoke captions (ASS)
│     ├─ voiceover.py        Edge-TTS hook card, BGM mix (volume/start/fade), loudnorm
│     ├─ transcriber.py      faster-whisper + .srt + .words.json cache
│     └─ mediapipe_cropper.py  Thin compatibility shim over reframe.py
├─ static/                   index.html + app.js + studio.js + studio.css + motion-tab.js + dubbing-tab.js + dubbing.css
├─ tools/make_compatible.py  Bulk-convert footage to H.264/AAC (WhatsApp/editors)
├─ tools/sync_handoff.py     Mirror AGENT_HANDOFF.md to the Desktop (runs on every launch)
├─ tools/setup_voice_studio.ps1  Install the pinned VoiceStudio runtime under %LOCALAPPDATA%
└─ tests/                    selftest_*.py + test_studio_reliability.py + test_dubbing.py + test_studio_ui.cjs
```

**Outside the repo (do not assume they exist elsewhere):**
- `C:\Users\Kaan\Desktop\JUPITER_MATERIALS\` — memes, gameplays, PNG overlays (`PNG\`), wishlist.
- `assets/bgm/` — music library. `assets/overlays/` — uploaded overlays.
- **The VoiceStudio runtime lives OUTSIDE the repo** —
  `%LOCALAPPDATA%\ShortsStudio\VoiceStudio` (installed by `tools/setup_voice_studio.ps1`,
  pinned release v0.5.6), with its **own `.venv`**, service on `127.0.0.1:3900`, model/data
  caches in `%LOCALAPPDATA%\ShortsStudio\voice-data|voice-models`. Overrides:
  `VOICESTUDIO_URL`, `VOICESTUDIO_API_KEY`, `VOICESTUDIO_HOME`. Start it from the tab.
  Saved voices, source uploads and scripts live in `data/dubbing/`; exports in
  `output/dubbing/`.
- **The active HyperFrames project lives OUTSIDE the repo** —
  `C:/Users/Kaan/Documents/Codex/2026-10-05/i-x20/outputs/Jupiter_Hyperframes`, path stored in
  `data/motion_config.json`, Node from `~/.cache/codex-runtimes/...`. Coordinator port 8762;
  native preview port 8763. `composition/index.html` is shared by timeline and chat edits.
  Use the workspace header's **Export to Library** action for pipeline imports.
  The former `Jupiter_Remotion_CLI` project is an archive, not the active editor.

---

## 4. How to verify a change (fast → thorough)

```powershell
$bin = "C:\Users\Kaan\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-9.0.2-full_build\bin"
$env:PATH = "$bin;" + $env:PATH
$env:FFMPEG_BIN = "$bin\ffmpeg.exe"; $env:FFPROBE_BIN = "$bin\ffprobe.exe"

.\.venv\Scripts\python.exe -m compileall -q shorts_generator server.py run_dashboard.py motion_studio.py
.\.venv\Scripts\python.exe tests\test_studio_reliability.py     # 34 unit tests, ~3s
.\.venv\Scripts\python.exe tests\test_dubbing.py                # 18 dubbing tests, ~10s
.\.venv\Scripts\python.exe tests\selftest_classifier.py
.\.venv\Scripts\python.exe tests\selftest_overlay.py
.\.venv\Scripts\python.exe tests\selftest_bgm.py
.\.venv\Scripts\python.exe tests\selftest_collage.py
.\.venv\Scripts\python.exe tests\selftest_downloader.py
.\.venv\Scripts\python.exe tests\selftest_clipper.py            # slowest (~1 min)
```

Server health: `GET /api/system` → `code_stale` must be `false` after a restart.

---

## 5. Non-obvious invariants (breaking these causes real bugs)

1. **One native media job at a time.** MediaPipe/TFLite, OpenCV and CTranslate2 are not
   thread-safe; running two jobs concurrently caused a hard native crash
   (`0xc0000409` in `ucrtbase.dll`) that killed the server with *no traceback*.
   Clipper + collage jobs must go through `concurrency.MediaQueue` / `HEAVY_LOCK`.
2. **MediaPipe graph is shared + lock-serialised** (`reframe._DETECT_LOCK`), created once,
   closed at exit. Do not rebuild it per clip.
3. **Every captured subprocess call must use** `encoding="utf-8", errors="replace"`.
   The Windows locale codec (cp1254) raises `UnicodeDecodeError` on ffprobe/ffmpeg
   metadata containing non-ASCII (e.g. media titles).
4. **Keep log strings ASCII.** The Turkish console codepage mangles `→`, `—`, … when
   scripts print them (the app is fine; test harnesses and consoles are not).
5. **Overlay coordinates are normalized (0..1)** of the frame, and the **rotated canvas is
   computed in Python and passed as explicit `ow`/`oh`**. Never use
   `rotate=…:ow=rotw(iw):oh=roth(ih)` — `rotw()` takes the *angle*, so `rotw(iw)` rotates by
   `iw` radians, producing a swapped/cropped canvas (the "logo looks fine in preview but is
   sliced in the render" bug).
6. **Overlays are composited last**, after reframing and captions — that is what makes them
   look "stuck to the glass" while the video pans/zooms.
7. **Downloads must end up H.264/AAC.** Instagram serves VP9; `merge_output_format=mp4` only
   sets the container. The downloader prefers `avc1`+`mp4a` and the *WhatsApp-safe* toggle
   re-encodes leftovers. Never report "Nothing downloaded" as failure when yt-dlp simply
   skipped an archived URL — that is a successful no-op (`force` re-downloads).
8. **Backend changes require a server restart** — HTML is read from disk per request, Python
   modules are imported once. `/api/system.code_stale` + the amber "Restart needed" pill exist
   for exactly this reason.
9. **Jobs left `processing` by a dead process are marked Interrupted on startup.** Don't
   "resume" them; re-run.
10. **Service worker / long-running server is owned by the user's console.** Agents have
    repeatedly restarted the dashboard; prefer asking, and if you must, use
    `run_dashboard.free_port(8555)` then relaunch.
11. **Voice & Dub shares the one-GPU rule.** Dubbing jobs run on the same `MediaQueue`
    as the clipper/collage (Whisper, Demucs separation and the external TTS model never
    load at once). `dubbing.release_whisper()` frees CTranslate2 and
    `voice_studio.unload()` flushes the TTS model before the other side runs; keep that
    hand-off ordering. The VoiceStudio runtime is a **separate Python venv** — never
    install its packages into this repo's `.venv`.

---

## 6. Current configuration (data/settings.json — git-ignored, survives resets)

- LLM: `deepseek` / `deepseek-v4.1-flash` @ `https://opencode.ai/zen/go/v1` (OpenCode Zen key).
  Note: OpenCode Go keys historically returned 402 for programmatic use — Gemini Flash is the
  $0 fallback. (No `gpt-6.1-sol` model is wired anywhere in the code.)
- Whisper: `base`, device `cuda` (falls back to CPU), word timestamps required.
- Caption preset: Classic (72 px, 4-word lower-third lines).
- Overlays: **3 active** — `wishlist.png` (0.495/0.91, 26 %, rot 1°), `bug.png` (0.09/0.49, 9 %,
  rot 167°), `Logo.png` (0.49/0.63, 47 %, rot 0°). Stored as a list under `overlays`.
- Collage defaults: main = top (meme length), split 65/35, randomize bottom, 60 fps.
- BGM: snowfall_ambient, volume 7 %, start 0 s, 0.6 s fades.

**Git-ignored (never commit):** `data/settings.json`, `data/jobs.json`,
`data/collage_jobs.json`, `data/download_jobs.json`, `data/motion_jobs.json`,
`data/dubbing/`, `data/analysis_cache/`, `data/caption_reviews/`,
`data/overlay_video/`, `data/cookies.txt`, `data/meme_download_archive.txt`,
`data/server.log`, `data/crash.log`, `data/studio-*-preview.png`, `output/`, `.env`.
**Untracked on purpose:** `APPLICATION_ACTION_PLAN.md`, `application_tracker.csv`
(private to the owner), plus personal audio in `assets/bgm/`.

---

## 7. Bug history worth remembering (all fixed — don't regress them)

| Symptom | Cause | Fix |
|---|---|---|
| Server vanished with no traceback | Concurrent native jobs → heap corruption | `MediaQueue`/`HEAVY_LOCK`, shared locked MediaPipe |
| Logo cropped/misaligned in render but fine in preview | `rotw(iw)` = rotate by `iw` **radians** | Compute rotated box in Python, pass explicit `ow`/`oh` |
| Combat footage / animations hijacked the crop | "a face exists → crop to it" | Content classifier → TRACK / GENERAL / WIDE (+ corner-face guard) |
| Huge 5-line captions | Stale SRT cache had no word timings + 104 px default | `.words.json` cache, enforced re-transcribe, 4-word/16-char/72 px blocks |
| `NameError: shutil` killed every voiceover-off job | missing import | imported at module level |
| UI controls did nothing / "didn't work" after a restart | browser reused cached JS; a running tab never re-fetches | `Cache-Control: no-cache, must-revalidate` middleware on `/` + `/static/*` (a normal F5 now loads new UI) |
| Deleted overlays kept coming back | empty `overlays` list fell back to the legacy single slot | empty list is authoritative; legacy only used when the key is absent |
| Captions wrong on names | ASR has no context | **Careful captions**: job pauses at `awaiting_review`; fix lines in the UI; approve to render (timings preserved) |
| `WinError 10048` on launch | stale process held 8555 | `run_dashboard.free_port()` (locale-independent PID lookup) |
| `findstr /c:` self-heal never matched | `/c:` makes the pattern literal (and netstat localises "LISTENING") | port cleanup moved into Python |
| Download "failed" for links already fetched | dedupe archive skip treated as error | no-op = completed + **Force re-download** toggle |
| WhatsApp rejected downloaded clips | MP4 container with **VP9** video | prefer `avc1`, WhatsApp-safe transcode, `tools/make_compatible.py` |
| Pops in background music | hard cut mid-waveform | BGM volume/start sliders + fades applied *after* the loop |
| Ghost job stuck at a percentage | thread died with the process | startup marks orphans Interrupted |
| `UnicodeDecodeError: 'charmap'` | locale codec on subprocess output | `encoding="utf-8", errors="replace"` everywhere |
| Long video (>20 min) dies at analysis: *"no valid highlights in response"* after 3 attempts, ~4 min of retries | Chunks kept **absolute** timestamps in the prompt, but the answer was validated against the chunk's **duration** → every item in chunk 2+ clamped to the boundary and dropped (chunk 1 worked by coincidence — offset 0) | `build_transcript_text(chunk, time_offset=offset)` → chunk-relative prompts; rejection now **logs the model reply** and retries with a smaller ask |
| `run_dashboard.py --restart` refuses: *"a different application is using the port"* | launched through the `Desktop\shorts_pipeline` **junction**, while the server reports the canonical path — the launcher's identity check compares paths | launch from `C:\Users\Kaan\Desktop\distribution_coordinator\shorts_pipeline` (the canonical directory) |

---

## 8. Open items / next steps

1. **HyperFrames portability** — copy the external HyperFrames project into `motion/` so the
   feature is self-contained and versioned.
2. **SPLIT layout** for two-speaker podcasts (stack speakers, captions on the seam).
3. **Silence/filler jump-cutting** inside clips (retention).
4. **Emphasis SFX** + progress bar overlay.
5. **NVENC encode path** (the 4050 is idle during x264 renders).
6. **Direct publishing** (upload-post / YouTube Data API) once posting cadence matters.
7. Caption presets are placeholders — differentiate Classic/Hormozi/Minimal/Documentary.
8. Library UX: hide clips whose files were deleted (partly done via `exists` flag).

---

## 9. Release history (tags, all pushed to the private GitHub repo)

```
v3.5.0  Careful captions review (pause → fix names → approve) + Overlay Video tab + stale-UI/ghost-overlay fixes
v3.4.0  Caption position 0-100% (anywhere vertically) + manual hook/banner text; direct clips default captions to middle
v3.3.0  Voice & Dub tab: cloned local voices, full-length dubbing, translation, captions
v3.2.0  Direct clip mode: already-cut file → one short, no AI picks, no crop (captions/BGM/hook/overlays stay)
v3.1.0  HyperFrames engine: native timeline + Codex chat, Export to Library (replaces Remotion)
v3.0.0  Motion Studio tab, atomic storage, analysis cache, MediaQueue, UI refactor
v2.9.1  Overlay UI: per-row image picker + Add image file
v2.9.0  Multiple overlays + fixed rotation/crop bug
v2.8.0  BGM volume / start / fades + live preview player
v2.7.4  Downloader: archive no-op is success, Force re-download
v2.7.3  WhatsApp/editor compatibility (H.264)
v2.7.2  Ghost-job recovery, log noise, utf-8 subprocess decode
v2.7.1  Fixed random native crashes (concurrency)
v2.7.0  Meme Downloader tab
v2.6.0  Fixed screen overlay
v2.5.x  Collage tool (split-screen, split slider, randomize), presets
```

**Restore point:** `git reset --hard v3.5.0` (settings/jobs in `data/` are untracked and survive).
