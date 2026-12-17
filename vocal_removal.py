#!/usr/bin/env python3
"""
vocal_removal.py -- isolates the instrumental (music/background) track from
a video or audio file, using Demucs (Meta's music source-separation model),
for "music video" dubbing: strip the original singing, then overlay a
spoken translated/narrated dub over what's left instead of losing the
background music entirely.

This is a heavy, optional dependency (Demucs pulls in `torch`/`torchaudio`,
same as the cloned-voice feature) -- installed best-effort by setup.sh, same
"skip it and move on if it fails" pattern as everything else optional here.
It also downloads a pretrained model (~80MB for the default) the first time
it runs, cached by Demucs itself afterward.

Separation quality is good but not perfect -- some music can bleed into the
removed "vocals" stem, and very vocal-heavy or unusually mixed tracks can
leave faint singing behind. This narrates *over* whatever instrumental comes
out, it doesn't try to clean that up further.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

# Demucs' default, general-purpose model -- a solid balance of separation
# quality and speed. Not exposed as a user-facing choice to keep the option
# simple; can be revisited if quality turns out to matter more than we think.
DEMUCS_MODEL = "htdemucs"


def is_available() -> bool:
    """Whether the optional demucs package is importable. Cheap check used
    by the web UI/CLI to say so upfront instead of failing partway through
    a job."""
    try:
        import demucs  # noqa: F401
        return True
    except ImportError:
        return False


def extract_audio_for_separation(source_path: str, out_wav: str) -> None:
    """Demucs works on audio; pull it out of the video (or pass an audio
    file straight through ffmpeg for a consistent format) first, same
    approach as transcribe.py's extract_audio -- just without forcing mono/
    16kHz, since source separation wants full-quality stereo audio to work
    with, not a speech-recognition-optimized track."""
    subprocess.run(
        ["ffmpeg", "-y", "-i", source_path, "-vn", "-ar", "44100", "-ac", "2", out_wav],
        check=True, capture_output=True,
    )


def separate_vocals(audio_wav_path: str, out_dir: str, on_progress=None) -> str:
    """Runs Demucs on `audio_wav_path`, returns the path to the resulting
    instrumental-only ("no_vocals") wav file. Raises RuntimeError with the
    actual Demucs output on failure, same "surface the real error" approach
    used throughout this project rather than a generic failure message."""
    if not is_available():
        raise RuntimeError(
            "Vocal removal needs the optional 'demucs' package, which isn't "
            "installed -- re-run \"Install and Run.command\" (or ./setup.sh) "
            "to try installing it, or turn off \"Music video\" mode for this "
            "video."
        )
    if shutil.which("ffmpeg") is None:
        raise RuntimeError("'ffmpeg' not found on PATH -- see README.md for setup.")

    out_root = Path(out_dir)
    out_root.mkdir(parents=True, exist_ok=True)

    cmd = [sys.executable, "-m", "demucs", "--two-stems=vocals",
           "-n", DEMUCS_MODEL, "-o", str(out_root), str(audio_wav_path)]
    if on_progress is None:
        result = subprocess.run(cmd, capture_output=True, text=True)
        returncode, output = result.returncode, (result.stderr or result.stdout or "")
    else:
        returncode, output = _run_with_progress(cmd, on_progress)
    if returncode != 0:
        detail = output.strip()
        raise RuntimeError(
            "Demucs couldn't separate vocals from this audio."
            + (f" Details: {detail[-800:]}" if detail else "")
        )

    instrumental_path = find_instrumental_output(out_root, audio_wav_path)
    if instrumental_path is None:
        raise RuntimeError(
            "Demucs finished but didn't produce the expected output file -- "
            "unexpected Demucs version/output layout."
        )
    return str(instrumental_path)


_TQDM = re.compile(r"(\d{1,3})%\|[^|]*\|[^\[]*\[([\d:]+)<([\d:?]+)")


def _clock_seconds(text: str) -> float | None:
    try:
        total = 0.0
        for part in text.split(":"):
            total = total * 60 + float(part)
        return total
    except ValueError:
        return None


def parse_progress(line: str) -> dict | None:
    """Reads one of Demucs' progress-bar lines (tqdm), e.g.
    ' 45%|####5     | 52.6/117.0 [00:30<00:37,  1.70seconds/s]'.
    Returns {"percent", "remaining" (seconds or None), "downloading"}."""
    m = _TQDM.search(line)
    if not m:
        return None
    return {"percent": int(m.group(1)), "remaining": _clock_seconds(m.group(3)),
            "downloading": "B/s" in line or "iB" in line}


def _run_with_progress(cmd: list[str], on_progress) -> tuple[int, str]:
    """Runs Demucs, calling on_progress(parse_progress(...)) as its progress
    bar moves (tqdm redraws with carriage returns, so split on those too)."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    tail, buf = [], b""
    while True:
        chunk = proc.stdout.read(256)
        if not chunk:
            break
        buf += chunk
        pieces = re.split(rb"[\r\n]", buf)
        buf = pieces.pop()
        for raw in pieces:
            line = raw.decode(errors="replace")
            if not line.strip():
                continue
            tail = (tail + [line])[-40:]
            info = parse_progress(line)
            if info:
                try:
                    on_progress(info)
                except Exception:  # noqa: BLE001 -- progress display must never break the run
                    pass
    proc.wait()
    return proc.returncode, "\n".join(tail + [buf.decode(errors="replace")])


