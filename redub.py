#!/usr/bin/env python3
"""
redub.py -- Dubstitute's core CLI pipeline: redub a YouTube video's audio
using its own captions and a text-to-speech voice, so an accent-heavy
original becomes easier to follow.

FOR PERSONAL USE: this downloads a copyrighted video and produces a
modified copy of it. Use it for videos you personally want to understand,
keep the output for yourself, and don't redistribute or re-upload it.
See README.md for the full explanation.

Usage:
    python3 redub.py "https://www.youtube.com/watch?v=XXXXXXXX" -o out.mp4
    python3 redub.py URL --tts openai --voice onyx        # needs OPENAI_API_KEY
    python3 redub.py URL --tts elevenlabs --voice <voice_id>  # needs ELEVENLABS_API_KEY

Run on YOUR OWN machine (this needs real internet access + real packages
installed -- see README.md). It will not run inside a locked-down sandbox.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from captions import parse_caption_file
from audio_assembly import (
    stretch_to_duration, assemble_track, assemble_track_over_background, probe_duration,
)
import config_store
import voice_clone
import vocal_removal


def _fmt_duration(seconds: float) -> str:
    """Human-readable duration for progress/ETA messages, e.g. '45s',
    '2m 10s', '1h 05m'. Deliberately coarse -- an ETA doesn't need
    sub-second precision, and the coarser format is easier to read at a
    glance in a scrolling log."""
    seconds = max(0, int(round(seconds)))
    if seconds < 60:
        return f"{seconds}s"
    minutes, secs = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {secs:02d}s" if secs else f"{minutes}m"
    hours, mins = divmod(minutes, 60)
    return f"{hours}h {mins:02d}m"


# --------------------------------------------------------------------------
# Download helpers (yt-dlp)
# --------------------------------------------------------------------------

def fetch_captions(url: str, workdir: str) -> Path:
    """Prefer human-written captions; fall back to YouTube's auto-captions."""
    wd = Path(workdir)

    subprocess.run(
        ["yt-dlp", "--skip-download", "--write-subs", "--sub-langs", "en.*",
         "--sub-format", "vtt", "--convert-subs", "vtt",
         "-o", str(wd / "%(id)s"), url],
        check=False,
    )
    vtt_files = sorted(wd.glob("*.vtt"))
    if vtt_files:
        print(f"  using manually-written captions: {vtt_files[0].name}")
        return vtt_files[0]

    subprocess.run(
        ["yt-dlp", "--skip-download", "--write-auto-subs", "--sub-langs", "en.*",
         "--sub-format", "vtt", "--convert-subs", "vtt",
         "-o", str(wd / "%(id)s"), url],
        check=False,
    )
    vtt_files = sorted(wd.glob("*.vtt"))
    if vtt_files:
        print(f"  using auto-generated captions: {vtt_files[0].name}")
        print("  (auto-captions can be less accurate -- results may vary)")
        return vtt_files[0]

    raise RuntimeError("No English captions (manual or auto) found for this video.")


class YouTubeDownloadError(RuntimeError):
    """A yt-dlp failure, with a plain-English explanation as its message and
    yt-dlp's own error line kept in `.detail`."""

    def __init__(self, message: str, detail: str = ""):
        super().__init__(message)
        self.detail = detail


