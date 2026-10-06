# Autonomous Shorts Studio — Technical Architecture & Operations Handout

> **Document Version:** 3.5.0  
> **Target Platform:** NVIDIA CUDA 12 / Windows 11 / Python 3.12  
> **System Architecture:** 100% Local Hardware Video Processing Engine with Cloud/Local LLM Hybrid Scoring  

---

## 1. Executive Summary & Core Mission

**Autonomous Shorts Studio** is an enterprise-grade, zero-cloud-cost media processing pipeline designed to ingest long-form horizontal video (YouTube URLs, podcasts, webinars, MP4 files) and autonomously transform them into viral, high-retention 9:16 vertical short-form videos (YouTube Shorts, TikTok, Instagram Reels).

### Key Differentiators:
* **$0 Media Processing Cost:** Transcription (Whisper), facial landmark centroid tracking (MediaPipe), kinetic caption rendering (OpenCV/PIL), and video encoding (FFmpeg NVENC) execute **100% locally on user GPU hardware** (NVIDIA RTX 4050 Laptop GPU).
* **F5 Refresh & Crash Resilience:** Decoupled background thread architecture with persistent state serialization (`data/jobs.json`) guarantees zero work loss upon browser refreshes, disconnects, or client shutdowns.
* **AI Cognitive Virality Scoring:** Leverages DeepSeek 4.1 Flash (or Gemini 2.5 Flash / GPT-4o-mini) to identify high-retention dialogue segments, write clickbaity hook sentences, and generate punchy 3-word headline banners.
* **Sample-Accurate Audio-Video Sync:** Normalized FFmpeg timebases and sample rates eliminate stream drift and lip-sync mismatch down to <= 0.04s.

---

## 2. High-Level System Architecture

```mermaid
flowchart TD
    subgraph UI ["Client Layer (Browser)"]
        WebUI["Dark Glassmorphism Web Dashboard\n(HTML5, CSS3, Vanilla JS)"]
        AudioLib["Dynamic MP3 Audio Library\n& Explorer Sync"]
        Player["HTML5 Video Player\n(Range Request Streaming)"]
    end

    subgraph Server ["FastAPI Application Server (Port 8555)"]
        Router["Uvicorn ASGI Server\nREST API & Static Router"]
        DataMgr["Data & State Manager\n(data/jobs.json & data/settings.json)"]
        QueueMgr["Non-Blocking Thread Worker\n(Background Pipeline Runner)"]
    end

    subgraph GPU_Engines ["Local GPU Processing Engines (CUDA 12)"]
        YTDLP["yt-dlp Engine\n(Cached 1080p Stream Ingestion)"]
        Whisper["faster-whisper (CTranslate2)\nFloat16 / Word Timestamps"]
        Scenes["OpenCV Histogram Scene Detector\n(Per-Shot Boundaries)"]
        BlazeFace["MediaPipe BlazeFace\nTFLite Candidate Detector"]
        Cam["Scene-Aware Virtual Camera\nSafe Zone / Constant Pan / Cut-Snap"]
        Layout["Per-Scene Layout Router\nTRACK | GENERAL (Blurred B/G)"]
        Subtitles["Kinetic Word Subtitle Engine\nKaraoke Pop & Drop Shadows"]
        EdgeTTS["Edge-TTS Synthesis Engine\n(+40% Accelerated Neural Voices)"]
        FFMPEG["FFmpeg 9.0+ Full Build\nsendcmd Crop / Concat / Loudnorm"]
    end

    subgraph LLM_Cloud ["Inference Layer (JSON Schema)"]
        DeepSeek["DeepSeek 4.1 Flash\n(OpenCode Go / Platform API)"]
        Gemini["Google Gemini Flash\n(Fallback Backend)"]
    end

    WebUI --> Router
    Router --> DataMgr
    Router --> QueueMgr
    QueueMgr --> YTDLP
    YTDLP --> Whisper
    Whisper --> DeepSeek
    DeepSeek --> Scenes
    Scenes --> BlazeFace
    BlazeFace --> Cam
    Cam --> Layout
    Layout --> Subtitles
    Subtitles --> EdgeTTS
    EdgeTTS --> FFMPEG
    FFMPEG --> DataMgr
    DataMgr --> Player
```

---

## 3. Detailed Component Architecture

### 3.1. Localhost Server & State Machine (`server.py` & `data_manager.py`)
The system runs on **FastAPI** with **Uvicorn**, providing asynchronous non-blocking request handling:
* **Storage Isolation:** Persistent parameters are decoupled into:
  * `data/settings.json`: API credentials, active model, Whisper device selection, smoothing factors.
  * `data/jobs.json`: Append-only job history containing stage progress ($0\%\to 100\%$), logs, and metadata.
  * `.env`: OS-level environment fallbacks.
* **Partial Content Video Streaming:** Native HTTP 206 `Range` header support via FastAPI `FileResponse`, enabling millisecond scrubbing and immediate video playback in the browser.

### 3.2. Speech-to-Text & Sub-Second Alignment (`local/transcriber.py`)
Audio transcription is handled locally using `faster-whisper` backed by `CTranslate2`:
* **Device Acceleration:** Targets NVIDIA CUDA with fallback to multi-threaded CPU execution.
* **Timestamp Precision:** Word-level timestamps (`word_timestamps=True`) produce exact start and end bounds for every spoken word.
* **SRT Disk Caching:** The resulting transcripts are cached as `.srt` files matching the source video hash, eliminating redundant transcription passes when multiple shorts are cut from the same source.

### 3.3. AI Cognitive Virality Discovery (`highlights.py` & `local/llm.py`)
Viral candidate detection operates via structured JSON output from LLMs:
* **Transcript Structuring:** Converts word-level segments into consolidated speech chunks with absolute timestamp offsets.
* **Classification Prompting:** Instructs the LLM to classify content density (interview, lecture, debate) and extract self-contained narrative arcs lasting between 15 and 45 seconds.
* **Hook Engineering:** Demands two distinct elements:
  1. `hook_sentence`: The exact sentence spoken in the video that initiates the clip.
  2. `voiceover_hook`: An urgent 4–7 word spoken teaser engineered for modern dopaminergic retention (e.g., *"You can't think your way out!"*).
  3. `headline_banner`: High-contrast 2–4 word title sticker for the top third of the frame.

### 3.4. Shot Detection, Virtual-Camera Reframing & Per-Scene Layouts (`local/reframe.py`)
To convert 16:9 widescreen into 9:16 vertical shorts without letterboxing, the engine treats the reframe as a **virtual camera moving through an edited sequence**, not a per-frame face chase:

