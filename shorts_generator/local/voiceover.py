"""AI Voiceover Hook & Viral Background Audio Engine.

Features:
1. Fast, hyped AI Narrator Hook using Edge TTS with speed scaling (+25% rate) for instant dopamine retention.
2. 2-Second Viral Hook Pre-Roll: Displays a dramatic zoom intro card with headline sticker and hyped voiceover BEFORE cutting cleanly into the video (zero audio clash, zero mouth mismatch).
3. Subtle Background Music (BGM): Seamlessly layers trending ambient tracks (Snowfall / Lo-Fi) at -24dB under dialogue.
"""

import asyncio
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Optional

DEFAULT_VOICE = "en-US-AndrewMultilingualNeural"  # Hyped, fast, modern TikTok narrator
DEFAULT_RATE = "+40%"                              # Accelerated delivery (+40%) for instant hook retention
DEFAULT_PITCH = "+0Hz"

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
BGM_DIR = PROJECT_ROOT / "assets" / "bgm"
FONTS_DIR = PROJECT_ROOT / "fonts"


def get_ffmpeg_path() -> str:
    candidate = shutil.which("ffmpeg")
    if candidate:
        return candidate
    return r"C:\Users\Kaan\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-9.0.2-full_build\bin\ffmpeg.exe"


def get_ffprobe_path() -> str:
    candidate = shutil.which("ffprobe")
    if candidate:
        return candidate
    return r"C:\Users\Kaan\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-9.0.2-full_build\bin\ffprobe.exe"


def _get_font_file() -> str:
    """Return absolute path to preferred bold font formatted for FFmpeg."""
    bold_candidates = [
        FONTS_DIR / "TheBoldFont.ttf",
        FONTS_DIR / "Anton-Regular.ttf",
        FONTS_DIR / "BebasNeue-Regular.ttf",
    ]
    for c in bold_candidates:
        if c.exists():
            return str(c.resolve()).replace("\\", "/").replace(":", r"\:")
    return ""


def _sanitize_for_drawtext(text: str) -> str:
    """Remove emojis and special characters that cause FFmpeg drawtext issues."""
    # Keep alphanumeric, spaces, and basic punctuation
    clean = re.sub(r"[^\w\s\-\?\!\.]", "", text, flags=re.UNICODE)
    clean = clean.replace(":", " -").replace("'", "").replace('"', "").strip()
    return clean.upper()


async def _synthesize_async(text: str, out_path: str, voice: str, rate: str, pitch: str):
    import edge_tts
    clean_text = text.strip()
    if not clean_text.endswith("!") and not clean_text.endswith("?"):
        clean_text += "!"
    communicate = edge_tts.Communicate(clean_text, voice, rate=rate, pitch=pitch)
    await communicate.save(out_path)


def synthesize_voiceover(
    text: str,
    out_path: str,
    voice: str = DEFAULT_VOICE,
    rate: str = DEFAULT_RATE,
    pitch: str = DEFAULT_PITCH,
) -> str:
    """Generate audio file from hook text with fast, hyped delivery."""
    asyncio.run(_synthesize_async(text, out_path, voice, rate, pitch))
    return out_path


def get_media_duration(file_path: str) -> float:
    """Return duration of media file in seconds."""
    ffprobe = get_ffprobe_path()
    cmd = [
        ffprobe, "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        file_path,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True,
                         encoding="utf-8", errors="replace")
    return float(res.stdout.strip())