# (substring in yt-dlp's ERROR line, lowercase) -> what it means for the user
_YTDLP_ERROR_HINTS = [
    ("private video",
     "That video is private, so it can't be downloaded. Ask the owner to make "
     "it public or unlisted, or use a different video."),
    ("sign in to confirm your age",
     "That video is age-restricted, and YouTube only shows it to signed-in "
     "accounts, so it can't be downloaded here. Try a different video."),
    ("confirm you're not a bot",
     "YouTube is temporarily blocking downloads from this network (its "
     "\"confirm you're not a bot\" check). Wait a while and try again."),
    ("confirm you’re not a bot",
     "YouTube is temporarily blocking downloads from this network (its "
     "\"confirm you're not a bot\" check). Wait a while and try again."),
    ("not made this video available in your country",
     "That video is blocked in your country, so it can't be downloaded."),
    ("members-only", "That video is for channel members only, so it can't be downloaded."),
    ("join this channel", "That video is for channel members only, so it can't be downloaded."),
    ("live event will begin", "That's a live stream that hasn't started yet. Try again once it has finished."),
    ("premieres in", "That video hasn't premiered yet. Try again once it's out."),
    ("removed for violating", "YouTube removed that video, so it can't be downloaded."),
    ("account associated with this video has been terminated",
     "That video's channel was shut down, so the video can't be downloaded."),
    ("is not a valid url", "That doesn't look like a YouTube link. Copy it again from YouTube's Share button."),
    ("unsupported url", "That doesn't look like a YouTube link. Copy it again from YouTube's Share button."),
    ("incomplete youtube id", "That link is cut off. Copy it again from YouTube's Share button."),
    ("video unavailable", None),  # handled below
    ("this video is unavailable", None),
    ("page is currently unavailable", None),
    ("http error 403", "YouTube refused the download (HTTP 403). This usually means yt-dlp "
     "is out of date: close Dubstitute and open it again with "
     "\"1. Install and Run.command\", which updates it, then retry."),
    ("unable to extract", "yt-dlp couldn't read YouTube's page, which usually means it's out "
     "of date: close Dubstitute and open it again with \"1. Install and "
     "Run.command\", which updates it, then retry."),
]

_UNAVAILABLE_HINT = (
    "YouTube says that video is unavailable: it was deleted, made private, or "
    "the link is wrong. Open the link in your browser to check. If it plays "
    "there, close Dubstitute and open it again with \"1. Install and "
    "Run.command\" (that updates the YouTube downloader), then retry."
)


def explain_ytdlp_error(stderr: str) -> tuple[str, str]:
    """Turn yt-dlp's stderr into (plain-English message, raw ERROR line)."""
    errors = [ln.strip() for ln in stderr.splitlines() if ln.strip().startswith("ERROR")]
    raw = errors[-1] if errors else (stderr.strip().splitlines() or [""])[-1].strip()
    low = raw.lower()
    for needle, hint in _YTDLP_ERROR_HINTS:
        if needle in low:
            return (hint or _UNAVAILABLE_HINT), raw
    return ("Couldn't download that YouTube video. YouTube's reason: "
            + (raw.split(": ", 2)[-1] if raw else "unknown")), raw


def fetch_video(url: str, workdir: str) -> Path:
    wd = Path(workdir)
    # Progress (stdout) still goes to the terminal; stderr is captured so a
    # failure can say *why*, and echoed so it shows in the terminal too.
    proc = subprocess.run(
        ["yt-dlp", "-f", "bestvideo*+bestaudio/best",
         "--merge-output-format", "mp4", "--no-playlist",
         "-o", str(wd / "source.%(ext)s"), url],
        stderr=subprocess.PIPE, text=True,
    )
    if proc.stderr:
        sys.stderr.write(proc.stderr)
    if proc.returncode != 0:
        message, raw = explain_ytdlp_error(proc.stderr or "")
        raise YouTubeDownloadError(message, raw)
    candidates = sorted(wd.glob("source.*"))
    if not candidates:
        raise YouTubeDownloadError("yt-dlp finished but didn't produce a video file.")
    return candidates[0]


# --------------------------------------------------------------------------
# TTS backends -- pick one with --tts
# --------------------------------------------------------------------------

# Curated, verified-to-exist voice choices for each backend that has a fixed
# catalog (Piper, OpenAI). Kept here as the single source of truth -- app.py
# serves these to the web UI's dropdowns so a user can only ever pick a
# voice that's actually compatible with the chosen backend, instead of
# typing a name that looks plausible but fails at TTS time. (ElevenLabs
# voice_ids are per-account/opaque, so there's no fixed list to offer --
# that one stays a free-text field.)
PIPER_VOICES = [
    {"id": "en_US-bryce-medium", "label": "Bryce -- medium (male, default)"},
    {"id": "en_US-lessac-medium", "label": "Lessac -- medium (balanced)"},
    {"id": "en_US-lessac-high", "label": "Lessac -- high quality (slower)"},
    {"id": "en_US-amy-medium", "label": "Amy -- medium (female)"},
    {"id": "en_US-joe-medium", "label": "Joe -- medium (male)"},
    {"id": "en_US-kristin-medium", "label": "Kristin -- medium (female)"},
]

