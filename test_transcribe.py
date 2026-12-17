import json
import math
from unittest.mock import patch, MagicMock

from transcribe import (
    write_vtt, write_review_json, _confidence_from_logprob, _seconds_to_vtt_ts,
    ensure_multilingual_model_size, transcribe_local, transcribe_openai,
)
from captions import parse_captions

SAMPLE_SEGMENTS = [
    {"start": 0.0, "end": 2.35, "text": "so today we're going to talk about docker",
     "confidence": 91.2, "no_speech_prob": 0.01},
    {"start": 2.35, "end": 5.9, "text": "and how containers actually isolate processes",
     "confidence": 63.4, "no_speech_prob": 0.02},
    {"start": 6.5, "end": 9.1, "text": "kubernetes orchestrates all of this for you",
     "confidence": 41.0, "no_speech_prob": 0.15},
]


def test_confidence_math_sane_range():
    # avg_logprob near 0 (very confident) -> high score
    assert _confidence_from_logprob(-0.05) > 90
    # avg_logprob strongly negative (low confidence) -> low score
    assert _confidence_from_logprob(-2.5) < 15
    # never goes outside [0, 100]
    assert 0 <= _confidence_from_logprob(-50) <= 100
    assert 0 <= _confidence_from_logprob(5) <= 100
    print("confidence math OK")


def test_vtt_timestamp_formatting():
    assert _seconds_to_vtt_ts(0) == "00:00:00.000"
    assert _seconds_to_vtt_ts(65.5) == "00:01:05.500"
    assert _seconds_to_vtt_ts(3661.25) == "01:01:01.250"
    print("timestamp formatting OK")


def test_write_vtt_roundtrips_through_caption_parser():
    out_path = "/tmp/transcribed_test.vtt"
    write_vtt(SAMPLE_SEGMENTS, out_path)

    with open(out_path) as f:
        raw = f.read()
    assert raw.startswith("WEBVTT")

    parsed = parse_captions(raw)
    assert len(parsed) == len(SAMPLE_SEGMENTS), parsed

    for original, seg in zip(SAMPLE_SEGMENTS, parsed):
        assert abs(seg.start - original["start"]) < 0.001
        assert abs(seg.end - original["end"]) < 0.001
        assert seg.text == original["text"]

    print("write_vtt -> parse_captions roundtrip OK:", parsed)


def test_write_review_json_preserves_confidence():
    out_path = "/tmp/transcribed_test.review.json"
    write_review_json(SAMPLE_SEGMENTS, out_path)
    with open(out_path) as f:
        loaded = json.load(f)
    assert loaded == SAMPLE_SEGMENTS
    low_conf = [s for s in loaded if s["confidence"] < 55]
    assert len(low_conf) == 1 and "kubernetes" in low_conf[0]["text"]
    print("review.json roundtrip OK, low-confidence flag correctly identifies the shaky segment")


def test_ensure_multilingual_model_size_strips_en_suffix():
    assert ensure_multilingual_model_size("small.en") == "small"
    assert ensure_multilingual_model_size("tiny.en") == "tiny"
    assert ensure_multilingual_model_size("medium.en") == "medium"
    assert ensure_multilingual_model_size("base.en") == "base"
    # already-multilingual sizes pass through unchanged
    assert ensure_multilingual_model_size("large-v3") == "large-v3"
    assert ensure_multilingual_model_size("small") == "small"
    print("ensure_multilingual_model_size OK")


class _FakeWhisperInfo:
    def __init__(self, language="en", language_probability=0.99):
        self.language = language
        self.language_probability = language_probability


class _FakeWhisperSegment:
    def __init__(self, start, end, text, avg_logprob=-0.1, no_speech_prob=0.01):
        self.start = start
        self.end = end
        self.text = text
        self.avg_logprob = avg_logprob
        self.no_speech_prob = no_speech_prob


def _install_fake_faster_whisper(captured, detected_language="es"):
    """faster-whisper isn't installed in this sandbox, and transcribe_local
    does `from faster_whisper import WhisperModel` *inside* the function --
    so the only way to intercept it is to hand it a fake module via
    sys.modules, same trick used for other heavy-optional-dep tests in this
    project (see test_voice_clone.py for the coqui-tts equivalent)."""
    import sys
    import types

    class FakeWhisperModel:
        def __init__(self, model_size, device="cpu", compute_type="int8"):
            captured["model_size"] = model_size

        def transcribe(self, wav_path, beam_size=5, task="transcribe"):
            captured["task"] = task
            return (
                [_FakeWhisperSegment(0.0, 1.2, "hola mundo" if task == "transcribe" else "hello world")],
                _FakeWhisperInfo(language=detected_language),
            )

    fake_module = types.ModuleType("faster_whisper")
    fake_module.WhisperModel = FakeWhisperModel
    sys.modules["faster_whisper"] = fake_module


