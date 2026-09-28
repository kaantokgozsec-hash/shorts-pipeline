# Shorts Pipeline — Posting-Readiness Review & Upgrade Plan

_Reviewed against the code on disk (not just the handout). Engine version 2.4.0._

This document does three things:

1. Diagnoses **why the current clips glitch** (the real root causes).
2. Lists **what was already fixed in this pass** (code changes, file by file).
3. Gives a **prioritised roadmap** for the remaining virality/polish work.

---

## 1. Why the clips looked broken

The old reframe stage (`local/mediapipe_cropper.py`) was a single per-frame
**Exponential Moving Average (EMA)** over BlazeFace boxes. Every symptom you
described traces back to that design:

| Symptom you saw | Root cause |
|---|---|
| **Snapping / jumpy reframes** | The EMA lags behind reality. On every camera **cut** the face "teleports", so the EMA slowly pans across the whole frame chasing it. There was no scene-cut awareness at all. |
| **Wobbly / "autozoom" feeling** | Box centres jitter frame-to-frame; the EMA chases the noise. Combined with integer crop offsets on a 405 px crop upscaled 2.7× to 1080 px, every 1 px move becomes a ~3 px visible step. |
| **One face flickering to another** | Largest-bbox-wins, recomputed every frame. Two people = the frame ping-pongs between them with no hysteresis. |
| **Animation / gameplay / slides look wrong** | There is no face. The fallback was `0.2*center + 0.8*current`, which just drifts a random 9:16 slice across the action. The pipeline had **no concept of "this shot has no subject"**. |
| **Soft / blurry output** | Source downloaded at **720p** → crop 405×720 → upscaled to 1080×1920. Every clip was upscaled ~2.7×, then re-encoded up to 4 times (cut → crop → captions → concat). |
| **Captions too small** | ASS `PlayResY: 1920` with `font_size: 64` = 64 px glyphs on a 1920 px frame. Viral captions are ~90–120 px. |
| **Only 3-word caption blocks** | Fixed `chunk_size = 3` ignored punctuation, so lines broke mid-phrase and orphan words dangled. |
| **Word timings lost on re-runs** | The transcript cache was `.srt` only, which has **no word-level timestamps**. Any cached run silently degraded to whole-segment captions. |
| **`NameError: shutil`** | `clipper.py` used `shutil.copy2` but only imported `shutil` inside *another* function. Any job with voiceover off (or a failed TTS call) **crashed the clip**. |

> Everything above was verified by reading the actual source, e.g.
> `mediapipe_cropper.py` L109–147 (EMA + center drift) and `clipper.py`
> L128/L130 (`shutil` with no module import).

---

## 2. What was fixed in this pass

The reframe stage was re-architected around how the top open-source clippers
work (studied **mutonby/openshorts**, 5.8k★, plus PySceneDetect and the 1€
filter literature).

### 2.1 New file: `shorts_generator/local/reframe.py` (the core fix)

- **Shot detection** — per-frame HSV histograms → scene boundaries with a
  minimum scene length, so every shot is framed independently.
- **Scene-aware virtual camera** (`SmoothedCameraman`) — the window is *still*
  inside a safe zone, then **pans at a constant, human speed**, and **snaps
  instantly on every scene cut**. No EMA, no lag, no drift.
- **Sticky speaker tracker** (`SpeakerTracker`) — distance-based track IDs,
  score decay, a **3× stickiness bonus** and a **30-frame switch cooldown**, so
  two faces can't steal the frame from each other.
- **Outlier rejection** — a large target jump must repeat for N frames before
  the camera commits (kills one-frame false detections without slowing real
  motion).
- **`GENERAL` layout for subject-less shots** — animations, slides, gameplay and
  screen recordings get a **blurred-background fit** instead of a random crop.
  This is the single biggest visual upgrade for non-talking-head source.
- **Beat-synced punch-ins** — small (1.10×) deliberate zoom pushes on loud
  audio beats for the "edited" feel, with an asymmetric fast-in / hold /
  slow-out curve. Never a continuous auto-zoom.
- **One native FFmpeg render** — the camera path is written as `sendcmd` crop
  commands and FFmpeg decodes → crops → scales (Lanczos) → encodes **once**.
  No more lossy OpenCV `mp4v` intermediate.
- **1080-wide delivery floor** — output is always ≥1080 px wide.
- **Defensive fallback** — any analysis/render failure falls back to a stable
  centred crop, so a job never dies.

### 2.2 `local/mediapipe_cropper.py`

Now a thin compatibility layer over `reframe.py`; keeps `cut_subclip` and
`crop_vertical_mediapipe`. The old "smoothing factor" slider now tunes the
**camera safe zone** instead of an EMA alpha.

### 2.3 `local/clipper.py`

- **Fixed the `shutil` crash** (voiceover-off jobs no longer die).
- **Fixed a same-file read/write** bug in the new staging path.
- Added **social loudness normalization** to **−14 LUFS / −1.5 dBTP** (video
  stream-copied, audio re-encoded) so clips aren't turned down by TikTok/Shorts.
