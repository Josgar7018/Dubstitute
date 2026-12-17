"""
Fit synthesized speech clips into the time slots defined by caption
timestamps, and assemble them into one full-length audio track.

Requires only the `ffmpeg`/`ffprobe` binaries (no Python audio deps).
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import os

try:
    import resource
except ImportError:  # pragma: no cover -- resource is POSIX-only (no Windows)
    resource = None


def _raise_fd_limit_for_many_inputs(min_needed: int, headroom: int = 32) -> None:
    """Best-effort attempt to raise this process's open-file-descriptor limit
    so ffmpeg invocations with one input per clip don't crash on long videos.

    ffmpeg needs roughly one open file descriptor per `-i` input (plus a
    handful for its own stdio/pipes/output), all held open simultaneously
    for the lifetime of a single multi-input `-filter_complex` command. On
    macOS the default *soft* limit (`ulimit -n`) is commonly just 256 --
    fine for a few clips, but a real ~15 minute video with a few hundred
    caption segments easily needs 300-400+, which fails with a cryptic
    ffmpeg exit status (232) and a "Too many open files" reason buried in
    stderr.

    This raises the soft limit (up to whatever the hard limit allows) before
    such a command runs. It's deliberately silent/best-effort: if `resource`
    isn't available (e.g. Windows), if we're already at the hard ceiling, or
    if the OS refuses for any other reason, we just leave the limit as-is --
    the caller's own error-surfacing (see subprocess wrapping below) will
    still produce a clear message if that ends up being the actual problem.
    """
    if resource is None:
        return
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        wanted = min_needed + headroom
        if soft >= wanted:
            return
        new_soft = wanted if hard == resource.RLIM_INFINITY else min(wanted, hard)
        if new_soft > soft:
            resource.setrlimit(resource.RLIMIT_NOFILE, (new_soft, hard))
    except (ValueError, OSError):
        # Not allowed to raise it (e.g. already at hard limit, or the
        # platform doesn't support it) -- proceed with whatever we have.
        pass


def _run_ffmpeg(cmd: list[str], failure_summary: str) -> None:
    """Run an ffmpeg/ffprobe command, raising a RuntimeError with the real
    stderr/stdout detail on failure instead of subprocess's bare, unhelpful
    "returned non-zero exit status N" message.
    """
    try:
        subprocess.run(cmd, capture_output=True, text=True, check=True)
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or e.stdout or "").strip()
        raise RuntimeError(
            failure_summary
            + (f" Details: {detail[-800:]}" if detail else f" (exit status {e.returncode}, no output captured)")
        ) from e


def probe_duration(path: str) -> float:
    out = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "json", path,
        ],
        capture_output=True, text=True,
    )
    if out.returncode != 0:
        detail = (out.stderr or out.stdout or "").strip()
        raise RuntimeError(
            f"ffprobe couldn't read '{path}'."
            + (f" Details: {detail[-800:]}" if detail else "")
        )
    return float(json.loads(out.stdout)["format"]["duration"])

def _atempo_chain(factor: float) -> list[str]:
    """ffmpeg's atempo filter only accepts [0.5, 2.0] per instance;
    chain multiple instances to reach arbitrary speed-up/slow-down factors."""
    if factor <= 0:
        return ["atempo=1.0"]
    filters = []
    f = factor
    while f > 2.0:
        filters.append("atempo=2.0")
        f /= 2.0
    while f < 0.5:
        filters.append("atempo=0.5")
        f /= 0.5
    filters.append(f"atempo={f:.6f}")
    return filters

def stretch_to_duration(in_path: str, out_path: str, target_duration: float,
                         max_speed_change: float = 2.2) -> float:
    """Time-stretch/compress in_path so it lasts ~target_duration seconds,
    then hard-pad/trim to exactly that length. Returns the speed factor used
    (>1 means sped up, <1 means slowed down) so callers can flag extreme
    stretching (very fast/slow speech reads as a warning, not a crash).
    """
    actual = probe_duration(in_path)
    if actual <= 0 or target_duration <= 0:
        factor = 1.0
    else:
        factor = actual / target_duration

    # Clamp extreme requests (e.g. a very short caption slot for a long
    # sentence) so speech doesn't become unintelligible; the clip will
    # simply overrun its slot slightly instead.
    clamped = max(1 / max_speed_change, min(max_speed_change, factor))

    filters = _atempo_chain(clamped) + ["apad"]
    af = ",".join(filters)

    _run_ffmpeg(
        [
            "ffmpeg", "-y", "-i", in_path,
            "-af", af,
            "-t", f"{target_duration:.3f}",
            out_path,
        ],
        f"ffmpeg couldn't time-stretch '{in_path}' to {target_duration:.3f}s.",
    )
    return clamped

def assemble_track(clips: list[tuple[float, str]], total_duration: float,
                    output_path: str, sample_rate: int = 24000) -> None:
    """Place each (start_seconds, wav_path) clip at its offset in a single
    mono track `total_duration` seconds long, silence everywhere else.
    """
    if not clips:
        _run_ffmpeg(
            [
                "ffmpeg", "-y", "-f", "lavfi",
                "-i", f"anullsrc=r={sample_rate}:cl=mono",
                "-t", f"{total_duration:.3f}", output_path,
            ],
            "ffmpeg couldn't generate a silent placeholder track.",
        )
        return

    # This command opens one input file descriptor per clip -- for long
    # videos with hundreds of caption segments that can exceed the OS's
    # default per-process fd limit (commonly 256 on macOS) and crash with a
    # cryptic exit status. Raise it first so that doesn't happen.
    _raise_fd_limit_for_many_inputs(len(clips))

    cmd = ["ffmpeg", "-y"]
    for _, path in clips:
        cmd += ["-i", path]

    filter_parts = []
    mix_labels = []
    for idx, (start, _) in enumerate(clips):
        delay_ms = max(0, round(start * 1000))
        filter_parts.append(
            f"[{idx}:a]adelay={delay_ms}:all=1,aformat=sample_rates={sample_rate}[a{idx}]"
        )
        mix_labels.append(f"[a{idx}]")

    n = len(clips)
    filter_parts.append(
        "".join(mix_labels)
        + f"amix=inputs={n}:duration=longest:normalize=0[mixed]"
    )
    # Hard pad/trim the mixed result to exactly total_duration.
    filter_parts.append("[mixed]apad[padded]")

    filter_complex = ";".join(filter_parts)

    cmd += [
        "-filter_complex", filter_complex,
        "-map", "[padded]",
        "-t", f"{total_duration:.3f}",
        output_path,
    ]
    _run_ffmpeg(
        cmd,
        f"ffmpeg couldn't assemble the narration track from {n} clip(s).",
    )

def assemble_track_over_background(clips: list[tuple[float, str]], total_duration: float,
                                    background_wav_path: str, output_path: str,
                                    sample_rate: int = 24000,
                                    background_gain_db: float = -4.0,
                                    normalize_background: bool = True,
                                    normalize_target_lufs: float = -18.0) -> None:
    """Like assemble_track, but instead of silence everywhere a clip isn't
    playing, mixes the clips on top of `background_wav_path` (e.g. the
    instrumental track vocal_removal.py produces) for "music video" dubbing
    -- narration overlaid on the music rather than replacing it outright.

    Demucs' separated "instrumental" stem can come out at wildly different
    loudness from one track to the next (a real, measured issue -- some
    tracks separate out barely audible, tens of dB quieter than the
    original mix, with no way to predict it up front). A flat
    `background_gain_db` attenuation on top of an already-arbitrary input
    level means the background can end up essentially silent for some
    videos and fine for others. `normalize_background` (on by default)
    first loudness-normalizes the background to a fixed, predictable level
    (`normalize_target_lufs`, integrated LUFS) via ffmpeg's `loudnorm`
    filter, THEN applies `background_gain_db` on top of *that* -- so the
    background's audible presence in the final mix no longer depends on
    whatever level Demucs happened to hand back.
    """
    # +1 for the background track itself, on top of one input per clip --
    # see the comment in assemble_track about why this matters for long
    # videos with many caption segments.
    _raise_fd_limit_for_many_inputs(len(clips) + 1)

    cmd = ["ffmpeg", "-y", "-i", background_wav_path]
    for _, path in clips:
        cmd += ["-i", path]

    filter_parts = []
    mix_labels = []

    # Background is input 0. Normalize first (see docstring) so the
    # attenuation below has a consistent, predictable starting point.
    bg_prefix = f"loudnorm=I={normalize_target_lufs}:TP=-2:LRA=11," if normalize_background else ""
    filter_parts.append(
        f"[0:a]{bg_prefix}volume={background_gain_db}dB,aformat=sample_rates={sample_rate}[bg]"
    )
    mix_labels.append("[bg]")

    for idx, (start, _) in enumerate(clips):
        delay_ms = max(0, round(start * 1000))
        in_idx = idx + 1  # +1 -- input 0 is the background track
        filter_parts.append(
            f"[{in_idx}:a]adelay={delay_ms}:all=1,aformat=sample_rates={sample_rate}[a{idx}]"
        )
        mix_labels.append(f"[a{idx}]")

    n = len(mix_labels)
    filter_parts.append(
        "".join(mix_labels) + f"amix=inputs={n}:duration=longest:normalize=0[mixed]"
    )
    # Hard pad/trim the mixed result to exactly total_duration, same as
    # assemble_track.
    filter_parts.append("[mixed]apad[padded]")

    filter_complex = ";".join(filter_parts)

    cmd += [
        "-filter_complex", filter_complex,
        "-map", "[padded]",
        "-t", f"{total_duration:.3f}",
        output_path,
    ]
    _run_ffmpeg(
        cmd,
        f"ffmpeg couldn't assemble the narration track over the background "
        f"from {len(clips)} clip(s).",
    )