def test_transcribe_local_translate_uses_translate_task_and_multilingual_model():
    import sys

    captured = {}
    _install_fake_faster_whisper(captured)
    try:
        segments = transcribe_local("/tmp/whatever.wav", model_size="small.en", translate=True)
    finally:
        sys.modules.pop("faster_whisper", None)

    assert captured["task"] == "translate"
    # a ".en" (English-only) model can't translate other languages -- the
    # ".en" suffix should have been stripped down to the multilingual model.
    assert captured["model_size"] == "small", captured["model_size"]
    assert segments[0]["text"] == "hello world"
    print("transcribe_local(translate=True): translate task + multilingual model OK")


def test_transcribe_local_no_translate_keeps_en_model_and_transcribe_task():
    import sys

    captured = {}
    _install_fake_faster_whisper(captured)
    try:
        segments = transcribe_local("/tmp/whatever.wav", model_size="small.en", translate=False)
    finally:
        sys.modules.pop("faster_whisper", None)

    assert captured["task"] == "transcribe"
    # translate=False should leave the requested (possibly ".en") model alone.
    assert captured["model_size"] == "small.en", captured["model_size"]
    assert segments[0]["text"] == "hola mundo"
    print("transcribe_local(translate=False): transcribe task + model size unchanged OK")


class _FakeOpenAIResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


def test_transcribe_openai_translate_hits_translations_endpoint():
    import config_store

    captured = {}

    def fake_post(url, headers=None, files=None, data=None, timeout=None):
        captured["url"] = url
        return _FakeOpenAIResponse({"segments": [
            {"start": 0.0, "end": 1.2, "text": "hello world",
             "avg_logprob": -0.1, "no_speech_prob": 0.01},
        ]})

    with open("/tmp/openai_translate_test.wav", "wb") as f:
        f.write(b"RIFF....WAVEfmt ")

    with patch.object(config_store, "get_openai_api_key", return_value="sk-fake"), \
         patch("requests.post", side_effect=fake_post):
        segments = transcribe_openai("/tmp/openai_translate_test.wav", translate=True)

    assert captured["url"] == "https://api.openai.com/v1/audio/translations", captured["url"]
    assert segments[0]["text"] == "hello world"
    print("transcribe_openai(translate=True) hits /translations endpoint OK")


def test_detect_mixed_languages_local_flags_and_fixes_mismatched_segment():
    import sys
    import subprocess
    import types

    # Real audio needed so _extract_audio_slice's ffmpeg call has something
    # to actually slice -- the fake WhisperModel below never looks at its
    # content, so what's in it doesn't matter.
    real_wav = "/tmp/mixed_lang_test_source.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=220:duration=10:sample_rate=16000",
         "-ac", "1", real_wav],
        capture_output=True, check=True,
    )

    segments_in = [
        {"start": 0.0, "end": 2.0, "text": "english line one"},
        {"start": 2.0, "end": 4.0, "text": "garbled guess for a spanish line"},
        {"start": 4.0, "end": 6.0, "text": "english line three"},
        {"start": 6.0, "end": 6.2, "text": "uh"},  # too short (< 0.5s) to recheck
    ]
    call_log = []

    class FakeInfo:
        def __init__(self, language, probability):
            self.language = language
            self.language_probability = probability

    class FakeSegment:
        def __init__(self, start, end, text, avg_logprob=-0.1, no_speech_prob=0.01):
            self.start, self.end, self.text = start, end, text
            self.avg_logprob, self.no_speech_prob = avg_logprob, no_speech_prob

    class FakeWhisperModel:
        def __init__(self, model_size, device="cpu", compute_type="int8"):
            pass

        def transcribe(self, wav_path, beam_size=5, task="transcribe"):
            call_log.append(wav_path)
            call_index = len(call_log)
            if call_index == 1:  # main, whole-file pass
                return (
                    [FakeSegment(s["start"], s["end"], s["text"]) for s in segments_in],
                    FakeInfo("en", 0.97),
                )
            if call_index == 2:  # recheck of segment 0 (really English) -- no mismatch
                return ([FakeSegment(0, 2, "english line one")], FakeInfo("en", 0.95))
            if call_index == 3:  # recheck of segment 1 -- actually Spanish, confidently so
                return ([FakeSegment(2, 4, "linea real en espanol")], FakeInfo("es", 0.85))
            if call_index == 4:  # recheck of segment 2 (really English) -- no mismatch
                return ([FakeSegment(4, 6, "english line three")], FakeInfo("en", 0.93))
            raise AssertionError(f"unexpected extra transcribe() call #{call_index}: {wav_path}")

    fake_module = types.ModuleType("faster_whisper")
    fake_module.WhisperModel = FakeWhisperModel
    sys.modules["faster_whisper"] = fake_module
    try:
        segments = transcribe_local(real_wav, model_size="small", translate=False,
                                     detect_mixed_languages=True)
    finally:
        sys.modules.pop("faster_whisper", None)

    # exactly 1 main-pass call + 3 rechecks (segment 3 skipped for being too short)
    assert len(call_log) == 4, call_log

    assert segments[0]["language"] == "en" and segments[0]["language_mismatch"] is False
    assert segments[0]["text"] == "english line one"

    assert segments[1]["language"] == "es" and segments[1]["language_mismatch"] is True
    assert segments[1]["text"] == "linea real en espanol"
    assert segments[1]["confidence"] > 80  # recomputed from the recheck's avg_logprob

    assert segments[2]["language"] == "en" and segments[2]["language_mismatch"] is False
    assert segments[2]["text"] == "english line three"

    # too-short segment: never rechecked, keeps its original text, still
    # gets tagged with the dominant language and mismatch=False by default
    assert segments[3]["language"] == "en" and segments[3]["language_mismatch"] is False
    assert segments[3]["text"] == "uh"

    print("detect_mixed_languages (local): flags+fixes the genuinely "
          "mismatched segment, leaves same-language and too-short segments alone OK")