OPENAI_VOICES = [
    {"id": "onyx", "label": "Onyx (default)"},
    {"id": "alloy", "label": "Alloy"},
    {"id": "echo", "label": "Echo"},
    {"id": "fable", "label": "Fable"},
    {"id": "nova", "label": "Nova"},
    {"id": "shimmer", "label": "Shimmer"},
    {"id": "ash", "label": "Ash"},
    {"id": "ballad", "label": "Ballad"},
    {"id": "coral", "label": "Coral"},
    {"id": "sage", "label": "Sage"},
    {"id": "verse", "label": "Verse"},
    {"id": "marin", "label": "Marin"},
    {"id": "cedar", "label": "Cedar"},
]

# Where downloaded Piper voice models are cached. A fixed, explicit
# directory (rather than relying on Piper's default of "current working
# directory") so this works the same regardless of where the app/CLI is
# launched from, and doesn't scatter .onnx files into wherever that happens
# to be.
PIPER_VOICES_DIR = Path(__file__).resolve().parent / "piper_voices"


def _ensure_piper_voice(voice: str) -> None:
    """Piper does NOT auto-download voice models on first use -- despite
    what it might seem like it should do, you have to fetch them explicitly
    with `python3 -m piper.download_voices <voice>` first, or every
    synthesis attempt fails. Do that here, once, caching the result."""
    PIPER_VOICES_DIR.mkdir(exist_ok=True)
    model_file = PIPER_VOICES_DIR / f"{voice}.onnx"
    if model_file.exists():
        return
    result = subprocess.run(
        [sys.executable, "-m", "piper.download_voices", voice,
         "--data-dir", str(PIPER_VOICES_DIR)],
        capture_output=True, text=True,
    )
    if result.returncode != 0 or not model_file.exists():
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(
            f"Couldn't download the Piper voice '{voice}'."
            + (f" Details: {detail}" if detail else "")
        )