- Cleaner staged pipeline with `faststart` everywhere.

### 2.4 `local/subtitles.py`

- **Semantic chunking** — breaks on punctuation, a character budget and a max
  on-screen duration (no more fixed 3-word lines).
- **One-word-at-a-time karaoke** with a 90%→108% pop over 110 ms.
- **Correct caption size** (72 px default on a native 1080×1920 canvas, 4-word / 1-line blocks, lower third).
- **Pop-in headline banner** with proper safe-zone margins.

### 2.5 `highlights.py` (virality)

- **Sentence-boundary snapping** — clips are grown back/forward to start and
  end on complete sentences, so exports never open on "and then I" or stop
  mid-payoff.
- **Stronger retention prompt** — explicit open / tension / payoff structure,
  numbers & stakes preference, and a ban on mid-sentence starts.
- **Heuristic re-ranking** — cheap virality signals (hook keywords, digits,
  question hooks, duration sanity) adjust the model's scores.
- **Automatic upload kit** — a second LLM call writes a ≤60-char **title**,
  **description** and **hashtags** for each selected clip.

### 2.6 `pipeline_runner.py`

- Generates the upload kit for the top N clips (best-effort).
- Writes **`<clip>.upload.txt`** and **`<clip>.upload.json`** sidecars next to
  every rendered short.
- Downloads source at **1080p** instead of 720p.

### 2.7 `local/transcriber.py`

- Added a **`.words.json` sidecar** cache that preserves **word-level
  timestamps**, so cached re-runs keep karaoke captions instead of degrading.

### 2.8 `local/voiceover.py`

- Added `normalize_loudness()` (−14 LUFS, video copied).

### 2.9 Tests

- `tests/selftest_reframe.py` — camera, tracker, scene detection, zoom/boxes,
  and **end-to-end TRACK + GENERAL renders**.
- `tests/selftest_captions_highlights.py` — chunking, ASS output, boundary
  snapping, re-ranking, loudness.

Run them with:

```powershell
$env:PATH = "C:\Users\Kaan\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-9.0.2-full_build\bin;" + $env:PATH
.\.venv\Scripts\python.exe tests\selftest_reframe.py
.\.venv\Scripts\python.exe tests\selftest_captions_highlights.py
```

> **To regenerate word-level captions for already-cached sources**, delete
> `output\source_*.srt` (or just the ones you care about) and re-run. New runs
> write both the `.srt` and the `.words.json` automatically.

### 2.10 Tunable knobs (env vars, no code edits needed)

`REFRAME_ANALYSIS_WIDTH`, `REFRAME_DELIVERY_WIDTH`, `REFRAME_DETECT_STRIDE`,
`REFRAME_SCENE_RESET`, `REFRAME_SAFE_ZONE`, `REFRAME_SLOW_PAN`,
`REFRAME_FAST_PAN`, `REFRAME_JUMP_CONFIRM`, `REFRAME_MATCH_DIST`,
`REFRAME_SWITCH_COOLDOWN`, `REFRAME_SCENE_THRESHOLD`, `REFRAME_SCENE_MIN`,
`REFRAME_GENERAL_HEIGHT`, `REFRAME_BLUR_SIGMA`, `REFRAME_PUNCH_IN`,
`REFRAME_PUNCH_ZOOM`, `REFRAME_PUNCH_GAP`, `REFRAME_PUNCH_PROMINENCE`,
`REFRAME_CRF`, `REFRAME_PRESET`.

---

## 2b. Second pass — content-aware framing + Studio UI (v2.4.0)

### The problem it fixes
In a military documentary, talking-head shots tracked fine, but as soon as the
edit cut to **combat footage** or a **3D animation of an ATGM**, the crop went
to the side of the frame. Two things caused it:

1. The classifier was binary — "a face was visible → crop to it". BlazeFace
   happily detects faces **inside** combat footage, so the crop chased a
   soldier instead of showing the action.
2. A **presenter thumbnail in the corner** of an explainer is a perfectly
   stable face, so a naive tracker locked onto it and cropped the graphic away.

### What changed
`reframe.py` now classifies **every shot** from local evidence only (no cloud,
no frame uploads):

| Signal | How it is measured |
|---|---|
| Face presence / stability / size | MediaPipe BlazeFace boxes: ratio of sampled frames with a face, median box area, std-dev of the face centre |
| Motion | mean frame-to-frame difference on a 160 px copy |
| Graphics vs natural | Canny edge density, compared to the clip's own median (vector graphics/UI have crisp high-contrast edges) |
| Shot length | scene boundaries — a sub-1.3s cut is a montage insert |

Decision:

* **TRACK** — one large, steady, near-centre face → face-tracked crop.
* **GENERAL** — two+ steady faces (panel) → blurred bed, side-cropped.
* **WIDE** — everything else (graphics/animation/screen/crowds/action/short
  inserts) → **whole frame** over a blurred bed, so nothing is cropped away.