def measure_mean_volume_db(wav_path: str) -> float | None:
    """Reports the mean volume (dB, roughly -inf..0) of a wav file via
    ffmpeg's volumedetect filter -- used to log how loud/quiet Demucs'
    separated instrumental actually came out, since that varies a lot from
    track to track (see assemble_track_over_background's docstring for why
    that matters and how it's compensated for). Returns None rather than
    raising if this diagnostic measurement itself fails -- it's a nice-to-
    have log line, not something that should ever block the pipeline.
    """
    try:
        result = subprocess.run(
            ["ffmpeg", "-i", str(wav_path), "-af", "volumedetect", "-f", "null", "-"],
            capture_output=True, text=True,
        )
        for line in result.stderr.splitlines():
            if "mean_volume:" in line:
                return float(line.split("mean_volume:")[1].strip().split(" ")[0])
    except Exception:
        pass
    return None


def find_instrumental_output(out_root: Path, source_audio_path: str) -> Path | None:
    """Demucs writes to <out_root>/<model_name>/<track_stem>/no_vocals.wav.
    Kept as its own function (rather than inlined in separate_vocals) so the
    file-layout logic can be exercised in tests without actually running
    Demucs."""
    track_stem = Path(source_audio_path).stem
    candidate = out_root / DEMUCS_MODEL / track_stem / "no_vocals.wav"
    if candidate.exists():
        return candidate
    # Defensive fallback in case a differently-named/versioned Demucs model
    # directory shows up -- search for any matching output rather than
    # failing outright over a naming mismatch.
    matches = sorted(out_root.glob(f"*/{track_stem}/no_vocals.wav"))
    return matches[0] if matches else None


def isolate_vocals(audio_wav_path: str, out_dir: str, on_progress=None) -> str:
    """The opposite use of the same Demucs run: returns the path to the
    *vocals* stem (the singing, with the instruments removed). Used to build
    a cloned voice from videos/songs where you sing."""
    separate_vocals(audio_wav_path, out_dir, on_progress)  # same run; raises on failure
    track_stem = Path(audio_wav_path).stem
    out_root = Path(out_dir)
    candidate = out_root / DEMUCS_MODEL / track_stem / "vocals.wav"
    if not candidate.exists():
        matches = sorted(out_root.glob(f"*/{track_stem}/vocals.wav"))
        if not matches:
            raise RuntimeError("Demucs finished but didn't produce a vocals file.")
        candidate = matches[0]
    return str(candidate)