def create_hook_intro_card(
    video_path: str,
    hook_text: str,
    headline: str,
    out_intro_path: str,
    voice: str = DEFAULT_VOICE,
    rate: str = DEFAULT_RATE,
) -> Optional[str]:
    """Generates a fast 1.2-2.2 second visual hook intro card with hyped voiceover.
    
    Extracts first frame of the video, applies subtle cinematic zoom with dark vignette,
    draws high-contrast headline sticker, and plays the hyped voiceover.
    """
    if not hook_text or not hook_text.strip():
        return None

    ffmpeg = get_ffmpeg_path()
    first_frame = out_intro_path + ".frame.jpg"
    hook_audio = out_intro_path + ".hook.mp3"

    try:
        # Step A: Extract first frame
        cmd_frame = [
            ffmpeg, "-y", "-loglevel", "error",
            "-i", video_path,
            "-vframes", "1",
            first_frame,
        ]
        subprocess.run(cmd_frame, check=True)

        # Step B: Synthesize fast hyped voiceover (+40% speed)
        synthesize_voiceover(hook_text, hook_audio, voice=voice, rate=rate)
        audio_dur = get_media_duration(hook_audio)
        intro_dur = max(1.4, min(2.8, audio_dur + 0.10))

        # Step C: Render dramatic zoomed intro card with bold headline
        raw_headline = headline if (headline and headline.strip()) else hook_text
        clean_headline = _sanitize_for_drawtext(raw_headline)
        if len(clean_headline) > 34:
            clean_headline = clean_headline[:34] + "..."

        font_file = _get_font_file()
        font_opt = f"fontfile='{font_file}':" if font_file else "font='Arial':"

        vf = (
            f"scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
            f"zoompan=z='min(zoom+0.0018,1.08)':d={int(intro_dur*30)}:s=1080x1920:fps=30,"
            f"eq=brightness=-0.08:contrast=1.15,"
            f"drawbox=y=ih*0.35:color=black@0.82:width=iw:height=220:t=fill,"
            f"drawtext={font_opt}text='WAIT FOR IT':fontsize=36:fontcolor=white:x=(w-text_w)/2:y=h*0.37:bordercolor=black:borderw=3,"
            f"drawtext={font_opt}text='{clean_headline}':fontsize=52:fontcolor=yellow:x=(w-text_w)/2:y=h*0.41:bordercolor=black:borderw=4"
        )

        cmd_intro = [
            ffmpeg, "-y", "-loglevel", "error",
            "-loop", "1", "-t", f"{intro_dur:.2f}",
            "-i", first_frame,
            "-i", hook_audio,
            "-vf", vf,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-r", "30",
            "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k",
            "-shortest",
            out_intro_path,
        ]
        subprocess.run(cmd_intro, check=True)
        return out_intro_path
    except Exception as e:
        print(f"[voiceover] Warning: Hook intro generation failed: {e}", flush=True)
        return None
    finally:
        for p in (first_frame, hook_audio):
            if os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass


def prepend_hook_to_video(
    intro_path: str,
    main_video_path: str,
    out_path: str,
) -> str:
    """Concatenate 2-second hook intro card directly before the main short with flawless 0ms sync."""
    ffmpeg = get_ffmpeg_path()
    try:
        filter_complex = (
            "[0:v:0]scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30[v0];"
            "[1:v:0]scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30[v1];"
            "[0:a:0]aformat=sample_rates=48000:channel_layouts=stereo[a0];"
            "[1:a:0]aformat=sample_rates=48000:channel_layouts=stereo[a1];"
            "[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]"
        )
        cmd = [
            ffmpeg, "-y", "-loglevel", "error",
            "-i", intro_path,
            "-i", main_video_path,
            "-filter_complex", filter_complex,
            "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k",
            out_path,
        ]
        subprocess.run(cmd, check=True)
        return out_path
    except Exception as e:
        print(f"[voiceover] Prepend failed ({e}), using main video", flush=True)
        if main_video_path != out_path:
            shutil.copy2(main_video_path, out_path)
        return out_path


