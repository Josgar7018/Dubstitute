#!/usr/bin/env python3
"""
transcribe.py -- generate captions from a local video/audio file that
doesn't have any yet (e.g. a video you made yourself). Speech-to-text only;
no YouTube involved, so there's nothing to worry about legally -- it's your
file.

Usage:
    python3 transcribe.py my_video.mp4
        -> writes my_video.vtt (captions for redub.py) and
           my_video.review.json (per-segment confidence, for review.html)

    python3 transcribe.py my_video.mp4 --engine openai   # needs OPENAI_API_KEY, usually more accurate
    python3 transcribe.py my_video.mp4 --model medium.en  # bigger/slower/more accurate local model
    python3 transcribe.py my_video.mp4 --translate        # any spoken language -> English text directly
    python3 transcribe.py my_video.mp4 --detect-mixed-languages  # flag+fix segments in a different language

Then open review.html to compare each caption line against that exact
slice of audio and fix anything the transcription got wrong before
dubbing -- this matters most for jargon-heavy IT content, which is
exactly the kind of thing ASR tends to mis-hear.

`--translate` uses Whisper's built-in translation task: it auto-detects
whatever language is being spoken and writes the captions directly in
English (a translation, not a word-for-word transcript) -- no need to
say which language the source is in. Useful for a foreign-language video
you want dubbed in English. Note this generates *spoken* English text;
if the source is sung, the output is still a spoken-word translation, not
a singable one -- see redub.py's --remove-vocals for pairing this with a
narration-over-instrumental dub of a music video.

`--detect-mixed-languages` is for videos that switch languages partway
through (a mixed-language music video, a clip with a foreign-language
quote, etc.). Whisper only auto-detects language *once* for the whole
file, from roughly its first 30 seconds -- everything else gets decoded
under that one assumption even if a later stretch is actually in a
different language, which reads as garbled/low-confidence text rather
than an obviously wrong language. This flag adds a second pass that
independently re-checks each segment's own audio, and where a segment's
own language clearly disagrees with the rest of the file, re-decodes
*that segment* under its own (correct) language and flags it
(`language_mismatch: true` in the review JSON) instead of leaving it
decoded under the wrong assumption.
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


# --------------------------------------------------------------------------
# VTT / review-json writers
# --------------------------------------------------------------------------

def _seconds_to_vtt_ts(t: float) -> str:
    t = max(0.0, t)
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return f"{h:02d}:{m:02d}:{s:06.3f}"


def write_vtt(segments: list[dict], out_path: str) -> None:
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("WEBVTT\n\n")
        for seg in segments:
            f.write(f"{_seconds_to_vtt_ts(seg['start'])} --> {_seconds_to_vtt_ts(seg['end'])}\n")
            f.write(seg["text"].strip() + "\n\n")


def write_review_json(segments: list[dict], out_path: str) -> None:
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(segments, f, indent=2)


def _confidence_from_logprob(avg_logprob: float) -> float:
    # avg_logprob is a per-token log-probability (typically 0 to about -1.5
    # for normal speech); exp() maps it back to roughly a 0-1 probability,
    # which we report as a 0-100 confidence score for review.html to flag.
    return round(max(0.0, min(1.0, math.exp(avg_logprob))) * 100, 1)


# --------------------------------------------------------------------------
# Audio extraction + transcription backends
# --------------------------------------------------------------------------

def extract_audio(video_path: str, out_wav: str) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-i", video_path, "-vn", "-ac", "1", "-ar", "16000", out_wav],
        check=True, capture_output=True,
    )


def _extract_audio_slice(wav_path: str, start: float, end: float, out_path: str) -> None:
    """Pulls out just one segment's [start, end) window from an already-
    extracted wav, at the same format extract_audio produces (16kHz mono)
    -- used by the mixed-language recheck pass below to independently
    re-examine one segment's audio in isolation."""
    subprocess.run(
        ["ffmpeg", "-y", "-i", wav_path,
         "-ss", f"{max(0.0, start):.3f}", "-to", f"{max(0.0, end):.3f}",
         "-ac", "1", "-ar", "16000", out_path],
        check=True, capture_output=True,
    )