1. **Single downscaled analysis pass.** The clip is decoded once at ≤640 px wide via FFmpeg rawvideo. Per-frame HSV histograms and MediaPipe BlazeFace candidate boxes (every `REFRAME_DETECT_STRIDE` frames) are collected together.
2. **Shot detection.** Bhattacharyya distance between consecutive histograms above `REFRAME_SCENE_THRESHOLD` marks a cut; scenes shorter than `REFRAME_SCENE_MIN` are merged. Every shot is then framed **independently**.
3. **Per-scene content classification (all local).** For each shot the engine measures four cheap signals — face presence/stability/size, frame motion, Canny edge density and shot duration — and decides one of three treatments. Neighbour hysteresis stops the layout blinking on busy sequences.
   * `TRACK` — one large, steady, near-centre face (the only case where cropping is safe). Face-aware crop with the virtual camera below.
   * `GENERAL` — two or more steady faces (panel / interview). Foreground scaled to ~42% of the output height over a blurred bed.
   * `WIDE` — everything else: graphics, 3D animation, slides, screen recordings, maps, action montage, crowds (3+ faces), or very short inserts. The **whole frame** is shown at full width over a blurred bed so nothing important is cropped away.
   A face parked in the corner of an explainer, or a soldier's face inside combat B-roll, therefore no longer hijacks the crop — the shot is classified as graphics/action and the full frame is kept.
   The operator can override the classifier at any time via the **Framing mode** control (`auto` / `track` / `wide` / `general` / `center`).
4. **Sticky speaker tracking.** Candidates are matched to tracks by centre distance (15% of frame width, 1 s memory) with score decay, a **3× stickiness bonus** for the active speaker and a **30-frame switch cooldown**. Two faces can no longer ping-pong the frame.
5. **Safe-zone virtual camera.** The crop window is **still** while the subject stays inside a dead zone (`REFRAME_SAFE_ZONE`, default 22% of crop width); when the subject leaves it, the camera **pans at a constant, human speed** (fast when the error is large). A large target jump must **repeat for N frames** before the camera commits, killing one-frame false detections.
6. **Cut-snap.** On every detected scene cut the tracker resets and the camera **snaps instantly** to the new subject. There is no EMA anywhere, so the old "slow pan across the whole frame after a cut" artefact is gone.
7. **Beat-synced punch-ins.** Audio-envelope peaks (`REFRAME_PUNCH_*`) drive small (1.10×) deliberate pushes with an asymmetric fast-in / hold / slow-out curve. This is a deliberate edit, never a continuous auto-zoom.
8. **One native FFmpeg render.** The camera path is written as `sendcmd` crop commands (deduped to change-points) and FFmpeg decodes → crops → scales (Lanczos) → encodes **once** per scene, then concatenates with stream copy and muxes the source audio. Output is always ≥ **1080 px wide** (`REFRAME_DELIVERY_WIDTH`).

```
      Detected Shot Boundaries (from HSV histograms)
   ┌──────────┬─────────────┬──────────────┬───────────┐
   │  Shot A  │   Shot B    │   Shot C     │  Shot D   │
   │  TRACK   │   TRACK     │    WIDE      │  TRACK    │
   └──────────┴─────────────┴──────────────┴───────────┘
        │            │              │             │
   safe-zone    cut -> SNAP     blurred bg     safe-zone
   pan camera   to new face     (no face)     pan camera
        │            │              │             │
        └────────────┴──────────────┴─────────────┘
                          │
              Native FFmpeg sendcmd render
                          ▼
              Exported 9:16 Portrait (1080x1920)
```

### 3.5. Kinetic Subtitle Engine (`local/subtitles.py`)
* **Typography:** Integrates viral creator font families loaded from `fonts/`:
  * *The Bold Font* (Alex Hormozi style)
  * *Anton* (Viral TikTok aesthetic)
  * *Bebas Neue* (Tall documentary clean)
  * *Montserrat Black* (Modern minimalist)
  * *Bangers* (High-energy comic book style)
* **Semantic Chunking:** Caption blocks break on sentence punctuation, a 4-word / 16-character budget and a maximum on-screen duration (1.6s), so a caption is a short one-line phrase rather than a paragraph.
* **Word Highlighting:** Single-word karaoke — the active word is highlighted in vibrant electric yellow (`#FFE600`) with a 90%→108% scale pop over 110 ms; inactive words render white with a heavy dark outline.
* **Anywhere on screen:** the job's `caption_pos` (0..1 of the canvas height, Studio slider 0–100%) anchors the caption block's center via `\an5\pos()` — 0% top, 50% middle, 100% bottom. Omitted/legacy jobs keep the lower-third `margin_v`. The live preview follows the slider.
* **Unobtrusive Sizing:** `PlayResX/PlayResY = 1080x1920` (native), 72 px captions, 7 px outline, anchored in the lower third (360 px from the bottom) so the footage stays readable.
* **Pop-In Hook Banner:** A 2–4 word headline sticker pops in for the first 3.6s at the top third of the frame.
* **Safe Zone Guarding:** Captions sit at $Y \approx 1500\text{px}$ ($78\%$ frame height) to clear TikTok / YouTube Shorts UI buttons.

### 3.6. Voiceover Hook Synthesis, BGM Mixing & Loudness (`local/voiceover.py`)
* **Accelerated Speech Rate (`+40%`):** Microsoft Edge-TTS neural model `en-US-AndrewMultilingualNeural` is configured with speed scaling (`rate="+40%"`), delivering a complete 6-word hook in $1.4\text{s} - 2.0\text{s}$.
* **Hook Pre-Roll Visual Card:** A standalone 1.5–2.0s intro card is rendered using the video's opening frame, dark vignette shader, animated zoom, headline text, and the accelerated voiceover.
* **Stream Concatenation:** Merges the intro card and cropped main video using FFmpeg's `filter_complex concat`:
  ```bash
  [0:v:0]scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30[v0];
  [1:v:0]scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30[v1];
  [0:a:0]aformat=sample_rates=48000:channel_layouts=stereo[a0];
  [1:a:0]aformat=sample_rates=48000:channel_layouts=stereo[a1];
  [v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]
  ```
* **BGM Ducking Engine:** Background audio (`assets/bgm/`) is mixed under dialogue with `aloop=loop=-1:size=2e+09`. The operator controls the **volume** (linear gain, default `0.07` ≈ −23 dB), a **start offset** (seek into the track so it opens on a phrase rather than a hard cut), and a **fade in/out** (`0.6 s`, applied *after* the loop so it never repeats) — which is what stops the music from popping. All three are settable in the Create tab with an in-UI **preview player** that seeks to the chosen start at the chosen volume.
* **Social Loudness Normalization (`normalize_loudness`):** The finished clip's audio is normalised to **−14 LUFS / −1.5 dBTP** (video stream-copied, audio re-encoded) so TikTok / Reels / Shorts do not turn it down relative to competing clips.

### 3.7. Upload Kit & Posting Metadata (`highlights.py`, `pipeline_runner.py`)
* After the top-N clips are chosen, a second LLM pass writes a **≤60-char title**, a **description** and **5–8 hashtags** per clip.
* Each rendered short is accompanied by `<clip>.upload.txt` and `<clip>.upload.json` sidecars containing the title, description, hashtags, hook sentence, virality reason and score — ready to paste into the upload screen.

### 3.8. Studio Web UI & Live Preview (`static/index.html`, `shorts_generator/preview.py`)
The dashboard is a single-page studio with four views (Create, Library, Settings, Guide):
* **Create** exposes the full output recipe: clip count, aspect ratio, framing mode, camera stability, beat-synced punch-ins, caption preset, caption font, caption base/highlight colour, caption size, hook narrator and background music.
* **Studio preview** renders a real 1080x1920 still server-side (`POST /api/preview-caption`) using the same caption engine that burns the final clip, plus a schematic of the selected framing mode and the Shorts safe zones. Every style control updates it live, so the operator sees the output before spending GPU time.
* The chosen framing mode and caption style are persisted on the job and applied during the render, so the preview matches the export.
* **Library** shows every rendered short with its ready-to-post title, description and hashtags, and a player/download button.
* **Settings** holds the provider keys, model, transcription device and the defaults the Create view starts from.