def normalize_loudness(
    video_path: str,
    out_path: str,
    target_lufs: float = -14.0,
    true_peak: float = -1.5,
) -> str:
    """Normalise programme loudness for social platforms (video stream-copied).

    TikTok / Reels / Shorts normalise playback to roughly -14 LUFS. Delivering a
    clip that already sits there means it is not turned down (or boosted into
    clipping) by the platform, so it sounds as loud as the competition.
    """
    ffmpeg = get_ffmpeg_path()
    loud = f"loudnorm=I={target_lufs}:TP={true_peak}:LRA=11:print_format=summary"
    cmd = [
        ffmpeg, "-y", "-loglevel", "error",
        "-i", video_path,
        "-af", loud,
        "-c:v", "copy",
        "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k",
        "-movflags", "+faststart",
        out_path,
    ]
    subprocess.run(cmd, check=True)
    return out_path


def mix_background_music(
    video_path: str,
    out_path: str,
    bgm_type: str = "snowfall_ambient",
    volume: float = 0.07,
    start: float = 0.0,
    fade: float = 0.6,
) -> str:
    """Layers background music under the video.

    ``volume`` is a linear gain (0.07 = -23 dB, the subtle default).
    ``start``  seeks into the track first, so the music can open on a phrase
    instead of a hard cut (and loop from that point).
    ``fade``   applies a short fade-in/out so the track never pops.
    """
    # If user selected none/no audio, skip mixing
    if not bgm_type or bgm_type.strip().lower() in ("none", "off", "no"):
        if video_path != out_path:
            shutil.copy2(video_path, out_path)
        return out_path

    ffmpeg = get_ffmpeg_path()

    # Find requested BGM file in assets/bgm
    clean_type = bgm_type.strip()
    bgm_file = None
    potential_files = [
        BGM_DIR / clean_type,
        BGM_DIR / f"{clean_type}.mp3",
        BGM_DIR / f"{clean_type}.wav",
        BGM_DIR / f"{clean_type}.m4a",
    ]
    for pf in potential_files:
        if pf.exists() and pf.is_file():
            bgm_file = pf
            break

    if not bgm_file:
        for f in BGM_DIR.iterdir():
            if f.is_file() and f.stem.lower() == clean_type.lower():
                bgm_file = f
                break

    if not bgm_file:
        candidates = [f for f in BGM_DIR.iterdir() if f.is_file() and f.suffix.lower() in (".mp3", ".wav", ".m4a")]
        if candidates:
            bgm_file = candidates[0]
        else:
            if video_path != out_path:
                shutil.copy2(video_path, out_path)
            return out_path

    try:
        vol = max(0.0, min(2.0, float(volume)))
        seek = max(0.0, float(start or 0.0))
        fade = max(0.0, min(3.0, float(fade or 0.0)))

        # Fade AFTER the loop, otherwise the fade would repeat every loop.
        stages = [f"volume={vol:.4f}", "aloop=loop=-1:size=2e+09"]
        if fade > 0.05:
            stages.append(f"afade=t=in:st=0:d={fade:.3f}")
            try:
                dur = get_media_duration(video_path)
            except Exception:
                dur = 0.0
            if dur > fade * 2:
                stages.append(f"afade=t=out:st={max(0.0, dur - fade):.3f}:d={fade:.3f}")

        filter_str = (
            f"[1:a]{','.join(stages)}[bgm];"
            f"[0:a][bgm]amix=inputs=2:duration=first:dropout_transition=0[aout]"
        )

        cmd = [
            ffmpeg, "-y", "-loglevel", "error",
            "-i", video_path,
        ]
        if seek > 0.05:
            cmd += ["-ss", f"{seek:.3f}"]
        cmd += [
            "-i", str(bgm_file),
            "-filter_complex", filter_str,
            "-map", "0:v:0",
            "-map", "[aout]",
            "-c:v", "copy",
            "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k",
            "-shortest",
            out_path,
        ]
        subprocess.run(cmd, check=True)
        return out_path
    except Exception as e:
        print(f"[voiceover] Warning: BGM mixing failed ({e}), keeping original audio.", flush=True)
        if video_path != out_path:
            shutil.copy2(video_path, out_path)
        return out_path