# Segments shorter than this aren't re-checked for language at all -- too
# little audio for language identification to be reliable on its own
# (a two-word segment can look like almost anything).
MIN_RECHECK_SEGMENT_DURATION = 0.5

# How confident faster-whisper needs to be in a segment's own,
# independently-detected language before that segment's text gets
# overwritten and flagged as a mismatch -- guards against acting on a
# shaky read of a short/noisy slice.
LANGUAGE_MISMATCH_MIN_PROBABILITY = 0.6


def _recheck_segment_languages_local(model, wav_path: str, segments: list[dict],
                                      dominant_language: str, task: str) -> int:
    """For each segment, re-transcribes just that slice of audio on its own
    -- letting Whisper independently auto-detect *that slice's* language,
    the same mechanism already used for the whole-file pass -- and compares
    it against `dominant_language`. Where a segment's own audio clearly
    decodes as a different language, its text is replaced with the
    freshly-decoded (correctly-languaged) version and it's flagged, rather
    than being left decoded under an assumption (the dominant language)
    that never actually applied to that slice. Mutates `segments` in
    place (setting "language" and "language_mismatch" on every one);
    returns how many were flagged.
    """
    for seg in segments:
        seg["language"] = dominant_language
        seg["language_mismatch"] = False

    flagged = 0
    tmp_dir = tempfile.mkdtemp(prefix="lang_recheck_")
    try:
        slice_wav = str(Path(tmp_dir) / "slice.wav")
        for seg in segments:
            if seg["end"] - seg["start"] < MIN_RECHECK_SEGMENT_DURATION:
                continue
            _extract_audio_slice(wav_path, seg["start"], seg["end"], slice_wav)
            raw_sub_segments, sub_info = model.transcribe(slice_wav, beam_size=5, task=task)
            sub_segments = list(raw_sub_segments)
            if (sub_info.language != dominant_language
                    and sub_info.language_probability >= LANGUAGE_MISMATCH_MIN_PROBABILITY
                    and sub_segments):
                new_text = " ".join(s.text.strip() for s in sub_segments).strip()
                if new_text:
                    seg["text"] = new_text
                    seg["language"] = sub_info.language
                    seg["language_mismatch"] = True
                    seg["confidence"] = _confidence_from_logprob(
                        sum(s.avg_logprob for s in sub_segments) / len(sub_segments)
                    )
                    flagged += 1
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return flagged


def _recheck_segment_languages_openai(wav_path: str, segments: list[dict],
                                       dominant_language: str, task: str, api_key: str) -> int:
    """Same idea as _recheck_segment_languages_local, but against the
    OpenAI API: re-POSTs each segment's own audio slice independently and
    compares the language it comes back with. Note OpenAI's response
    reports language as a name (e.g. "english"), not the ISO code
    faster-whisper uses (e.g. "en") -- that's fine here since comparisons
    only ever happen within one backend's own results, never across
    backends."""
    import requests

    flagged = 0
    endpoint = "translations" if task == "translate" else "transcriptions"
    tmp_dir = tempfile.mkdtemp(prefix="lang_recheck_openai_")
    try:
        slice_wav = str(Path(tmp_dir) / "slice.wav")
        for seg in segments:
            seg["language"] = dominant_language
            seg["language_mismatch"] = False
            if seg["end"] - seg["start"] < MIN_RECHECK_SEGMENT_DURATION:
                continue
            _extract_audio_slice(wav_path, seg["start"], seg["end"], slice_wav)
            with open(slice_wav, "rb") as f:
                resp = requests.post(
                    f"https://api.openai.com/v1/audio/{endpoint}",
                    headers={"Authorization": f"Bearer {api_key}"},
                    files={"file": ("slice.wav", f, "audio/wav")},
                    data={"model": "whisper-1", "response_format": "verbose_json"},
                    timeout=120,
                )
            resp.raise_for_status()
            data = resp.json()
            sub_language = data.get("language")
            sub_text = (data.get("text") or "").strip()
            if sub_language and sub_language != dominant_language and sub_text:
                seg["text"] = sub_text
                seg["language"] = sub_language
                seg["language_mismatch"] = True
                flagged += 1
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return flagged