* **Corner-face guard** — a stable face in the corner of a graphic is ignored;
  the graphic is the subject.

The operator can override this per job with the new **Framing mode** control, so
a documentary that the auto-pass still misreads can be forced to `Fit whole
frame` in one click.

### Studio UI (corporate rebuild)
* Clean four-view studio (Create / Library / Settings / Guide), neutral dark
  enterprise palette, no neon "vibe" styling.
* **Live preview**: `POST /api/preview-caption` renders a real **1080×1920**
  still with the actual caption engine plus a schematic of the chosen framing
  mode and the Shorts safe zones. Every control updates it.
* Full output control that is **persisted to the job**: framing mode, camera
  stability, punch-ins, caption font, base/highlight colour, caption size, hook
  narrator, BGM.
* Library cards now surface the **ready-to-post title, description and
  hashtags** from the upload kit.

### Safety
* The preview renderer is Pillow-only — no video decode, no shell, no network.
* Job input is validated by Pydantic; colour/size values are clamped; unknown
  framing modes fall back to `auto`.
* All new code paths are wrapped so a classifier or render failure degrades to
  a stable centre crop rather than failing the job.

---

## 3. Remaining roadmap (ideas, prioritised)

### Tier 1 — high impact, low/medium effort

1. **SPLIT (two-speaker) layout.** Detect scenes with exactly two stable faces
   and stack them top/bottom with captions on the seam. This is the single most
   impressive visual upgrade for podcasts/interviews and is why OpenShorts'
   demo looks premium. _(Est. 1 focused session; reuse the scene classifier.)_
2. **Silence / filler trimming inside clips.** Jump-cut the "um / uh / long
   pause" dead air (with a subtle zoom to hide the cut). Raises retention
   noticeably. `auto-editor` uses the same approach.
3. **Filler-word + emphasis caption styling.** Auto-highlight numbers, `$`,
   `%`, and "you" in a second colour; bold the first word of each block.
4. **Emphasis SFX.** One whoosh/impact on the hook and on each punch-in. Cheap,
   big perceived-production bump.
5. **B-roll / meme stinger overlays.** Trigger a short overlay image/GIF on
   keywords ("money", "AI", "gym"...). Asset-driven, no ML.
6. **Progress bar** at the top/bottom of every clip (a known retention trick).

### Tier 2 — polish / quality

7. **Single-pass render** — move captions into the same FFmpeg filtergraph as
   the reframe to remove 1–2 encodes (further sharpness + speed).
8. **NVENC encode path** — the project has an RTX 4050; use `h264_nvenc` for
   the reframe/caption encodes (2–4× faster than `veryfast` x264).
9. **Two-pass `loudnorm`** for exact LUFS instead of one-pass estimate.
10. **Face-based thumbnail/cover export** — pick the highest-scoring frame
    where the face is large + eyes open, export a 1080×1920 JPEG for the
    YouTube folder/gallery card.
11. **Blurred-background "podcast" title card** and a venue/guest lower-third.
12. **Auto vertical pass-through detection** (already handled) + **square/4:5**
    delivery presets.

### Tier 3 — virality system

13. **Clip self-scoring with a second model pass.** Ask the LLM to critique
    each selected clip (does it open with a hook? does it pay off?) and drop
    the weak ones before rendering — saves GPU time and lifts average quality.
14. **Retention-curve heuristics** — penalise clips whose longest silent gap is
    > 2 s and whose hook word appears after 3 s.
15. **Trending-sound pairing** — output the recommended "Add Sound" search term
    per clip in the upload kit; for pre-mixed BGM, auto-match beat BPM.
16. **Multi-clip batch across many URLs** with a single dedupe pool so the
    weekly content calendar is one command.
17. **Direct upload integration** — the `upload-post` API used by OpenShorts
    (10 free uploads/month) could publish straight from the dashboard.

### Tier 4 — platform/infra (from the 5.8k★ reference)

18. **MCP server** so agents can call `process_video` / `publish_clip`.
19. **Webhook on job completion** (`POST` to n8n/Zapier instead of polling).
20. **MOTION fallback** for GENERAL scenes — OpenCV frame-difference saliency
    to centre on the moving person when no face is detected (replaces the
    blurred bed for some shots). Optional YOLOv8-nano person fallback is the
    heavier version (`ultralytics`).

---

## 4. Quick wins to try right now

- Re-run one of your existing long videos and compare the new output to
  `output\job_1790330767_e400_short_01.mp4`. The reframe, captions and loudness
  all changed.
- Open the new `.upload.txt` sidecar and paste the title/description straight
  into YouTube.
- For a podcast/interview clip, note which shots fall to the blurred-background
  layout — if too many do, lower `REFRAME_DETECT_STRIDE` to `2` (more frequent
  face detection) or relax `REFRAME_SCENE_THRESHOLD`.
- If the camera feels too still, raise `REFRAME_SAFE_ZONE`; if it drifts too
  much, lower it.
