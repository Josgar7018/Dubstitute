"""
Parse YouTube caption files (.vtt or .srt) into clean, timestamped segments.

Only needs the Python standard library.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass
class Segment:
    start: float  # seconds
    end: float    # seconds
    text: str

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


_VTT_TIME = re.compile(
    r"(\d{2}):(\d{2}):(\d{2})[.,](\d{3})\s*-->\s*"
    r"(\d{2}):(\d{2}):(\d{2})[.,](\d{3})"
)
_TAG = re.compile(r"<[^>]*>")           # <c>, <00:00:01.500>, <b> etc.
_MULTI_SPACE = re.compile(r"\s+")


def _ts_to_seconds(h: str, m: str, s: str, ms: str) -> float:
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def _clean_text(raw_lines: list[str]) -> str:
    text = " ".join(raw_lines)
    text = _TAG.sub("", text)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&")
    text = _MULTI_SPACE.sub(" ", text).strip()
    return text


def parse_captions(raw: str) -> list[Segment]:
    """Parse VTT or SRT caption text into a list of Segments.

    Works on both formats because both use a `HH:MM:SS.mmm --> HH:MM:SS.mmm`
    (or comma-separated ms for SRT) timing line followed by one or more
    text lines, separated by blank lines.
    """
    lines = raw.splitlines()
    segments: list[Segment] = []

    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        m = _VTT_TIME.search(line)
        if m:
            start = _ts_to_seconds(*m.groups()[0:4])
            end = _ts_to_seconds(*m.groups()[4:8])
            i += 1
            text_lines = []
            while i < n and lines[i].strip() != "":
                text_lines.append(lines[i])
                i += 1
            text = _clean_text(text_lines)
            if text:
                segments.append(Segment(start, end, text))
        else:
            i += 1

    return segments


def dedupe_rolling_captions(segments: list[Segment]) -> list[Segment]:
    """Collapse YouTube auto-caption 'rolling' cues.

    Auto-generated captions often re-emit the same growing sentence across
    several cues (karaoke style): cue 2's text starts with cue 1's text plus
    a couple of new words. Left alone, naive TTS would speak overlapping
    words repeatedly. This keeps only the final, most-complete version of
    each growing run and gives it the full time span it covered.
    """
    if not segments:
        return []

    merged: list[Segment] = []
    run_start = segments[0].start
    current = segments[0]

    for seg in segments[1:]:
        if seg.text.startswith(current.text) or current.text.startswith(seg.text):
            # Same growing/shrinking cue -> extend the run, keep the longer text.
            longer = seg if len(seg.text) >= len(current.text) else current
            current = Segment(run_start, seg.end, longer.text)
        else:
            merged.append(current)
            run_start = seg.start
            current = seg

    merged.append(current)
    return merged


def clamp_overlaps(segments: list[Segment]) -> list[Segment]:
    """Trim each segment so it never runs past the start of the next one.

    Real YouTube caption files -- both manually-written and especially
    auto-generated ones -- routinely have consecutive cues whose time
    windows overlap by a fraction of a second (sometimes more), even after
    dedupe_rolling_captions() has collapsed the karaoke-style growing
    duplicates. assemble_track() places each synthesized clip at its own
    segment's start time; if two segments' windows overlap, their audio
    plays simultaneously on the final track -- audible as stuttering or
    doubled/overlapping words. Trimming here, once, after parsing, means
    every caller (YouTube captions, uploaded caption files, and the
    review-edited segments the web app writes back out) gets a
    non-overlapping sequence for free.
    """
    if not segments:
        return []
    fixed: list[Segment] = []
    for i, seg in enumerate(segments):
        if i + 1 < len(segments):
            next_start = segments[i + 1].start
            if seg.end > next_start:
                seg = Segment(seg.start, max(seg.start, next_start), seg.text)
        fixed.append(seg)
    # A cue fully swallowed by the next one's start (zero/negative duration
    # after trimming) would otherwise still get a TTS clip clamped/padded
    # up to length by stretch_to_duration -- drop it instead of giving it
    # airtime it was never supposed to have.
    return [s for s in fixed if s.duration > 0.05]


def parse_caption_file(path: str) -> list[Segment]:
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        raw = f.read()
    segments = parse_captions(raw)
    segments = dedupe_rolling_captions(segments)
    return clamp_overlaps(segments)