def ensure_multilingual_model_size(model_size: str) -> str:
    """faster-whisper's ".en" model sizes (tiny.en/base.en/small.en/medium.en)
    are English-only -- they can't even recognize other languages, let alone
    translate them. Translation needs a multilingual model, so this just
    drops the ".en" suffix if present (large-v3 has no ".en" variant to begin
    with and passes through unchanged)."""
    return model_size[:-3] if model_size.endswith(".en") else model_size


def transcribe_local(wav_path: str, model_size: str = "small.en", translate: bool = False,
                      detect_mixed_languages: bool = False) -> list[dict]:
    """Free, offline. `pip install faster-whisper` first.

    translate=True switches Whisper's own `task` from "transcribe" to
    "translate": it auto-detects the spoken language and writes the
    output directly as English text (a translation), instead of a
    transcript in the original language. Note: an *.en model (the
    default sizes above) only understands English speech, so translating
    a non-English video needs a multilingual model size (drop the ".en",
    e.g. "small" instead of "small.en") -- the web app and CLI both
    enforce this automatically when --translate/translate is set.

    detect_mixed_languages=True adds a second pass that independently
    re-checks each segment's own audio and fixes+flags any that turn out
    to be in a different language than the rest of the file -- see the
    module docstring and _recheck_segment_languages_local for why. Also
    needs a multilingual model, same reason as translate above.
    """
    from faster_whisper import WhisperModel

    task = "translate" if translate else "transcribe"
    if translate or detect_mixed_languages:
        model_size = ensure_multilingual_model_size(model_size)
    model = WhisperModel(model_size, device="cpu", compute_type="int8")
    raw_segments, info = model.transcribe(wav_path, beam_size=5, task=task)
    dominant_language = info.language
    print(f"  detected language: {info.language} (p={info.language_probability:.2f})")

    segments = []
    for seg in raw_segments:
        segments.append({
            "start": seg.start,
            "end": seg.end,
            "text": seg.text.strip(),
            "confidence": _confidence_from_logprob(seg.avg_logprob),
            "no_speech_prob": round(seg.no_speech_prob, 3),
        })

    if detect_mixed_languages and segments:
        flagged = _recheck_segment_languages_local(model, wav_path, segments, dominant_language, task)
        if flagged:
            print(f"  {flagged} segment(s) detected in a different language than "
                  f"the rest of the video ('{dominant_language}') -- re-transcribed "
                  f"and flagged for review.")

    return segments