def tts_piper(text: str, out_wav: str, voice: str | None = None) -> None:
    """Free, offline, local. `pip install piper-tts` first. Downloads the
    voice model once (cached in ./piper_voices/) the first time it's used."""
    voice = voice or "en_US-bryce-medium"
    _ensure_piper_voice(voice)
    result = subprocess.run(
        ["piper", "--model", voice, "--data-dir", str(PIPER_VOICES_DIR),
         "--output_file", out_wav],
        input=text, text=True, capture_output=True,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(
            f"Piper couldn't synthesize speech with voice '{voice}'."
            + (f" Details: {detail}" if detail else "")
        )


def tts_openai(text: str, out_wav: str, voice: str | None = None) -> None:
    """Needs an OpenAI API key -- either OPENAI_API_KEY in the environment,
    or one saved from the web app's settings panel. Natural-sounding, cheap
    (roughly $0.015/minute of narration at the time this was written --
    check platform.openai.com/docs/pricing for current rates)."""
    import requests

    api_key = config_store.get_openai_api_key()
    if not api_key:
        raise RuntimeError(
            "No OpenAI API key set -- either export OPENAI_API_KEY, or enter "
            "one in the web app's Voice & transcription settings panel."
        )
    voice = voice or "onyx"
    resp = requests.post(
        "https://api.openai.com/v1/audio/speech",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={"model": "gpt-4o-mini-tts", "voice": voice, "input": text,
              "response_format": "wav"},
        timeout=60,
    )
    if not resp.ok:
        raise RuntimeError(
            f"OpenAI TTS request failed ({resp.status_code}): {resp.text[:500]}"
        )
    with open(out_wav, "wb") as f:
        f.write(resp.content)


def tts_elevenlabs(text: str, out_wav: str, voice: str | None = None) -> None:
    """Needs ELEVENLABS_API_KEY. Most natural-sounding option, small per-char cost."""
    import requests

    api_key = os.environ.get("ELEVENLABS_API_KEY")
    if not api_key:
        raise RuntimeError("Set ELEVENLABS_API_KEY to use --tts elevenlabs")
    voice_id = voice or "JBFqnCBsd6RMkjVDRZzb"  # ElevenLabs default American voice
    resp = requests.post(
        f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
        headers={"xi-api-key": api_key, "Content-Type": "application/json"},
        json={"text": text, "model_id": "eleven_multilingual_v2"},
        timeout=60,
    )
    if not resp.ok:
        raise RuntimeError(
            f"ElevenLabs TTS request failed ({resp.status_code}): {resp.text[:500]}"
        )
    mp3_path = out_wav + ".mp3"
    with open(mp3_path, "wb") as f:
        f.write(resp.content)
    subprocess.run(["ffmpeg", "-y", "-i", mp3_path, out_wav],
                    check=True, capture_output=True)
    os.remove(mp3_path)


TTS_BACKENDS = {
    "piper": tts_piper,
    "openai": tts_openai,
    "elevenlabs": tts_elevenlabs,
    # Your own cloned voice (needs torch + coqui-tts, and a recorded
    # reference clip -- see voice_clone.py / the web app's "Your cloned
    # voice" section). Much slower than the others, especially on CPU.
    "clone": voice_clone.tts_clone,
}


# --------------------------------------------------------------------------
# Pipeline
# --------------------------------------------------------------------------

def run(url: str | None, output: str, tts_backend: str, voice: str | None,
        keep_workdir: bool, local_video: str | None = None,
        local_captions: str | None = None, on_progress=None,
        preserve_background: bool = True, on_plan=None, on_clip=None,
        on_background=None) -> None:
    """Run the full captions -> TTS -> stretch -> remux pipeline.

    `on_progress`, if given, is called with each status line (in addition
    to it being printed) -- the web UI uses this to show live progress.

    `preserve_background` (on by default): isolates the video's
    instrumental/background track (via vocal_removal.py/Demucs) and
    overlays the new narration on top of THAT instead of silence -- so
    background music/ambience survives the dub instead of being replaced
    outright. This runs automatically for every video, no separate
    "music video" opt-in needed -- for a plain talking-head video the
    isolated "background" is usually just near-silent room tone, which is
    harmless to overlay under. If Demucs isn't installed, or separation
    fails for this particular file, this falls back to the old behavior
    (silence everywhere a clip isn't playing) automatically rather than
    failing the whole job -- see the try/except below. Pass
    preserve_background=False to skip the attempt entirely (e.g. to save
    time on a video you know has no audio worth keeping, or to match the
    old default exactly).

    This is a spoken narration dub, not a translated/sung cover: original
    singing is removed and the new lines are spoken, timed to roughly land
    where each original line was.

    Live-preview hooks (the web app uses these to start playing the video
    before the whole dub is finished), all optional:
      on_plan(list of (start, end))   -- every line's timing, once parsed
      on_background(instrumental_wav) -- once background isolation succeeds
      on_clip(index, start, fitted_wav) -- as each line finishes synthesis
    The paths passed are inside a temp folder that's deleted when run()
    returns, so copy anything you want to keep.
    """
    def emit(msg: str) -> None:
        print(msg)
        if on_progress:
            on_progress(msg)

    # Whether we'll actually *attempt* background preservation this run --
    # decided upfront (not "did it succeed") so the step count stays fixed
    # and predictable even in the rare case separation fails partway
    # through (that's reported as a fallback within step 3, not a
    # renumbering of the whole pipeline).
    attempt_background = preserve_background and vocal_removal.is_available()

    # One extra step ("isolating background audio") when attempting
    # background preservation; the web UI's progress bar reads this total
    # straight out of each "Step N/TOTAL: ..." message, so it adapts
    # automatically either way.
    total_steps = 6 if attempt_background else 5

    workdir = tempfile.mkdtemp(prefix="redub_")
    try:
        emit(f"Step 1/{total_steps}: getting captions...")
        if local_captions:
            caption_path = Path(local_captions)
            emit(f"  using local captions file: {caption_path.name}")
        else:
            caption_path = fetch_captions(url, workdir)
        segments = parse_caption_file(str(caption_path))
        if not segments:
            raise RuntimeError("Captions file parsed to zero usable segments.")
        emit(f"  {len(segments)} caption segments found")
        if on_plan:
            on_plan([(seg.start, seg.end) for seg in segments])

        emit(f"Step 2/{total_steps}: getting video...")
        if local_video:
            video_path = Path(local_video)
            emit(f"  using local video file: {video_path.name}")
        else:
            video_path = fetch_video(url, workdir)
        video_duration = probe_duration(str(video_path))
        emit(f"  video length: {video_duration:.1f}s")

        instrumental_path = None
        if attempt_background:
            emit(f"Step 3/{total_steps}: isolating background audio "
                 f"(this can take a few minutes)...")
            try:
                source_audio = Path(workdir) / "source_audio.wav"
                vocal_removal.extract_audio_for_separation(str(video_path), str(source_audio))
                sep_dir = Path(workdir) / "separated"
                instrumental_path = vocal_removal.separate_vocals(str(source_audio), str(sep_dir))
                mean_db = vocal_removal.measure_mean_volume_db(instrumental_path)
                if mean_db is not None:
                    emit(f"  background isolated (raw mean volume: {mean_db:.1f} dB -- "
                         f"normalized before mixing, since this varies a lot track to track).")
                else:
                    emit("  background isolated.")
                if on_background:
                    try:
                        on_background(str(instrumental_path))
                    except Exception:  # noqa: BLE001 -- preview only, never break the dub
                        pass
            except Exception as e:  # noqa: BLE001 -- never let this optional step break the whole dub
                emit(f"  couldn't isolate background audio ({e}) -- "
                     f"falling back to replacing the audio outright for this video.")
                instrumental_path = None

        synth_step = 4 if attempt_background else 3
        emit(f"Step {synth_step}/{total_steps}: synthesizing speech for {len(segments)} segments "
             f"with '{tts_backend}'...")
        tts_fn = TTS_BACKENDS[tts_backend]
        clip_dir = Path(workdir) / "clips"
        clip_dir.mkdir()
        clips = []
        speed_warnings = 0
        synth_start = time.monotonic()
        # Report roughly 15 times over the course of the job regardless of
        # how many segments there are -- frequent enough to feel live on a
        # short video, not spammy on a long one with hundreds of segments.
        report_every = max(1, len(segments) // 15)
        for i, seg in enumerate(segments):
            raw_wav = clip_dir / f"{i:04d}_raw.wav"
            fitted_wav = clip_dir / f"{i:04d}_fit.wav"
            tts_fn(seg.text, str(raw_wav), voice)
            factor = stretch_to_duration(str(raw_wav), str(fitted_wav), seg.duration)
            if factor >= 2.0 or factor <= 0.5:
                speed_warnings += 1
            clips.append((seg.start, str(fitted_wav)))
            if on_clip:
                try:
                    on_clip(i, seg.start, str(fitted_wav))
                except Exception:  # noqa: BLE001 -- preview only, never break the dub
                    pass
            done = i + 1
            is_last = i == len(segments) - 1
            if done % report_every == 0 or is_last or done == 1:
                elapsed = time.monotonic() - synth_start
                remaining_segs = len(segments) - done
                eta_suffix = ""
                # Skip the ETA on the very first data point (done == 1) --
                # one sample (which can include e.g. a cloned-voice model's
                # one-time load cost) is too noisy to project from yet.
                if remaining_segs > 0 and done > 1:
                    avg_per_seg = elapsed / done
                    eta_suffix = f" (~{_fmt_duration(avg_per_seg * remaining_segs)} remaining)"
                emit(f"  {done}/{len(segments)} segments done{eta_suffix}")

        if speed_warnings:
            emit(f"  note: {speed_warnings} segment(s) needed heavy speed "
                 f"adjustment (dense captions for a short time slot) -- "
                 f"those bits may sound rushed or dragged out.")

        assemble_step = synth_step + 1
        full_audio = Path(workdir) / "full_audio.wav"
        if instrumental_path:
            emit(f"Step {assemble_step}/{total_steps}: assembling full audio track "
                 f"(overlaid on the instrumental)...")
            try:
                assemble_track_over_background(clips, video_duration, instrumental_path, str(full_audio))
            except Exception as e:  # noqa: BLE001 -- don't let an assembly hiccup fail the whole dub
                emit(f"  couldn't assemble over the background track ({e}) -- "
                     f"falling back to replacing the audio outright for this video.")
                assemble_track(clips, video_duration, str(full_audio))
        else:
            emit(f"Step {assemble_step}/{total_steps}: assembling full audio track...")
            assemble_track(clips, video_duration, str(full_audio))

        emit(f"Step {total_steps}/{total_steps}: merging new audio into the video...")
        # Pad the synthesized track with a little trailing silence before
        # binding with -shortest: AAC encoding introduces a small priming
        # delay that can otherwise make the audio stream measure a few
        # dozen milliseconds shorter than the video, causing -shortest to
        # silently truncate the last few video frames to match.  Padding
        # guarantees the video (untouched, -c:v copy) is always the
        # shorter stream, so -shortest trims the padding, never real frames.
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(video_path), "-i", str(full_audio),
             "-map", "0:v:0", "-map", "1:a:0",
             "-c:v", "copy", "-af", "apad=pad_dur=1.0", "-c:a", "aac",
             "-shortest", output],
            check=True, capture_output=True,
        )
        emit(f"Done -- wrote {output}")

    finally:
        if keep_workdir:
            emit(f"(intermediate files kept in {workdir})")
        else:
            shutil.rmtree(workdir, ignore_errors=True)


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Redub a YouTube video's audio using its captions and a TTS voice."
    )
    ap.add_argument("url", nargs="?", default=None,
                     help="YouTube video URL (omit this if using --video/--captions "
                          "for a local file you already have)")
    ap.add_argument("--video", default=None,
                     help="path to a local video file -- use this instead of a URL "
                          "for your own videos (skips downloading)")
    ap.add_argument("--captions", default=None,
                     help="path to a local .vtt/.srt captions file -- use this "
                          "instead of fetching from YouTube. Required if --video is "
                          "given without a URL; generate one first with transcribe.py "
                          "if your video doesn't have captions yet")
    ap.add_argument("-o", "--output", default="redubbed.mp4")
    ap.add_argument("--tts", choices=sorted(TTS_BACKENDS), default="piper",
                     help="TTS backend to use (default: piper, free & offline)")
    ap.add_argument("--voice", default=None,
                     help="voice/model id for the chosen backend "
                          "(e.g. en_US-bryce-medium for piper, "
                          "onyx for openai, a voice_id for elevenlabs)")
    ap.add_argument("--keep-workdir", action="store_true",
                     help="keep the temp folder with intermediate files for debugging")
    ap.add_argument("--no-background-music", action="store_true",
                     help="skip background-audio preservation (on by default): normally "
                          "the instrumental/background track is isolated (needs the "
                          "optional 'demucs' package -- falls back automatically to the "
                          "old silence-everywhere behavior if it's not installed or "
                          "separation fails) and the new narration is overlaid on top of "
                          "it instead of replacing the audio outright. This produces a "
                          "spoken narration over any music, not a sung translation. Pair "
                          "with `transcribe.py --translate` for a foreign-language video. "
                          "Pass this flag to skip the attempt entirely and always replace "
                          "the audio outright, e.g. for a video you know has no audio "
                          "worth keeping.")
    args = ap.parse_args()

    if not args.url and not args.video:
        ap.error("provide either a YouTube URL or --video <local file>")
    if args.video and not args.captions and not args.url:
        ap.error("--video with no URL also needs --captions (run transcribe.py "
                  "first if you don't have captions yet)")

    needs_ytdlp = not (args.video and args.captions)
    required_exes = ["ffmpeg", "ffprobe"] + (["yt-dlp"] if needs_ytdlp else [])
    for exe in required_exes:
        if shutil.which(exe) is None:
            sys.exit(f"'{exe}' not found on PATH -- see README.md for setup.")
    if args.tts == "piper" and shutil.which("piper") is None:
        sys.exit("'piper' not found on PATH -- `pip install piper-tts` first, "
                  "see README.md.")
    if args.tts == "clone" and not voice_clone.has_reference_voice():
        sys.exit("No cloned voice set up yet -- record one first "
                  "(see the web app's 'Your cloned voice' section, or "
                  "voice_clone.py directly).")
    if not args.no_background_music and not vocal_removal.is_available():
        print("Note: the optional 'demucs' package isn't installed, so background "
              "audio won't be preserved for this run (falling back to replacing the "
              "audio outright) -- re-run setup.sh to try installing it.")

    run(args.url, args.output, args.tts, args.voice, args.keep_workdir,
        local_video=args.video, local_captions=args.captions,
        preserve_background=not args.no_background_music)


if __name__ == "__main__":
    main()
