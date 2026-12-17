#!/usr/bin/env python3
"""
lyrics_resplit.py -- redistribute a block of freeform text (e.g. lyrics you
looked up and pasted in) across an existing set of timestamped segments,
instead of requiring the tedious line-by-line editing of every few-second
segment in the review screen.

This is specifically for "Music video" mode: Whisper's confidence on sung
audio is inherently rougher than on spoken narration (see README.md), but
the *timing* it detects -- where each line starts and ends -- is usually
still reasonable. So rather than distrust the timing too, this keeps every
segment's original start/end untouched and only replaces the *text*,
apportioning the pasted block across those existing time slots
proportionally by each slot's duration.
"""

from __future__ import annotations


def resplit_text_to_segments(segments: list[dict], text: str) -> tuple[list[dict], int]:
    """Redistributes `text` (pasted freeform lyrics/dialogue) across
    `segments`' existing start/end timestamps, proportionally by duration.

    Returns (new_segments, fallback_count):
      - new_segments: a new list of segment dicts (originals untouched),
        each with the same start/end as before but `text` replaced by its
        share of the pasted words, and `confidence` set to 100 (it's now
        human-provided text, nothing left to flag for review).
      - fallback_count: how many segments were too short to land a clean
        word boundary and so kept their *original* text instead of being
        left blank -- worth flagging in the UI so those specific lines get
        a manual look.

    Word order is preserved and every word from `text` is used exactly
    once, via a monotonic cumulative-duration mapping (each segment's word
    range is [round(cum_frac_before * N), round(cum_frac_after * N)]) --
    so segments come out in the same order as the pasted text, matching
    the assumption that lyrics are pasted in playback order.
    """
    if not segments:
        raise ValueError("No segments to fit the lyrics into.")

    words = text.split()
    if not words:
        raise ValueError("No lyrics text provided.")

    total_words = len(words)
    durations = [max(0.01, seg["end"] - seg["start"]) for seg in segments]
    total_duration = sum(durations)

    boundaries = []
    cumulative = 0.0
    for duration in durations:
        cumulative += duration
        boundaries.append(round(cumulative / total_duration * total_words))
    boundaries[-1] = total_words  # guard against float rounding drift

    new_segments = []
    fallback_count = 0
    prev_boundary = 0
    for seg, boundary in zip(segments, boundaries):
        boundary = max(prev_boundary, min(boundary, total_words))
        chunk = " ".join(words[prev_boundary:boundary]).strip()
        prev_boundary = boundary

        new_seg = dict(seg)
        if chunk:
            new_seg["text"] = chunk
            new_seg["confidence"] = 100.0
        else:
            # This segment's time slot was too short to land even one word
            # at this text's overall pacing -- keep whatever text it had
            # (the original ASR guess) rather than leaving it silently
            # blank, and let the caller flag it for a manual look.
            fallback_count += 1
        new_segments.append(new_seg)

    return new_segments, fallback_count