### 3.9. Collage / Split-Screen Tool (`collage.py`, `collage_jobs.py`, Collage tab)
A **separate tool** for the "brainrot" split-screen style (gameplay on the bottom, a
meme or clip on top). It does not touch the main clipper in any way — own module,
own job store (`data/collage_jobs.json`), own output folder (`output/collage/`).

* **Sources** come from `C:\Users\Kaan\Desktop\JUPITER_MATERIALS` (env `COLLAGE_ROOT`).
  Every subfolder with videos is offered as a pool: `Memes`, `Gameplays`,
  `Clipped Shorts`, `Random Devlogs`. `Sound Effects` (audio only) is ignored for
  video pools, and an empty `Wishlist Videos` folder is simply skipped.
* **Two modes**: *manual* (pick the exact top and bottom video) or *random batch*
  (choose a top folder, a bottom folder and a count; the runner samples that many
  pairs). The optional **Include Wishlist Videos** toggle folds that folder into the
  top pool — when it is empty, nothing changes.
* **Layout**: each source is cover-cropped to fill its band of a 1080x1920 frame
  and the two bands are stacked. A **Top / bottom split** slider (0.2–0.8, default
  0.5) decides how much room each side gets, with a live preview so a meme is never
  squashed; the gameplay is typically pushed smaller (e.g. 65/35). Before cropping,
  `cropdetect` trims any baked-in black bars so sources actually fill.
* **Audio**: each side has an independent **mute** toggle. Unmuted tracks are mixed;
  if both are muted the collage is silent. Muting one side isolates the other's audio.
* **Length rule**: one side sets the length — by default the **top (meme)**, so each
  collage is exactly the meme's length; options are top / bottom / longest.
  The collage length equals that duration (capped by `COLLAGE_MAX_SECONDS`, default
  180). The **other side loops** (video *and* audio) until the chosen side ends —
  a short clip never freezes and never runs forever.
* **Randomized background (`randomize`)**: the long side (default: bottom/gameplay) is
  given a **random start offset** for every collage, so a batch no longer all open on
  the same first seconds. Set to none / top / bottom / both.
* **Captions**: optional. When on, the final mixed audio is transcribed with
  faster-whisper and the captions are burned with the same engine as the clipper.
* **Output**: 9:16, **60 fps** (or 30), H.264 + AAC, `+faststart`.

### 3.10. Fixed Screen Overlay (`overlay.py`, Overlay tab)
One **or more** images (e.g. a cockroach PNG plus a game logo) composited onto the
**finished** frame, *after* all cropping/reframing, so they never move with the
video — they read as if stuck to the viewer's phone glass. Applied to **every**
new clip and collage (a global list in `data/settings.json` under `overlays`).

* **Multiple overlays**: the Overlay tab manages a list — add, remove, enable/disable
  and edit each independently (own image, position, size, rotation, opacity). The
  preview shows them all stacked; the render chains one `overlay` per image off a
  single video decode.
* **Rotation is computed in Python and passed as explicit `ow`/`oh`.** *(The
  `rotate` filter's `rotw()`/`roth()` helpers take the **angle** as their argument —
  passing `rotw(iw)` asked FFmpeg to rotate by `iw` radians, which produced a
  swapped canvas and cropped/misaligned the image. Fixed in 2.9.0.)*

* **Placement is normalized** (0–1 of the frame) for the image centre and width,
  so it lands identically at any output resolution (9:16 / 4:5 / 1:1). The render
  resolves it against the actual frame size.
* **Controls**: enable, image picker, and sliders for horizontal, vertical, size,
  rotation (−180..180) and opacity, plus corner/centre anchor buttons and
  **click-to-place** on the preview.
* **WYSIWYG preview**: the Studio preview positions the image with the same
  normalized maths and `translate(-50%,-50%) rotate()`, matching the FFmpeg
  geometry under rotation.
* **Sources**: images are read from `JUPITER_MATERIALS\PNG` (env `OVERLAY_DIR`);
  uploads are saved to `assets/overlays/`.
* **Render**: `format=rgba` → scale → `colorchannelmixer` for opacity →
  `rotate` (transparent canvas) → `overlay` at the computed x/y. Video is
  re-encoded, audio is stream-copied.

### 3.11. Meme Downloader (`meme_downloader.py`, Downloader tab)
Keeps the material folders stocked from Instagram / TikTok / YouTube Shorts using
the same `yt-dlp` the pipeline already ships. Own job store (`data/download_jobs.json`).

* **Individual links**: paste one per line, pick a target folder (default `Memes`)
  and a quality cap (`best` / `1080` / `720`), and it downloads the MP4 into that folder.
* **Bulk mode**: paste a profile URL and it grabs the page's videos, optionally
  rewriting `instagram.com/<user>` to `.../<user>/reels/` (reels/shorts only) with a
  max-items cap.
* **Cookies**: Instagram (and private TikTok) usually require a logged-in session;
  a `cookies.txt` can be uploaded and is passed to yt-dlp (`data/cookies.txt`, git-ignored).
* **No duplicates**: a download archive (`data/meme_download_archive.txt`) skips
  videos already fetched. A browser User-Agent is sent, and one failing link does not
  abort the batch.
* **Any folder**: targets are every subfolder of the materials root, plus a custom
  absolute path field.

### 3.12. Direct Clip Mode (already-cut sources)
A Create-tab option for footage the creator has **already cut** (e.g. a finished
vertical short). Ticking **Direct clip** in the Source card sets `direct_clip` on
the job:

* **No AI moment picking** — the whole file becomes exactly one short (0 s to the
  file's duration). The highlight ranking, dedupe and boundary-snapping stages are
  skipped entirely; the LLM is still asked once, best-effort, for the hook,
  headline banner and posting kit (title / description / hashtags). If the model
  is unavailable the render proceeds with the transcript's opening line and empty
  metadata.
* **No crop, no analysis** — `reframe.fit_vertical` scales the entire frame to the
  delivery canvas over a blurred bed (the WIDE treatment) without MediaPipe, shot
  detection, a camera or `analyze()`. An already-vertical source fills the frame;
  a landscape source keeps every pixel.
* **The rest of the process is unchanged** — kinetic captions, BGM mix, hook intro
  card, social loudness normalisation (−14 LUFS), fixed overlays and the
  `.upload.txt` / `.upload.json` sidecars all still run. The UI defaults a direct
  clip's captions to the middle line and accepts **manual hook / headline text**
  (`hook_text`, `headline_text`) that overrides the AI wording on every clip.
* Stage 2 of the render observes the flag (`crop_clip_local(..., direct=True)`);
  the API field defaults to `false`, so existing jobs and retries behave exactly
  as before.

### 3.13. Voice & Dub — Full-Length Dubbing (`dubbing.py`, `dubbing_api.py`, `voice_studio.py`)
A separate tab that replaces a video's speech with a **saved cloned voice** while
preserving picture, full duration and pauses.

* **Saved voices**: 3–20 s clean reference (audio or video) is extracted to mono
  24 kHz PCM and kept in `data/dubbing/voices/`. Each voice has a name, language
  and optional exact transcript; references can be renamed, retranscribed or
  deleted, and the original upload is never removed.
* **Local speech, no TTS fees**: cloning and synthesis run through the official
  [VoiceStudio](https://github.com/debpalash/VoiceStudio) backend in a **separate
  Python environment** under `%LOCALAPPDATA%\ShortsStudio\VoiceStudio` (pinned
  v0.5.6, installed by `tools/setup_voice_studio.ps1`), served on
  `127.0.0.1:3900`; the tab can start it. `VOICESTUDIO_URL` / `VOICESTUDIO_API_KEY`
  / `VOICESTUDIO_HOME` point at an existing backend instead.
* **Two phases**: *Prepare timed script* transcribes the source, splits long
  utterances into ≤15 s segments and translates via the configured LLM (batched,
  cached per source+language, JSON-only, dialogue treated as quoted content).
  The operator reviews/edits text and timings, then *Generate full dub*.
* **Deterministic timing**: each line is synthesized into its slot, `atempo`-fitted
  only up to **1.18×**; lines that still overflow are flagged for editing rather
  than cut off. Silence-filled assembly places segments at exact offsets.
* **Resumable**: per-segment speech is content-hashed (text, language, engine,
  reference hash, slot) so retries and unchanged edits reuse completed audio;
  cancel stops at a safe boundary; restart-orphaned jobs become failed/retryable.
* **Options**: translate on/off, captions after dubbing (captions engine at the
  video's **native** dimensions), and *Keep music & ambience* (local Demucs
  `htdemucs` separation before mixing).
* **GPU discipline**: jobs run on the shared `MediaQueue`; the external TTS model
  is flushed (`/system/flush-memory`) before Whisper/Demucs load, and Whisper is
  released before synthesis. Outputs land in `output/dubbing/` (MP4 + final WAV)
  and appear in the Library.

### 3.14. Careful Captions — Review Before Render (`caption_review.py`)
Optional per-job gate (`review_captions`) for sources where ASR mangles names:

* The pipeline runs ingestion → transcription → AI picks (or the direct-clip
  highlight) and then **pauses** with status `awaiting_review`; nothing is
  rendered yet.
* `data/caption_reviews/<job_id>.json` stores the **exact lines that would be
  burned** (each transcript segment chunked with the renderer's own word budget)
  together with every word's start/end. The UI lists them per clip.
* Editing re-maps the new tokens onto the old intervals with a diff: an unchanged
  word keeps its exact timing; replaced/inserted words share that line's own
  span. Clip boundaries, duration and audio never move. Render then burns each
  reviewed line as exactly one block (`chunk=False` in the ASS engine).
* Approval (`POST /api/jobs/{id}/approve`) resumes the job straight to rendering
  (transcription is skipped); edits are revision-checked so two tabs can't
  silently overwrite each other. Cancel discards the review; deleting the job
  cleans it up.

### 3.15. Overlay Video — Exact Video In, Overlay Preset Out (`overlay_video.py`, Overlay Video tab)
One-shot tool for footage that must not be re-cut or captioned:

* Upload (or paste a path to) any video. The job snapshots the current overlay
  preset at creation time.
* **No active overlay** → the source is copied **byte-for-byte** to
  `output/overlay/` (no re-encode; the video itself is returned).
* **Active overlay(s)** → only the images are composited (`libx264` video,
  audio stream-copied, `+faststart`); duration, framing and audio are untouched.
  Non-MP4 containers switch to `.mp4` for that encode.
* Jobs run on the shared `MediaQueue`; the tab shows progress, an inline player
  and a download button. Upload copies live in `data/overlay_video/` (git-ignored)
  and are removed when the job record is deleted.

---

## 4. YouTube Shorts Music Copyright & 60-Second Policy

> [!WARNING]
> ### Crucial Creator Policy Rule
> Many creators mistakenly believe that any commercial song used under 60 seconds is automatically protected by fair use. On YouTube Shorts, this is legally inaccurate.

### The In-App vs Pre-Rendered Rule Matrix:

| Distribution Method | Copyrighted Pop Music (e.g. Drake, Billboard Top 100) | Royalty-Free / Custom Lo-Fi Beats (`assets/bgm/`) |
| :--- | :--- | :--- |
| **Pre-Burned into MP4 File** | ❌ **High Risk:** YouTube Content ID scans audio upon upload and issues claims/demonetization. | ✅ **100% Safe:** Zero Content ID flags, full monetization retained. |
| **Added in Mobile App ("Add Sound")** | ✅ **Safe:** YouTube pays blanket royalties under official label contracts for songs $< 60\text{s}$. | ✅ **Safe:** Can be used interchangeably. |

### Recommended Production Protocol:
1. **For pre-mixed independent audio:** Select *Snowfall Reverb Piano* or *Lo-Fi Chill Beat* inside the Studio dashboard.
2. **For trending commercial hits:** Set BGM to `None (Add Sound in YouTube App)` in our studio. Export the video, transfer to mobile, tap **"Add Sound"** in the YouTube Shorts upload screen, select the trending track, and set its volume slider to **$5\% - 10\%$**.

---

## 5. REST API Reference

The FastAPI service binds to `http://127.0.0.1:8555`.

### 5.1. System & Settings
* `GET /api/system`: Returns hardware status, GPU model name, CUDA readiness, and FFmpeg binary path.
* `GET /api/settings`: Returns persisted configuration JSON.
* `POST /api/settings`: Saves configuration JSON to `data/settings.json` and updates `.env`.
* `POST /api/test-llm`: Validates live API connectivity against the configured LLM endpoint.

### 5.2. Pipeline Execution
* `GET /api/jobs`: Lists all historical and active clipping jobs with progress percentages.
* `GET /api/jobs/{job_id}`: Retrieves granular progress, current processing stage, and log traces for a specific job.
* `POST /api/jobs`: Enqueues a new background clipping job.
  ```json
  {
    "url": "https://www.youtube.com/watch?v=C6ioLFXAMVE",
    "num_clips": 3,
    "aspect_ratio": "9:16",
    "font_name": "The Bold Font",
    "bgm_type": "snowfall_ambient",
    "voice_name": "en-US-AndrewMultilingualNeural",
    "direct_clip": false,
    "caption_pos": 0.5,
    "headline_text": "",
    "hook_text": ""
  }
  ```
* `DELETE /api/jobs/{job_id}`: Removes job record and cached state.

### 5.3. BGM Management & Media Streaming
* `GET /api/bgm-tracks`: Scans `assets/bgm/` and returns available audio tracks with title, size and **duration**.
* `GET /api/bgm-media/{filename}`: Streams a BGM track (HTTP 206 range) for the in-UI preview player.
* `POST /api/upload-bgm`: Accepts `multipart/form-data` audio file (`.mp3`, `.wav`, `.m4a`) and saves it to `assets/bgm/`.
* `POST /api/open-bgm-folder`: Opens `assets/bgm/` directly in Windows File Explorer.
* `POST /api/open-folder`: Opens `output/` directly in Windows File Explorer.
* `GET /api/media/{filename}`: Streams requested `.mp4` file using HTTP 206 Partial Content.

### 5.4. Studio Preview
* `GET /api/fonts`: Returns the caption fonts discovered in `fonts/`.
* `GET /api/presets`: Returns the caption style presets (Classic, Hormozi, Minimal, Documentary) and the default key. All presets currently resolve to the proven Classic styling (`shorts_generator/presets.py` is the single source of truth to differentiate them later).
* `POST /api/preview-caption`: Body `{font_name, font_size, primary_color, highlight_color, headline_banner, caption_text, active_word, layout_mode, aspect_ratio, caption_preset, caption_pos}` → returns a real **1080x1920 PNG** of the caption style and framing schematic. Used by the Studio preview pane; no video decode, safe to call on every slider change.

### 5.5. Collage Tool (separate from the clipper)
* `GET /api/collage/materials`: Scans `COLLAGE_ROOT` (default `JUPITER_MATERIALS`) and returns each folder with its videos (name, path, duration, size, fps, has_audio).
* `POST /api/collage/jobs`: Body `{mode, top_path, bottom_path, top_folder, bottom_folder, count, top_muted, bottom_muted, main_slot, captions, fps, split, randomize, include_wishlist}` → enqueues a collage job and renders in the background.
* `GET /api/collage/jobs` · `GET /api/collage/jobs/{id}` · `DELETE /api/collage/jobs/{id}`: Job list / detail / delete.
* `GET /api/collage/media/{filename}`: Streams a rendered collage (HTTP 206).
* `POST /api/collage/open-folder`: Opens `output/collage/` in Explorer.

### 5.6. Fixed Screen Overlay
* `GET /api/overlays`: Lists overlay images from `JUPITER_MATERIALS\PNG` + `assets/overlays`, plus the 1080x1920 canvas.
* `POST /api/upload-overlay`: `multipart/form-data` image → saved to `assets/overlays/`.
* `GET /api/overlay-media/{filename}`: Serves an overlay image for the Studio preview.
* Overlay settings are stored in `data/settings.json` under `overlay` (`enabled`, `image`, `cx`, `cy`, `width`, `rotation`, `opacity`) and applied to every finished clip and collage.

### 5.7. Meme Downloader
* `GET /api/downloader/targets`: Returns the material folders (name, path, video count), the default target, and whether `cookies.txt` is present.
* `POST /api/downloader/jobs`: Body `{pasted|urls, target, quality, mode (single|bulk), playlist_limit, reels_only}` → enqueues a download job.
* `GET /api/downloader/jobs` · `GET /api/downloader/jobs/{id}` · `DELETE /api/downloader/jobs/{id}`: Job list / detail / delete.
* `POST /api/downloader/cookies`: Upload a browser `cookies.txt` (needed for Instagram / private TikTok).
* `POST /api/downloader/open-folder?target=<folder>`: Opens the target folder in Explorer.

### 5.8. Voice & Dub
* `GET /api/dubbing/status`: VoiceStudio connection/install state + supported languages.
* `POST /api/dubbing/engine/start`: Starts the isolated VoiceStudio backend.
* `GET/POST /api/dubbing/voices` · `PUT/DELETE /api/dubbing/voices/{id}`: List / upload (3–20 s reference) / edit / delete saved voices.
* `GET /api/dubbing/voices/{id}/audio`: Plays the saved reference.
* `POST /api/dubbing/upload`: Upload a source video (preserved); returns its media info.
* `GET /api/dubbing/sources`: Existing Studio outputs offered as sources.
* `GET/POST /api/dubbing/jobs`: List / prepare a dubbing job (transcribe + optional translate → timed script).
* `GET /api/dubbing/jobs/{id}` · `GET/PUT /api/dubbing/jobs/{id}/script`: Job detail / read / save the timed script (revision-checked).
* `POST /api/dubbing/jobs/{id}/render|retry|cancel`: Generate the full dub / resume completed work / stop safely.
* `GET /api/dubbing/media/{filename}`: Streams a dubbing MP4/WAV export (validated against completed results).

### 5.9. Careful Captions (review before render)
* `GET /api/jobs/{id}/captions`: The exact lines that will be burned, per clip (409 until the job reaches `awaiting_review`).
* `PUT /api/jobs/{id}/captions`: Body `{revision, clips:[{index, lines:[{text}]}]}` → saves the wording (timings re-mapped server-side; 409 on a stale revision).
* `POST /api/jobs/{id}/approve`: Resume the paused job; renders the approved text. Cancel/discard still work while paused.

### 5.10. Overlay Video
* `POST /api/overlay-video/upload`: Multipart video upload → job (snapshots the current overlay preset; 8 GB cap).
* `POST /api/overlay-video`: Body `{path}` → job for a local file.
* `GET /api/overlay-video/jobs` · `GET /api/overlay-video/jobs/{id}` · `DELETE /api/overlay-video/jobs/{id}` · `POST /api/overlay-video/jobs/{id}/cancel`: List / detail / delete / cancel.
* `GET /api/overlay-video/media/{filename}`: Streams the finished video (exact copy when no overlay was active).

---

## 6. Directory Structure & Key Files

```
shorts_pipeline/
├── assets/
│   └── bgm/                     # Viral background music library (.mp3, .wav)
├── data/
│   ├── jobs.json                # Job history & real-time telemetry (Git-ignored)
│   ├── settings.json            # API keys & hardware parameters (Git-ignored)
│   └── settings.example.json    # Safe template for version control
├── fonts/                       # Embedded creator TrueType fonts (.ttf)
├── models/
│   └── blaze_face_short_range.tflite # MediaPipe lightweight face landmark model
├── output/                      # Rendered 1080x1920 MP4 Shorts (Git-ignored)
├── shorts_generator/
│   ├── bgm_manager.py           # Audio library scanner, upload & explorer bridge
│   ├── collage.py               # Split-screen builder: discovery, planning, FFmpeg render
│   ├── collage_jobs.py          # Persistent collage job store + background runner
│   ├── data_manager.py          # Thread-safe JSON state persistence
│   ├── highlights.py            # Transcript chunking, LLM viral scoring, boundary snapping, upload kits
│   ├── meme_downloader.py       # Stock the material folders from IG/TikTok/YT (yt-dlp) + job runner
│   ├── overlay.py               # Fixed screen overlay compositor (normalized placement, rotate/opacity)
│   ├── pipeline_runner.py       # Asynchronous worker thread coordinator
│   ├── presets.py               # Caption style presets (Classic/Hormozi/Minimal/Documentary)
│   ├── preview.py               # Server-side 1080x1920 caption/framing preview renderer
│   └── local/
│       ├── clipper.py           # Master clipping, staging & loudness execution loop
│       ├── downloader.py        # yt-dlp wrapper with 1080p local caching
│       ├── llm.py               # Provider router (DeepSeek / Gemini / OpenAI)
│       ├── reframe.py           # Scene-aware virtual camera: shot detection, TRACK/GENERAL layouts, sendcmd render
│       ├── mediapipe_cropper.py # Thin compatibility layer over reframe.py
│       ├── subtitles.py         # Semantic-chunked kinetic karaoke subtitle renderer
│       ├── transcriber.py       # faster-whisper CTranslate2 transcription (+ word-level JSON cache)
│       └── voiceover.py         # Edge-TTS synthesizer, concat filter & loudness normalisation
├── static/
│   └── index.html               # Dark glassmorphism web dashboard UI
├── tools/
│   └── make_compatible.py       # Bulk-convert footage to H.264/AAC (WhatsApp/editors)
├── tests/
│   ├── selftest_reframe.py      # Camera / tracker / scene / TRACK+WIDE render tests
│   ├── selftest_classifier.py   # Content-aware layout classifier tests
│   ├── selftest_collage.py      # Collage planning / build / mute tests
│   ├── selftest_downloader.py   # Meme downloader URL/target/job-store tests
│   ├── selftest_bgm.py          # BGM library + volume/start/fade mix tests
│   ├── selftest_overlay.py      # Overlay geometry + compositing tests
│   ├── selftest_clipper.py      # Full cut→reframe→captions→audio end-to-end test
│   └── selftest_captions_highlights.py # Caption, snapping, re-rank, loudness tests
├── Launch_Shorts_Studio.bat     # 1-click Windows desktop startup launcher
├── run_dashboard.py             # Uvicorn dashboard launcher & browser trigger
├── server.py                    # Unified FastAPI backend server
├── IMPROVEMENTS.md              # Posting-readiness review, changelog & virality roadmap
└── TECH_HANDOUT.md              # Technical architecture handout documentation
```

---

## 7. Performance Benchmarks

*System Configuration: Intel Core i7 / 16GB RAM / NVIDIA GeForce RTX 4050 Laptop GPU (6GB VRAM) / Windows 11.*

| Pipeline Stage | 10-Minute Source Video | 60-Minute Source Video | Processing Mode |
| :--- | :--- | :--- | :--- |
| **Ingestion (`yt-dlp`)** | $\approx 4\text{s}$ (Cached: 0.1s) | $\approx 25\text{s}$ (Cached: 0.1s) | Network Stream / Disk |
| **Transcription (`faster-whisper base`)** | $\approx 6.5\text{s}$ (CUDA FP16) | $\approx 38\text{s}$ (CUDA FP16) | Local GPU (RTX 4050) |
| **Highlight Discovery (DeepSeek 4.1 Flash)** | $\approx 16\text{s}$ | $\approx 32\text{s}$ (Multi-chunk + upload kit) | Cloud Inference API |
| **Shot Detection + Face Analysis (downscaled pass)** | $\approx 30\text{--}60\text{ FPS}$ | same (per clip) | Local CPU/GPU |
| **Scene-Aware Reframe (native `sendcmd` render)** | $\approx 4\text{--}8\text{s}$ per 30s Short | same | Local CPU (x264) |
| **Subtitle Burn & H.264 Video Encode** | $\approx 8\text{s}$ per 30s Short | same | Local CPU/GPU |
| **Hook Card, BGM, Concat & Loudnorm** | $\approx 2.5\text{s}$ | same | FFmpeg Normalized Concat |
| **Total Turnaround Time (1 Short)** | **$\approx 40$ Seconds** | **$\approx 80$ Seconds** | **100% Automated** |

> Timings are indicative; the reframe analysis pass is CPU-bound at ≤640 px and the render is a single x264 clip-encode per scene. Set `REFRAME_PRESET` / `REFRAME_CRF` (or swap in `h264_nvenc`) to trade speed for quality.

---

## 8. Operational Troubleshooting & Diagnostics

### 8.1. cuBLAS / CUDA DLL Missing (`cublas64_12.dll`)
* **Symptom:** `CRITICAL ERROR: Library cublas64_12.dll is not found or cannot be loaded`.
* **Fix:** The PyTorch CUDA wheels bundle the required runtime libraries inside `.venv\Lib\site-packages\nvidia\cublas\bin`. `shorts_generator/local/transcriber.py` automatically injects this directory into the OS DLL search path via `os.add_dll_directory()` upon startup.

### 8.2. Socket Connection Reset (`WinError 10054`)
* **Symptom:** `ConnectionResetError: [WinError 10054] An existing connection was forcibly closed by the remote host` in console logs.
* **Explanation:** This is standard browser behavior when a user scrubs through an HTML5 video player or switches preview clips before the previous segment finishes buffering. The ASGI server logs the broken pipe gracefully; the pipeline worker thread is unaffected.
* **Noise:** from 2.7.2 these are filtered out of `data/server.log` (they used to produce a full traceback per video seek and drown the useful lines).

### 8.3. LLM Connection Error 402 (Insufficient Funds)
* **Symptom:** `OpenCode Error 402: Insufficient Account Funds`.
* **Fix:** The OpenCode Go subscription ($10/mo) is restricted to their interactive CLI tool and does not include programmatic model inference credits. In **Settings & API Keys** (`⚙️`), switch provider to **Google Gemini Flash** for $0 free-tier access, or provide a direct API key from `platform.deepseek.com`.

### 8.4. Captions Lost Word-Level Timing After a Re-run
* **Symptom:** After a cached run, captions show whole sentences instead of the word-by-word karaoke highlight.
* **Explanation:** The original `.srt` cache does not store word timestamps. Version 2.3.0 writes an additional `output/<source>.words.json` sidecar that preserves them.
* **Fix:** Delete the affected `output\source_*.srt` files and re-run the job once; the new run writes both the `.srt` and the `.words.json`.

### 8.5. A Clip Is Blurry / Soft
* **Cause:** The reframe output is upscaled to the 1080-wide floor from a low-resolution source crop.
* **Fix:** Ensure the job downloads at 1080p (default since 2.3.0) and clear any cached 720p `output\source_*.mp4` so it re-downloads. Higher-resolution sources upscale less.

### 8.6. "The UI has my change but the output is the same"
* **Cause:** The FastAPI process imported the Python modules **once at startup**. `static/index.html` is re-read from disk on every page load, so the dashboard looks updated while the backend still runs the old code. This is exactly why a job could accept new fields and silently ignore them.
* **Detection:** `GET /api/system` now returns `code_stale: true` when the `.py` files changed after the server started, and the dashboard shows an amber **"Restart needed — updates pending"** pill in the top bar (it re-checks every 10s).
* **Fix:** Restart the dashboard (`Launch_Shorts_Studio.bat`). Applying backend changes always requires a restart; the UI alone does not.

### 8.7. The Server Disappears With No Error (`0xc0000409`)
* **Symptom:** the dashboard window closes / the server stops "randomly", with no Python traceback. Windows Event Viewer shows `Faulting application name: python.exe`, `Faulting module name: ucrtbase.dll`, `Exception code: 0xc0000409`.
* **Cause:** a **native C/C++ fast-fail** inside a compiled extension — MediaPipe/TFLite, OpenCV or CTranslate2. Running two heavy jobs at once (two collage runs, or a collage plus a clipping job) drives those native graphs from separate threads; they are not thread-safe and can corrupt the heap, which aborts the whole process.
* **Fix (2.7.1):**
  * `shorts_generator/concurrency.py` — one process-wide `HEAVY_LOCK`. The clipper and collage runners take it, so **only one native-heavy job runs at a time**; extra jobs show *"Queued - waiting for the current media job to finish…"*. (Network-only downloads do not take the lock.)
  * `reframe.py` — the MediaPipe BlazeFace graph is **created once and reused**, with every `detect()` call serialised by a lock, instead of building and closing a new native graph per clip.
  * `run_dashboard.py` — `faulthandler` (all threads) plus a stdout/stderr tee now write `data/crash.log` and `data/server.log`, so any future crash is captured on disk even if the console window closes.

### 8.8. A Job Is Stuck at Some Percentage Forever
* **Symptom:** the dashboard shows a job "processing" at, say, 27% and it never moves.
* **Cause:** the worker thread ran inside the previous server process and died with it (crash or restart). Jobs are persisted, but threads are not.
* **Fix (2.7.2):** on every startup the server now **marks any `processing`/`queued` job from the dead process as `failed` - "Interrupted…"**, so the UI never hangs on a ghost job. Just re-run it. (The log shows `[startup] marked N interrupted ... job(s) as failed`.)

### 8.9. `UnicodeDecodeError: 'charmap' codec` in a Worker
* **Symptom:** a collage/overlay job fails, or a stray traceback mentions `cp1254` / `charmap` while reading ffprobe/ffmpeg output.
* **Cause:** `subprocess(..., text=True)` decoded the child's output with the Windows **locale** codec, which chokes on UTF-8 bytes in media metadata (titles, tags).
* **Fix (2.7.2):** every captured subprocess call now passes `encoding="utf-8", errors="replace"`.

### 8.10. A Downloaded Clip Won't Upload to WhatsApp / Editors
* **Symptom:** Windows labels the file "MPEG 4 Movie", but WhatsApp (or CapCut/Premiere) refuses it.
* **Cause:** the **container** is MP4 but the **video codec is VP9** (or AV1). Instagram/TikTok serve VP9 DASH streams, and yt-dlp will merge them into an `.mp4`; `merge_output_format` only sets the container, never the codec. WhatsApp only accepts H.264 / H.265.
* **Fix (2.7.3):**
  * The Downloader now **prefers `avc1` (H.264) + `mp4a` (AAC)** in the format selector.
  * A **WhatsApp-safe** toggle (default on) re-encodes anything still non-H.264/AAC to `libx264 + aac`, `yuv420p`, `+faststart`.
  * Existing footage can be fixed in bulk: `python tools/make_compatible.py "C:\Users\Kaan\Desktop\JUPITER_MATERIALS\Memes"` (the whole materials root if no path is given).

### 8.11. "The Downloader Doesn't Work" — Nothing Downloaded
* **Symptom:** a download job fails instantly with *"Nothing downloaded"*, even for a link that worked before.
* **Cause:** yt-dlp keeps a **dedupe archive** (`data/meme_download_archive.txt`). Re-pasting a link you already fetched is skipped by design, which previously made the job report failure — even though the file may have been downloaded (or since deleted) earlier.
* **Fix (2.7.4):** a no-op download is now reported as **completed** — *"Nothing new - already downloaded (tick Force re-download to fetch again)."* — with a new **Force re-download** toggle in the Downloader that ignores the archive for that job. Genuine failures show yt-dlp's real error text instead of a generic message.

---

## 9. Version History
* **3.5.0** - **Careful captions review + Overlay Video tab + stale-UI/ghost-overlay fixes.**
  * **Careful captions**: optional `review_captions` gate pauses a job at `awaiting_review` with the exact caption lines stored per clip (`data/caption_reviews/`). Editing re-maps words onto the original intervals (unchanged words keep exact timing); `GET/PUT /api/jobs/{id}/captions` + `POST .../approve` resume straight to render (transcription skipped); revision-checked, cancel/discard supported.
  * **Overlay Video tab** (`overlay_video.py`): upload any video and get it back with only the overlay preset composited — no captions, no crop, no music, no loudness; audio stream-copied. With no active overlay the file is copied byte-for-byte. Jobs use the MediaQueue; uploads are git-ignored and cleaned with the job.
  * **Stale-UI fix**: `/` and `/static/*` now send `Cache-Control: no-cache, must-revalidate`, so one normal refresh always loads new controls (this was why new fields silently did nothing after a restart).
  * **Ghost-overlay fix**: an explicitly empty `overlays` list is authoritative; the legacy single slot can no longer resurrect deleted overlays.
  * Tests: 34 reliability (caption review pause/edit/approve/retry, overlay-video copy + disabled-spec handling), plus an overlay-ghost regression in the overlay selftest.
* **3.4.0** - **Caption position + manually written hook/banner.**
  * `caption_pos` (0..1) places the caption block anywhere vertically via `\an5\pos()` in the ASS engine — 0% top, 50% middle line, 100% bottom; the Studio slider (0–100%) drives it and the live preview follows. Legacy jobs without the field keep the exact lower-third placement.
  * Manual `headline_text` (on-screen sticker) and `hook_text` (spoken intro line) override the AI wording on every clip in the job; blank fields keep AI behaviour. The preview banner input is now the real banner field.
  * Direct clips default the caption slider to the middle line (phone-format sources) unless the operator already moved it.
  * API: new `CreateJobRequest`/`PreviewRequest` fields; job store and retry carry them. Tests: 29 reliability (new manual-override test), caption-position ASS assertions, direct clipper render with middle captions, UI check asserts the 50% default.
* **3.3.0** - **Voice & Dub tab (full-length dubbing).**
  * Saved cloned voices (3–20 s references, local `data/dubbing/voices/`), optional LLM translation, editable timed script, optional captions at native dimensions, optional Demucs background retention.
  * Speech runs locally through the official VoiceStudio backend in a separate pinned environment (`tools/setup_voice_studio.ps1`, `127.0.0.1:3900`, no TTS token charges); the tab can start it.
  * MediaQueue-integrated with explicit GPU hand-off (`release_whisper()` ↔ `voice_studio.unload()`); per-segment content-hash caching makes retries and edited scripts resume.
  * `dubbing_api.py` exposes `/api/dubbing/*`; completed exports land in `output/dubbing/` (MP4 + WAV) and appear in the Library with a FULL VIDEO DUB badge.
  * Storage: `data/dubbing/` is git-ignored; `atomic_write_text` now retries brief Windows sharing violations (`winerror` 5/32/33). Dubbing captions use native canvas sizes; `run_dashboard --restart` also checks dubbing jobs (404-tolerant for older builds).
  * 18 new dubbing regression tests (real media assembly, isolated stores, mocked TTS, no paid APIs); dubbing test runner fixed to add the repo root to `sys.path`.
* **3.2.0** - **Direct clip mode for already-cut sources.**
  * New Create-tab toggle **Direct clip — my file is already cut (no AI picks, no crop)** and `direct_clip` job field.
  * The whole file becomes one short: highlight ranking/dedupe/snapping are skipped; the LLM only writes the hook + posting kit (best effort, no API dependency).
  * `reframe.fit_vertical` fits the entire frame without MediaPipe/shot detection/camera; captions, BGM, hook card, loudness, overlays and sidecars are unchanged.
  * Retries copy the flag; existing jobs default to `false` and behave exactly as before. Regression coverage added (28 tests + a direct-mode clipper self-test that proves no face analysis runs).
* **3.1.0** - **HyperFrames engine switch.**
  * **HyperFrames tab** (`motion_studio.py`, `static/motion-tab.js`): the Motion tab now drives HeyGen HyperFrames (config in `data/motion_config.json`, coordinator port 8762, native Studio preview port 8763). Uses `/api/motion/status`, `/api/motion/start` and `/api/motion/import`. The native timeline and local Codex direction panel share `composition/index.html`. The workspace header's **Export to Library** action renders a snapshot, persists completion, then imports the MP4 and Steam posting kit. `data/motion_jobs.json` is runtime state and git-ignored. Remotion is retained only as an archive of prior output.
* **3.0.0** - **Studio reliability + Motion Studio release.**
  * **Motion Studio tab** (`motion_studio.py`, `static/motion-tab.js`): drives a local Remotion CLI project (config in `data/motion_config.json`, default port 8761) via `/api/motion/status`, `/api/motion/start` and `/api/motion/import`, importing finished clips straight into the library.
  * **Storage layer** (`shorts_generator/storage.py`): atomic, temp-file JSON writes with stat-invalidated read snapshots, so a crash mid-write can no longer corrupt `jobs.json` / settings.
  * **Analysis cache** (`shorts_generator/analysis_cache.py`): reuses completed highlight analysis when the transcript, model and prompts match - duplicate sources and re-runs no longer pay for the LLM twice.
  * **MediaQueue** (`concurrency.py`): one FIFO worker for native media work with cooperative **cancellation**, instead of one waiting thread per job.
  * **UI refactor**: `static/index.html` slimmed down; behaviour moved to `static/app.js`, `static/studio.js`, `static/studio.css`, `static/motion-tab.js`.
  * Transcription cache reworked around a content identity, with regression coverage (`tests/test_studio_reliability.py`, 26 tests) plus a Node UI check (`tests/test_studio_ui.cjs`).
  * Added `python-multipart` and `pydantic` to `requirements-local.txt` for multipart uploads.
* **2.9.1** - Overlay UI fix: each overlay row has its own image picker; the upload control moved to the Overlays card header; `+ Add overlay` picks an image that isn't already used.
* **2.9.0** - **Multiple fixed overlays** (e.g. a game logo *and* a viral sticker): the Overlay tab is now a list with add / remove / enable / edit per item, all previewed stacked and chained in a single render pass. **Fixed a real overlay bug**: `rotate=…:ow=rotw(iw):oh=roth(ih)` passed the *image width* as the rotation angle (the helpers take an angle), producing a swapped, cropped canvas — the logo looked fine in the preview but was sliced in the render. The rotated canvas is now computed in Python and passed as explicit `ow`/`oh`. Existing single-overlay settings are auto-migrated to the list.
* **2.8.0** — **Background-music controls in the Create tab**: a volume slider (default 7%), a **Starts at** offset (bounded by the track's real duration) so the music opens on a phrase instead of a hard cut, an automatic fade in/out applied *after* the loop so it never pops, and an **in-UI preview player** that seeks to the chosen start at the chosen volume. `/api/bgm-tracks` now returns durations and `/api/bgm-media/*` streams a track (HTTP 206) for the preview.
* **2.7.4** — Downloader fix: a link that yt-dlp skips via its dedupe archive is no longer reported as a failure — it completes with *"Nothing new - already downloaded"*, and a new **Force re-download** toggle ignores the archive. Genuine failures now surface yt-dlp's real error text. Also skips counting files that don't exist on disk.
* **2.7.3** — **WhatsApp/editor compatibility**: the Downloader now prefers H.264 (`avc1`) + AAC at the source and, with the new *WhatsApp-safe* toggle (default on), re-encodes anything still VP9/AV1 to `libx264 + aac / yuv420p / +faststart`. Adds `tools/make_compatible.py` to fix existing footage in bulk (52 Instagram clips converted).
* **2.7.2** — Robustness pass after the crash: jobs left running by a dead process are now marked *Interrupted* on startup (no more ghost jobs stuck at a percentage); the harmless `WinError 10054` seek tracebacks are filtered out of `data/server.log`; and every captured subprocess call uses `encoding="utf-8", errors="replace"` (fixes `UnicodeDecodeError: 'charmap' codec` when ffprobe/ffmpeg returns non-ASCII media metadata).
* **2.7.1** — **Fix random server crashes** (`0xc0000409` native fast-fail in `ucrtbase.dll`): added a process-wide heavy-job lock so the clipper and collage never run native (MediaPipe/OpenCV/CTranslate2) work concurrently, made the MediaPipe detector shared + lock-serialised instead of per-clip, and added `faulthandler` + `data/server.log` / `data/crash.log` capture.
* **2.7.0** — **Meme Downloader** tab: paste IG / TikTok / YouTube Shorts links (or a whole profile in bulk mode) and pull full-quality MP4s straight into the material folders, with a target picker, quality cap, duplicate archive, browser UA, per-link error isolation and optional `cookies.txt` upload for Instagram. New `/api/downloader/*` endpoints. Also fixed `GET /api/overlay-media/*` (500 from a dict/str mix-up) so the overlay preview image loads.
* **2.6.0** — **Fixed screen overlay**: composite an image (e.g. a cockroach PNG) onto the finished frame *after* reframing, so it stays perfectly still on the glass while the video pans/zooms. Normalized placement (resolution-proof), size/rotation/opacity sliders, click-to-place WYSIWYG preview, image picker + upload. Applied to every new clip and collage; new `/api/overlays`, `/api/upload-overlay`, `/api/overlay-media/*` endpoints. Overlay tab added.
* **2.5.2** — Stale-process guard: `/api/system` reports `code_stale` (backend `.py` files changed after startup) and the dashboard shows a **"Restart needed"** pill, so a UI-only refresh can never masquerade as an applied backend change.
* **2.5.1** — Collage tool: adjustable **top/bottom split** slider with live preview (default 50/50, e.g. 65/35 to give the meme more room), and **randomized background start** (`randomize`, default bottom) so each collage samples a different slice of the gameplay. Default length source is now the top (meme), giving exact meme-length collages.
* **2.5.0** — New **Collage tool** (separate sidebar tab, separate job store): stacks two sources into a 9:16 60 fps split-screen, per-side mute, optional captions, automatic black-bar trimming, and a finite-length rule (main side defines the duration, the other side loops). Random-batch sourcing from `JUPITER_MATERIALS` folders with an optional Wishlist pool. New `/api/collage/*` endpoints. Main clipper untouched.
* **2.4.1** — Caption style presets (Classic / Hormozi / Minimal / Documentary) wired through `/api/presets`, the job pipeline and the Studio UI; all presets currently resolve to the proven Classic style (`presets.py`) ready to be differentiated. Library now hides clips whose files were deleted (no more 404s).
* **2.4.0** — Local content-aware scene classifier (TRACK / GENERAL / WIDE) so graphics, animation, screen-share and action footage keep the whole frame instead of being cropped to a stray face; corner-face guard. New corporate Studio UI with a live server-rendered 1080x1920 preview, full caption/framing customisation persisted to the job, and new `/api/fonts` + `/api/preview-caption` endpoints. Caption colour/size now configurable end-to-end.
* **2.3.0** — Scene-aware virtual-camera reframe engine (`reframe.py`): shot detection, sticky speaker tracking, TRACK/GENERAL layouts, beat-synced punch-ins, native `sendcmd` render. Semantic karaoke captions. Sentence-boundary highlight snapping and heuristic re-ranking. Automatic upload kits (title/description/hashtags). Social loudness normalisation (−14 LUFS). 1080p ingestion. Word-level transcript JSON cache. Fixed `shutil` crash in `clipper.py`.
* **2.2.0** — Technical architecture handout; EMA-based MediaPipe centroid cropper.

---

*Handout maintained by Autonomous Shorts Studio Engineering. For repository updates and source code, visit your private GitHub repository.*