def test_detect_mixed_languages_openai_flags_and_fixes_mismatched_segment():
    import config_store

    real_wav = "/tmp/mixed_lang_test_source_openai.wav"
    __import__("subprocess").run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=220:duration=10:sample_rate=16000",
         "-ac", "1", real_wav],
        capture_output=True, check=True,
    )

    main_response = {
        "language": "english",
        "segments": [
            {"start": 0.0, "end": 2.0, "text": "english line one", "avg_logprob": -0.1, "no_speech_prob": 0.01},
            {"start": 2.0, "end": 4.0, "text": "garbled guess", "avg_logprob": -0.5, "no_speech_prob": 0.02},
            {"start": 4.0, "end": 4.2, "text": "uh", "avg_logprob": -0.5, "no_speech_prob": 0.3},
        ],
    }
    call_log = []

    def fake_post(url, headers=None, files=None, data=None, timeout=None):
        call_log.append(url)
        call_index = len(call_log)
        if call_index == 1:  # main, whole-file pass
            return _FakeOpenAIResponse(main_response)
        if call_index == 2:  # recheck of segment 0 (really English) -- no mismatch
            return _FakeOpenAIResponse({"language": "english", "text": "english line one"})
        if call_index == 3:  # recheck of segment 1 -- actually Spanish
            return _FakeOpenAIResponse({"language": "spanish", "text": "linea en espanol"})
        raise AssertionError(f"unexpected extra requests.post call #{call_index}: {url}")

    with patch.object(config_store, "get_openai_api_key", return_value="sk-fake"), \
         patch("requests.post", side_effect=fake_post):
        segments = transcribe_openai(real_wav, translate=False, detect_mixed_languages=True)

    # 1 main call + 1 recheck (segment 0 skipped? no -- both non-short
    # segments get rechecked; the 3rd segment is too short and skipped)
    assert len(call_log) == 3, call_log  # main + recheck(seg0) + recheck(seg1)

    assert segments[0]["language"] == "english" and segments[0]["language_mismatch"] is False
    assert segments[1]["language"] == "spanish" and segments[1]["language_mismatch"] is True
    assert segments[1]["text"] == "linea en espanol"
    assert segments[2]["language"] == "english" and segments[2]["language_mismatch"] is False
    assert segments[2]["text"] == "uh"  # too short (0.2s), never rechecked

    print("detect_mixed_languages (openai): flags+fixes the mismatched "
          "segment via a real per-segment API round trip OK")


def test_transcribe_openai_no_translate_hits_transcriptions_endpoint():
    import config_store

    captured = {}

    def fake_post(url, headers=None, files=None, data=None, timeout=None):
        captured["url"] = url
        return _FakeOpenAIResponse({"segments": []})

    with open("/tmp/openai_transcribe_test.wav", "wb") as f:
        f.write(b"RIFF....WAVEfmt ")

    with patch.object(config_store, "get_openai_api_key", return_value="sk-fake"), \
         patch("requests.post", side_effect=fake_post):
        transcribe_openai("/tmp/openai_transcribe_test.wav", translate=False)

    assert captured["url"] == "https://api.openai.com/v1/audio/transcriptions", captured["url"]
    print("transcribe_openai(translate=False) hits /transcriptions endpoint OK")


if __name__ == "__main__":
    test_confidence_math_sane_range()
    test_vtt_timestamp_formatting()
    test_write_vtt_roundtrips_through_caption_parser()
    test_write_review_json_preserves_confidence()
    test_ensure_multilingual_model_size_strips_en_suffix()
    test_transcribe_local_translate_uses_translate_task_and_multilingual_model()
    test_transcribe_local_no_translate_keeps_en_model_and_transcribe_task()
    test_transcribe_openai_translate_hits_translations_endpoint()
    test_transcribe_openai_no_translate_hits_transcriptions_endpoint()
    test_detect_mixed_languages_local_flags_and_fixes_mismatched_segment()
    test_detect_mixed_languages_openai_flags_and_fixes_mismatched_segment()
    print("\nALL TRANSCRIBE TESTS PASSED")