def transcribe_openai(wav_path: str, translate: bool = False,
                       detect_mixed_languages: bool = False) -> list[dict]:
    """Needs an OpenAI API key -- either OPENAI_API_KEY in the environment,
    or one saved from the web app's settings panel. Usually more accurate,
    especially on accents/jargon (roughly $0.006/minute of audio at the
    time this was written -- check platform.openai.com/docs/pricing for
    current rates).

    translate=True hits OpenAI's /translations endpoint instead of
    /transcriptions -- same model, same cost, but it always writes the
    result as English text regardless of the spoken language, same idea
    as faster-whisper's translate task locally.

    detect_mixed_languages=True re-checks (and re-POSTs) each segment's
    own audio individually against the same endpoint, same idea as the
    local engine's equivalent -- note this means one extra API call per
    segment, so it does add real, if small, extra cost."""
    import requests
    import config_store

    api_key = config_store.get_openai_api_key()
    if not api_key:
        raise RuntimeError(
            "No OpenAI API key set -- either export OPENAI_API_KEY, or enter "
            "one in the web app's Voice & transcription settings panel."
        )

    endpoint = "translations" if translate else "transcriptions"
    with open(wav_path, "rb") as f:
        resp = requests.post(
            f"https://api.openai.com/v1/audio/{endpoint}",
            headers={"Authorization": f"Bearer {api_key}"},
            files={"file": (Path(wav_path).name, f, "audio/wav")},
            data={"model": "whisper-1", "response_format": "verbose_json"},
            timeout=300,
        )
    resp.raise_for_status()
    data = resp.json()
    dominant_language = data.get("language")

    segments = []
    for seg in data.get("segments", []):
        segments.append({
            "start": seg["start"],
            "end": seg["end"],
            "text": seg["text"].strip(),
            "confidence": _confidence_from_logprob(seg.get("avg_logprob", 0.0)),
            "no_speech_prob": round(seg.get("no_speech_prob", 0.0), 3),
        })

    if detect_mixed_languages and segments and dominant_language:
        task = "translate" if translate else "transcribe"
        flagged = _recheck_segment_languages_openai(
            wav_path, segments, dominant_language, task, api_key,
        )
        if flagged:
            print(f"  {flagged} segment(s) detected in a different language than "
                  f"the rest of the video ('{dominant_language}') -- re-transcribed "
                  f"and flagged for review.")

    return segments


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser(description="Generate captions from a local video's audio.")
    ap.add_argument("video", help="path to your local video file")
    ap.add_argument("-o", "--output", default=None,
                     help="output .vtt path (default: <video-name>.vtt next to the video)")
    ap.add_argument("--engine", choices=["local", "openai"], default="local",
                     help="local = free/offline via faster-whisper (default); "
                          "openai = needs OPENAI_API_KEY, usually more accurate")
    ap.add_argument("--model", default="small.en",
                     help="faster-whisper model size for --engine local: "
                          "tiny.en/base.en/small.en/medium.en/large-v3 "
                          "(bigger = slower to run, more accurate)")
    ap.add_argument("--translate", action="store_true",
                     help="write captions as an English translation instead of a "
                          "transcript, regardless of the spoken language -- no need "
                          "to say which language the source is in")
    ap.add_argument("--detect-mixed-languages", action="store_true",
                     help="for videos that switch languages partway through: "
                          "independently re-checks each segment's own audio and "
                          "re-transcribes+flags any that turn out to be in a "
                          "different language than the rest of the file")
    args = ap.parse_args()

    video_path = Path(args.video)
    if not video_path.exists():
        sys.exit(f"File not found: {video_path}")

    out_vtt = Path(args.output) if args.output else video_path.with_suffix(".vtt")
    out_review = Path(str(out_vtt.with_suffix("")) + ".review.json")

    import shutil as _shutil
    if _shutil.which("ffmpeg") is None:
        sys.exit("'ffmpeg' not found on PATH -- see README.md for setup.")
    if args.engine == "local":
        try:
            import faster_whisper  # noqa: F401
        except ImportError:
            sys.exit("faster-whisper not installed -- `pip install faster-whisper` "
                      "(or use --engine openai). See README.md.")

    wav_path = str(video_path.with_suffix("")) + ".transcribe.wav"
    print("Step 1/2: extracting audio...")
    extract_audio(str(video_path), wav_path)

    verb = "translating" if args.translate else "transcribing"
    print(f"Step 2/2: {verb} with '{args.engine}'...")
    if args.engine == "local":
        segments = transcribe_local(wav_path, args.model, translate=args.translate,
                                     detect_mixed_languages=args.detect_mixed_languages)
    else:
        segments = transcribe_openai(wav_path, translate=args.translate,
                                      detect_mixed_languages=args.detect_mixed_languages)

    Path(wav_path).unlink(missing_ok=True)

    if not segments:
        sys.exit("No speech detected in this file.")

    write_vtt(segments, str(out_vtt))
    write_review_json(segments, str(out_review))

    flagged = [s for s in segments if s["confidence"] < 55 or s.get("language_mismatch")]
    print(f"\nWrote {len(segments)} segments to {out_vtt}")
    print(f"Review data written to {out_review}")
    if flagged:
        print(f"{len(flagged)} segment(s) flagged (low-confidence and/or a "
              f"different detected language) -- open review.html and check "
              f"those against the audio before dubbing.")
    print("\nNext: open review.html, load this video + the .review.json, "
          "fix anything wrong, export the corrected .vtt, then run:\n"
          f"  python3 redub.py --video {video_path} --captions <corrected>.vtt -o out.mp4")


if __name__ == "__main__":
    main()
