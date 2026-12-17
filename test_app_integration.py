"""
End-to-end test of the real app.py HTTP server: starts it for real on a
loopback port and drives it with actual HTTP requests (via `requests`),
covering both flows:

  Path A: video + captions provided upfront -> straight to dubbing.
  Path B: video only -> (mocked) transcription -> awaiting_review ->
          continue -> dubbing.

TTS and transcription are monkeypatched to synthetic/fake implementations
since Piper/faster-whisper can't install in this sandbox -- this test is
about proving the *server and job wiring* work, not the model quality.
"""
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import requests

import app as appmod
import config_store
import redub
import transcribe as transcribe_mod
import voice_clone

SR = 24000


def fake_tts(text, out_wav, voice=None):
    duration = max(0.3, len(text) * 0.05)
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi",
         "-i", f"sine=frequency=300:duration={duration}:sample_rate={SR}", out_wav],
        capture_output=True, check=True,
    )


def slow_fake_tts(text, out_wav, voice=None):
    # same as fake_tts but with an artificial pause, so the status-polling
    # test below has time to observe multiple distinct progress snapshots
    # instead of racing straight past them.
    time.sleep(0.2)
    fake_tts(text, out_wav, voice)


def fake_transcribe_local(wav_path, model_size="small.en", translate=False, detect_mixed_languages=False):
    # stand-in for faster-whisper: a couple of segments with one flagged
    # low-confidence, to exercise the review UI's flagging logic too.
    # `translate` is accepted (and ignored) since app.py always passes it
    # as a kwarg now -- real translate-mode behavior is covered separately
    # in test_transcribe.py.
    return [
        {"start": 0.5, "end": 3.0, "text": "so today we are going to talk about docker",
         "confidence": 92.0, "no_speech_prob": 0.01},
        {"start": 3.5, "end": 7.0, "text": "and how kubernetes schedules containers",
         "confidence": 41.0, "no_speech_prob": 0.05},
        {"start": 7.5, "end": 12.1, "text": "lets look at a quick example now",
         "confidence": 88.0, "no_speech_prob": 0.02},
    ]


def fake_transcribe_local_language_mismatch(wav_path, model_size="small.en", translate=False,
                                             detect_mixed_languages=False):
    # every segment is high-confidence, but one carries a language_mismatch
    # flag (as if detect_mixed_languages's recheck pass already ran and
    # found+fixed it) -- exercises app.py's flagging logic broadening
    # beyond just low confidence, independent of transcribe.py's own
    # recheck implementation (covered separately in test_transcribe.py).
    return [
        {"start": 0.5, "end": 3.0, "text": "so today we are going to talk about docker",
         "confidence": 92.0, "no_speech_prob": 0.01, "language": "en", "language_mismatch": False},
        {"start": 3.5, "end": 7.0, "text": "linea real en espanol, ya corregida",
         "confidence": 90.0, "no_speech_prob": 0.02, "language": "es", "language_mismatch": True},
        {"start": 7.5, "end": 12.1, "text": "lets look at a quick example now",
         "confidence": 88.0, "no_speech_prob": 0.02, "language": "en", "language_mismatch": False},
    ]


def fake_transcribe_local_all_confident(wav_path, model_size="small.en", translate=False, detect_mixed_languages=False):
    # every segment above the 55-confidence flag threshold -- exercises the
    # auto-continue path (skip the review screen, go straight to dubbing).
    return [
        {"start": 0.5, "end": 3.0, "text": "so today we are going to talk about docker",
         "confidence": 92.0, "no_speech_prob": 0.01},
        {"start": 3.5, "end": 7.0, "text": "and how kubernetes schedules containers",
         "confidence": 81.0, "no_speech_prob": 0.02},
        {"start": 7.5, "end": 12.1, "text": "lets look at a quick example now",
         "confidence": 88.0, "no_speech_prob": 0.02},
    ]


def start_server():
    server = appmod.find_server(0)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server, port


def wait_for_state(base, job_id, targets, timeout=60):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        r = requests.get(f"{base}/api/jobs/{job_id}/status")
        data = r.json()
        last = data
        if data["state"] in targets:
            return data
        if data["state"] == "error":
            raise AssertionError(f"job errored: {data.get('error')}")
        time.sleep(0.3)
    raise AssertionError(f"timed out waiting for {targets}, last state: {last}")


def wait_for_state_collecting_progress(base, job_id, targets, timeout=60):
    """Same as wait_for_state, but also returns every distinct `progress`
    snapshot observed along the way, for testing the progress-bar data."""
    deadline = time.time() + timeout
    seen_progress = []
    last = None
    while time.time() < deadline:
        r = requests.get(f"{base}/api/jobs/{job_id}/status")
        data = r.json()
        last = data
        if data.get("progress") and (not seen_progress or seen_progress[-1] != data["progress"]):
            seen_progress.append(data["progress"])
        if data["state"] in targets:
            return data, seen_progress
        if data["state"] == "error":
            raise AssertionError(f"job errored: {data.get('error')}")
        time.sleep(0.1)
    raise AssertionError(f"timed out waiting for {targets}, last state: {last}")


def probe_frames_and_duration(path_bytes, tmp_path):
    with open(tmp_path, "wb") as f:
        f.write(path_bytes)
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0",
         "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", tmp_path],
        capture_output=True, text=True, check=True,
    )
    frames = int(out.stdout.strip())
    out2 = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", tmp_path],
        capture_output=True, text=True, check=True,
    )
    duration = float(out2.stdout.strip())
    return frames, duration


def test_path_a_video_and_captions_provided():
    redub.TTS_BACKENDS["test"] = fake_tts
    server, port = start_server()
    base = f"http://127.0.0.1:{port}"

    with open("/tmp/real_it.mp4", "rb") as f:
        video_bytes = f.read()
    captions_text = (
        "WEBVTT\n\n"
        "00:00:00.500 --> 00:00:03.000\nso today we are going to talk about kubernetes\n\n"
        "00:00:03.500 --> 00:00:07.000\nand how it schedules containers across nodes\n\n"
        "00:00:07.500 --> 00:00:12.100\nlets look at a quick example now\n\n"
    )

    r = requests.post(f"{base}/api/jobs")
    job_id = r.json()["job_id"]

    requests.put(f"{base}/api/jobs/{job_id}/video",
                 data=video_bytes, headers={"X-Filename": "real_it.mp4"})
    requests.put(f"{base}/api/jobs/{job_id}/captions",
                 data=captions_text.encode(), headers={"X-Filename": "captions.vtt"})

    r = requests.post(f"{base}/api/jobs/{job_id}/start", json={"tts": "test"})
    assert r.json()["ok"] is True

    data = wait_for_state(base, job_id, {"done"})
    assert data["state"] == "done"

    r = requests.get(f"{base}/api/jobs/{job_id}/result")
    assert r.status_code == 200
    assert r.headers["Content-Type"] == "video/mp4"

    src_frames, src_dur = probe_frames_and_duration(video_bytes, "/tmp/app_src_a.mp4")
    out_frames, out_dur = probe_frames_and_duration(r.content, "/tmp/app_out_a.mp4")
    assert out_frames >= src_frames, (src_frames, out_frames)
    assert abs(out_dur - src_dur) < 0.2, (src_dur, out_dur)

    r_dl = requests.get(f"{base}/api/jobs/{job_id}/result?download=1")
    assert "attachment" in r_dl.headers.get("Content-Disposition", "")

    server.shutdown()
    print(f"path A (captions provided) OK -- {out_frames} frames "
          f"(source had {src_frames}), duration {out_dur:.2f}s")


def test_progress_field_reported():
    # Verifies the structured {step, total, label} progress data the
    # progress bar consumes actually flows through /status correctly,
    # tracking redub.py's real "Step X/5" sequence.
    redub.TTS_BACKENDS["slow_test"] = slow_fake_tts
    server, port = start_server()
    base = f"http://127.0.0.1:{port}"

    with open("/tmp/real_it.mp4", "rb") as f:
        video_bytes = f.read()
    captions_text = (
        "WEBVTT\n\n"
        "00:00:00.500 --> 00:00:03.000\nso today we are going to talk about kubernetes\n\n"
        "00:00:03.500 --> 00:00:07.000\nand how it schedules containers across nodes\n\n"
        "00:00:07.500 --> 00:00:12.100\nlets look at a quick example now\n\n"
    )

    r = requests.post(f"{base}/api/jobs")
    job_id = r.json()["job_id"]
    requests.put(f"{base}/api/jobs/{job_id}/video",
                 data=video_bytes, headers={"X-Filename": "real_it.mp4"})
    requests.put(f"{base}/api/jobs/{job_id}/captions",
                 data=captions_text.encode(), headers={"X-Filename": "captions.vtt"})
    requests.post(f"{base}/api/jobs/{job_id}/start", json={"tts": "slow_test"})

    data, seen = wait_for_state_collecting_progress(base, job_id, {"done"})
    assert data["state"] == "done"

    assert len(seen) >= 2, f"expected to observe multiple distinct progress steps, saw: {seen}"
    for p in seen:
        assert isinstance(p["step"], int) and isinstance(p["total"], int)
        assert 0 <= p["step"] <= p["total"]
        assert isinstance(p["label"], str) and p["label"]

    # every step we saw should belong to the known 5-step dub sequence
    totals = {p["total"] for p in seen if p["step"] > 0}
    assert totals == {5}, f"expected all real steps to report total=5, saw totals: {totals}"
    steps_seen = [p["step"] for p in seen if p["step"] > 0]
    assert steps_seen == sorted(steps_seen), f"steps should only move forward, saw: {steps_seen}"

    # estimated-time-remaining: step 3 (synthesis) should report segment
    # sub-progress, and at least one snapshot should carry an ETA string
    # (not the very first segment -- see redub.py's _fmt_duration comment).
    step3_snapshots = [p for p in seen if p["step"] == 3]
    assert step3_snapshots, f"never observed step 3 (synthesis), saw: {seen}"
    assert any(p["sub_total"] for p in step3_snapshots), step3_snapshots
    assert any(p["eta"] for p in step3_snapshots), \
        f"expected at least one step-3 snapshot with an ETA, saw: {step3_snapshots}"

    server.shutdown()
    print(f"progress field OK -- observed {len(seen)} snapshots: {seen}")


def test_path_b_transcribe_then_review_then_dub():
    redub.TTS_BACKENDS["test"] = fake_tts
    transcribe_mod.transcribe_local = fake_transcribe_local  # monkeypatch used by app.py

    server, port = start_server()
    base = f"http://127.0.0.1:{port}"

    with open("/tmp/real_it.mp4", "rb") as f:
        video_bytes = f.read()

    r = requests.post(f"{base}/api/jobs")
    job_id = r.json()["job_id"]

    requests.put(f"{base}/api/jobs/{job_id}/video",
                 data=video_bytes, headers={"X-Filename": "real_it.mp4"})
    # no captions uploaded this time

    r = requests.post(f"{base}/api/jobs/{job_id}/start",
                       json={"tts": "test", "whisper_engine": "local"})
    assert r.json()["ok"] is True

    data = wait_for_state(base, job_id, {"awaiting_review"})
    segments = data["segments"]
    assert len(segments) == 3
    assert any(s["confidence"] < 55 for s in segments), "expected a flagged low-confidence segment"

    # simulate the user correcting the low-confidence line in the review UI
    for s in segments:
        if s["confidence"] < 55:
            s["text"] = "and how kubernetes schedules containers across the cluster"

    r = requests.post(f"{base}/api/jobs/{job_id}/continue",
                       json={"segments": segments, "tts": "test"})
    assert r.json()["ok"] is True

    data = wait_for_state(base, job_id, {"done"})
    assert data["state"] == "done"

    r = requests.get(f"{base}/api/jobs/{job_id}/result")
    assert r.status_code == 200

    src_frames, src_dur = probe_frames_and_duration(video_bytes, "/tmp/app_src_b.mp4")
    out_frames, out_dur = probe_frames_and_duration(r.content, "/tmp/app_out_b.mp4")
    assert out_frames >= src_frames, (src_frames, out_frames)
    assert abs(out_dur - src_dur) < 0.2, (src_dur, out_dur)

    server.shutdown()
    print(f"path B (transcribe -> review -> dub) OK -- {out_frames} frames "
          f"(source had {src_frames}), duration {out_dur:.2f}s")


def test_unknown_job_returns_404():
    server, port = start_server()
    base = f"http://127.0.0.1:{port}"
    r = requests.get(f"{base}/api/jobs/doesnotexist/status")
    assert r.status_code == 404
    server.shutdown()
    print("unknown-job 404 handling OK")


def fake_fetch_video(url, workdir):
    # stand-in for redub.fetch_video: this sandbox has no route to YouTube,
    # so simulate yt-dlp's result by copying the same real mp4 the other
    # tests use into the job's workdir, named the way fetch_video expects.
    from pathlib import Path
    import shutil as _shutil
    dest = Path(workdir) / "source.mp4"
    _shutil.copyfile("/tmp/real_it.mp4", dest)
    return dest


def fake_fetch_captions_found(url, workdir):
    from pathlib import Path
    dest = Path(workdir) / "yt.en.vtt"
    dest.write_text(
        "WEBVTT\n\n"
        "00:00:00.500 --> 00:00:03.000\nso today we are going to talk about kubernetes\n\n"
        "00:00:03.500 --> 00:00:07.000\nand how it schedules containers across nodes\n\n"
        "00:00:07.500 --> 00:00:12.100\nlets look at a quick example now\n\n",
        encoding="utf-8",
    )
    return dest


def fake_fetch_captions_missing(url, workdir):
    raise RuntimeError("No English captions (manual or auto) found for this video.")


def test_youtube_url_with_captions_found():
    # Path: paste a link, no local file, no captions uploaded -- the app
    # should fetch the video AND find captions on YouTube, skipping
    # transcription entirely and going straight to dubbing.
    redub.TTS_BACKENDS["test"] = fake_tts
    appmod.redub.fetch_video = fake_fetch_video
    appmod.redub.fetch_captions = fake_fetch_captions_found

    server, port = start_server()
    base = f"http://127.0.0.1:{port}"

    r = requests.post(f"{base}/api/jobs")
    job_id = r.json()["job_id"]
    # no PUT /video, no PUT /captions -- only a youtube_url in /start
    r = requests.post(f"{base}/api/jobs/{job_id}/start",
                       json={"tts": "test", "youtube_url": "https://www.youtube.com/watch?v=fake123"})
    assert r.json()["ok"] is True

    data = wait_for_state(base, job_id, {"done"})
    assert data["state"] == "done"

    # the new server-side video-streaming endpoint should now work too,
    # since this job's video only ever existed server-side
    r_video = requests.get(f"{base}/api/jobs/{job_id}/video")
    assert r_video.status_code == 200
    assert r_video.headers["Content-Type"] == "video/mp4"
    assert len(r_video.content) > 0

    r = requests.get(f"{base}/api/jobs/{job_id}/result")
    assert r.status_code == 200

    server.shutdown()
    print("YouTube-link path (captions found on YouTube) OK -- "
          f"fetched+dubbed without any upload, {len(r_video.content)} byte source video streamed back")


def test_youtube_url_without_captions_falls_back_to_review():
    # Path: paste a link, but this "video" has no captions on YouTube --
    # should fall back to transcription and land on awaiting_review, same
    # as the local-file no-captions path.
    redub.TTS_BACKENDS["test"] = fake_tts
    transcribe_mod.transcribe_local = fake_transcribe_local
    appmod.redub.fetch_video = fake_fetch_video
    appmod.redub.fetch_captions = fake_fetch_captions_missing

    server, port = start_server()
    base = f"http://127.0.0.1:{port}"

    r = requests.post(f"{base}/api/jobs")
    job_id = r.json()["job_id"]
    r = requests.post(f"{base}/api/jobs/{job_id}/start",
                       json={"tts": "test", "whisper_engine": "local",
                             "youtube_url": "https://www.youtube.com/watch?v=fake456"})
    assert r.json()["ok"] is True

    data = wait_for_state(base, job_id, {"awaiting_review"})
    segments = data["segments"]
    assert len(segments) == 3

    r = requests.post(f"{base}/api/jobs/{job_id}/continue",
                       json={"segments": segments, "tts": "test"})
    assert r.json()["ok"] is True

    data = wait_for_state(base, job_id, {"done"})
    assert data["state"] == "done"

    server.shutdown()
    print("YouTube-link path (no captions on YouTube -> transcribe -> review) OK")


def test_start_with_no_video_and_no_url_rejected():
    server, port = start_server()
    base = f"http://127.0.0.1:{port}"
    r = requests.post(f"{base}/api/jobs")
    job_id = r.json()["job_id"]
    r = requests.post(f"{base}/api/jobs/{job_id}/start", json={"tts": "test"})
    assert r.status_code == 400
    assert r.json()["ok"] is False
    server.shutdown()
    print("start with neither video nor youtube_url correctly rejected OK")


def test_index_page_served():
    server, port = start_server()
    base = f"http://127.0.0.1:{port}"
    r = requests.get(f"{base}/")
    assert r.status_code == 200
    assert "Dubstitute" in r.text
    assert "{{VERSION}}" not in r.text  # template placeholders must be substituted
    assert "{{PIPER_VOICES_JSON}}" not in r.text
    assert "{{OPENAI_VOICES_JSON}}" not in r.text
    assert "en_US-lessac-medium" in r.text  # curated voice list actually made it in
    assert "onyx" in r.text
    assert "dropVideo" in r.text
    assert "youtubeUrlInput" in r.text
    # Bryce first in the injected PIPER_VOICES list -> the <select> the
    # browser builds from it auto-selects Bryce as the default.
    assert r.text.index("en_US-bryce-medium") < r.text.index("en_US-lessac-medium")
    # medium.en marked as the selected default whisper model
    assert '<option value="medium.en" selected>' in r.text
    assert '<option value="small.en" selected>' not in r.text
    server.shutdown()
    print("index page serving OK")


def test_sanitize_voice_clamps_incompatible_choices():
    # defense-in-depth check backing the "only compatible voice changes"
    # requirement -- the dropdown already restricts this in the UI, but the
    # server shouldn't trust it blindly either.
    assert appmod._sanitize_voice("piper", "not_a_real_voice") is None
    assert appmod._sanitize_voice("piper", "en_US-amy-medium") == "en_US-amy-medium"
    assert appmod._sanitize_voice("piper", None) is None
    assert appmod._sanitize_voice("openai", "totally-fake-voice") is None
    assert appmod._sanitize_voice("openai", "nova") == "nova"
    # ElevenLabs voice_ids are per-account/opaque -- nothing to validate against
    assert appmod._sanitize_voice("elevenlabs", "anything-goes-here") == "anything-goes-here"
    print("voice sanitize OK")


def failing_tts(text, out_wav, voice=None):
    raise RuntimeError("simulated TTS failure")


def test_retry_after_dub_failure_does_not_redo_captions_or_video():
    # Path A (captions provided upfront): dubbing fails outright. Retrying
    # with a working backend should go straight back into dubbing --
    # without needing the video/captions re-uploaded.
    redub.TTS_BACKENDS["flaky"] = failing_tts
    server, port = start_server()
    base = f"http://127.0.0.1:{port}"

    with open("/tmp/real_it.mp4", "rb") as f:
        video_bytes = f.read()
    captions_text = "WEBVTT\n\n00:00:00.500 --> 00:00:03.000\nhello there\n\n"

    r = requests.post(f"{base}/api/jobs")
    job_id = r.json()["job_id"]
    requests.put(f"{base}/api/jobs/{job_id}/video",
                 data=video_bytes, headers={"X-Filename": "real_it.mp4"})
    requests.put(f"{base}/api/jobs/{job_id}/captions",
                 data=captions_text.encode(), headers={"X-Filename": "c.vtt"})
    requests.post(f"{base}/api/jobs/{job_id}/start", json={"tts": "flaky"})

    data = wait_for_state(base, job_id, {"error"})
    assert "simulated TTS failure" in data["error"]

    # swap in a working backend under the same name and hit /retry
    redub.TTS_BACKENDS["flaky"] = fake_tts
    r = requests.post(f"{base}/api/jobs/{job_id}/retry", json={"tts": "flaky"})
    assert r.json()["ok"] is True

    data = wait_for_state(base, job_id, {"done"})
    assert data["state"] == "done"

    server.shutdown()
    print("retry-after-dub-failure (path A) OK -- no re-upload needed")


def test_retry_after_transcription_failure_does_not_redownload_video():
    # YouTube-link path: video downloads fine, but transcription fails the
    # first time. Retrying should NOT re-download the video -- only
    # transcription (the step that actually failed) should run again.
    redub.TTS_BACKENDS["test"] = fake_tts

    fetch_calls = {"n": 0}

    def counting_fetch_video(url, workdir):
        fetch_calls["n"] += 1
        return fake_fetch_video(url, workdir)

    call_count = {"n": 0}

    def flaky_transcribe_local(wav_path, model_size="small.en", translate=False, detect_mixed_languages=False):
        call_count["n"] += 1
        if call_count["n"] == 1:
            raise RuntimeError("simulated whisper crash")
        return fake_transcribe_local(wav_path, model_size, translate=translate, detect_mixed_languages=detect_mixed_languages)

    transcribe_mod.transcribe_local = flaky_transcribe_local
    appmod.redub.fetch_video = counting_fetch_video
    appmod.redub.fetch_captions = fake_fetch_captions_missing

    server, port = start_server()
    base = f"http://127.0.0.1:{port}"

    r = requests.post(f"{base}/api/jobs")
    job_id = r.json()["job_id"]
    requests.post(f"{base}/api/jobs/{job_id}/start",
                  json={"tts": "test", "whisper_engine": "local",
                        "youtube_url": "https://www.youtube.com/watch?v=retrytest"})

    data = wait_for_state(base, job_id, {"error"})
    assert "simulated whisper crash" in data["error"]
    assert fetch_calls["n"] == 1

    r = requests.post(f"{base}/api/jobs/{job_id}/retry",
                       json={"tts": "test", "whisper_engine": "local"})
    assert r.json()["ok"] is True

    data = wait_for_state(base, job_id, {"awaiting_review"})
    assert fetch_calls["n"] == 1, "video should not have been re-downloaded on retry"

    segments = data["segments"]
    r = requests.post(f"{base}/api/jobs/{job_id}/continue",
                       json={"segments": segments, "tts": "test"})
    assert r.json()["ok"] is True
    data = wait_for_state(base, job_id, {"done"})
    assert data["state"] == "done"
    assert fetch_calls["n"] == 1, "video should still not have been re-downloaded"

    server.shutdown()
    print("retry-after-transcription-failure (YouTube link) OK -- "
          f"video fetched exactly {fetch_calls['n']} time despite the retry")


def test_redub_with_different_voice_after_done_reuses_segments():
    # "I don't like this voice" flow: job already finished, user picks a
    # different voice on the result screen and hits redub. Should reuse the
    # same segments/video (no re-upload, no re-transcription) and just
    # produce a new output with the new voice.
    tts_calls = {"voices_used": []}

    def voice_tracking_tts(text, out_wav, voice=None):
        # use a genuinely different tone per voice, so the two dubbed
        # outputs are provably different audio -- not just relying on
        # incidental ffmpeg container metadata (timestamps etc.) differing.
        tts_calls["voices_used"].append(voice)
        freq = 300 if voice == "en_US-lessac-medium" else 500
        duration = max(0.3, len(text) * 0.05)
        subprocess.run(
            ["ffmpeg", "-y", "-f", "lavfi",
             "-i", f"sine=frequency={freq}:duration={duration}:sample_rate={SR}", out_wav],
            capture_output=True, check=True,
        )

    redub.TTS_BACKENDS["voicetrack"] = voice_tracking_tts

    server, port = start_server()
    base = f"http://127.0.0.1:{port}"

    with open("/tmp/real_it.mp4", "rb") as f:
        video_bytes = f.read()
    captions_text = "WEBVTT\n\n00:00:00.500 --> 00:00:03.000\nhello there\n\n"

    r = requests.post(f"{base}/api/jobs")
    job_id = r.json()["job_id"]
    requests.put(f"{base}/api/jobs/{job_id}/video",
                 data=video_bytes, headers={"X-Filename": "real_it.mp4"})
    requests.put(f"{base}/api/jobs/{job_id}/captions",
                 data=captions_text.encode(), headers={"X-Filename": "c.vtt"})
    requests.post(f"{base}/api/jobs/{job_id}/start",
                  json={"tts": "voicetrack", "voice": "en_US-lessac-medium"})

    data = wait_for_state(base, job_id, {"done"})
    assert data["state"] == "done"
    first_output = requests.get(f"{base}/api/jobs/{job_id}/result").content

    r = requests.post(f"{base}/api/jobs/{job_id}/redub",
                       json={"tts": "voicetrack", "voice": "en_US-amy-medium"})
    assert r.json()["ok"] is True

    data = wait_for_state(base, job_id, {"done"})
    assert data["state"] == "done"
    second_output = requests.get(f"{base}/api/jobs/{job_id}/result").content

    assert tts_calls["voices_used"] == ["en_US-lessac-medium", "en_US-amy-medium"]
    assert first_output != second_output, "redubbed output should differ (different tone used)"

    server.shutdown()
    print("redub-with-different-voice after done OK -- reused segments, "
          f"voices used in order: {tts_calls['voices_used']}")


def test_redub_rejected_before_any_segments_exist():
    server, port = start_server()
    base = f"http://127.0.0.1:{port}"
    r = requests.post(f"{base}/api/jobs")
    job_id = r.json()["job_id"]
    r = requests.post(f"{base}/api/jobs/{job_id}/redub", json={"tts": "test"})
    assert r.status_code == 400
    assert r.json()["ok"] is False
    server.shutdown()
    print("redub correctly rejected before any segments exist OK")


def test_retry_rejected_when_job_not_in_error_state():
    redub.TTS_BACKENDS["test"] = fake_tts
    server, port = start_server()
    base = f"http://127.0.0.1:{port}"
    r = requests.post(f"{base}/api/jobs")
    job_id = r.json()["job_id"]
    r = requests.post(f"{base}/api/jobs/{job_id}/retry", json={"tts": "test"})
    assert r.status_code == 400
    assert r.json()["ok"] is False
    server.shutdown()
    print("retry correctly rejected for a job that's not in an error state OK")


# ---------------------------------------------------------------------
# voice-clone recording endpoints (real HTTP, real ffmpeg -- points
# voice_clone at a scratch directory so these never touch the real
# project's cloned_voice/ folder)
# ---------------------------------------------------------------------

def _voice_clone_scratch_dir():
    tmp_dir = Path(tempfile.mkdtemp())
    voice_clone.VOICE_DIR = tmp_dir
    voice_clone.SAMPLES_DIR = tmp_dir / "samples"
    voice_clone.REFERENCE_WAV = tmp_dir / "reference_voice.wav"
    return tmp_dir


def _webm_clip_bytes(duration=1.0, freq=300):
    fd_path = tempfile.mktemp(suffix=".webm")
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi",
         "-i", f"sine=frequency={freq}:duration={duration}:sample_rate=48000",
         "-c:a", "libopus", fd_path],
        check=True, capture_output=True,
    )
    return Path(fd_path).read_bytes()


def test_voice_clone_status_starts_empty():
    tmp = _voice_clone_scratch_dir()
    try:
        server, port = start_server()
        base = f"http://127.0.0.1:{port}"
        r = requests.get(f"{base}/api/voice-clone/status")
        data = r.json()
        assert data["has_reference"] is False
        assert data["recorded_at"] is None
        assert data["sample_indices"] == []
        assert len(data["prompts"]) == 15
        server.shutdown()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("voice-clone status starts empty OK")


def test_voice_clone_full_record_and_finish_flow():
    tmp = _voice_clone_scratch_dir()
    try:
        server, port = start_server()
        base = f"http://127.0.0.1:{port}"

        for i in (1, 2, 3):
            r = requests.put(
                f"{base}/api/voice-clone/samples/{i}",
                data=_webm_clip_bytes(duration=1.0, freq=200 + i * 10),
                headers={"Content-Type": "audio/webm"},
            )
            assert r.json()["ok"] is True

        status = requests.get(f"{base}/api/voice-clone/status").json()
        assert status["sample_indices"] == [1, 2, 3]
        assert status["has_reference"] is False

        r = requests.post(f"{base}/api/voice-clone/finish")
        assert r.json()["ok"] is True

        status = requests.get(f"{base}/api/voice-clone/status").json()
        assert status["has_reference"] is True
        assert status["recorded_at"] is not None

        server.shutdown()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("voice-clone record 3 samples -> finish -> has_reference OK")


def test_voice_clone_delete_sample():
    tmp = _voice_clone_scratch_dir()
    try:
        server, port = start_server()
        base = f"http://127.0.0.1:{port}"

        requests.put(f"{base}/api/voice-clone/samples/1", data=_webm_clip_bytes(),
                     headers={"Content-Type": "audio/webm"})
        requests.put(f"{base}/api/voice-clone/samples/2", data=_webm_clip_bytes(),
                     headers={"Content-Type": "audio/webm"})
        r = requests.post(f"{base}/api/voice-clone/samples/1/delete")
        assert r.json()["ok"] is True

        status = requests.get(f"{base}/api/voice-clone/status").json()
        assert status["sample_indices"] == [2]

        server.shutdown()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("voice-clone delete-one-sample OK")


def test_voice_clone_reset_clears_everything():
    tmp = _voice_clone_scratch_dir()
    try:
        server, port = start_server()
        base = f"http://127.0.0.1:{port}"

        requests.put(f"{base}/api/voice-clone/samples/1", data=_webm_clip_bytes(),
                     headers={"Content-Type": "audio/webm"})
        requests.post(f"{base}/api/voice-clone/finish")
        assert requests.get(f"{base}/api/voice-clone/status").json()["has_reference"] is True

        r = requests.post(f"{base}/api/voice-clone/reset")
        assert r.json()["ok"] is True

        status = requests.get(f"{base}/api/voice-clone/status").json()
        assert status["has_reference"] is False
        assert status["sample_indices"] == []

        server.shutdown()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("voice-clone reset clears samples + reference OK")


def test_voice_clone_finish_fails_cleanly_with_no_samples():
    tmp = _voice_clone_scratch_dir()
    try:
        server, port = start_server()
        base = f"http://127.0.0.1:{port}"
        r = requests.post(f"{base}/api/voice-clone/finish")
        assert r.status_code == 400
        assert r.json()["ok"] is False
        server.shutdown()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("voice-clone finish rejected cleanly with no samples recorded OK")


def test_path_b_all_confident_skips_review_and_auto_continues():
    # Auto-continue feature: when nothing comes back low-confidence, the
    # job should never pass through "awaiting_review" at all -- it should
    # go straight from transcribing to dubbing to done on its own.
    redub.TTS_BACKENDS["test"] = fake_tts
    transcribe_mod.transcribe_local = fake_transcribe_local_all_confident

    server, port = start_server()
    base = f"http://127.0.0.1:{port}"

    with open("/tmp/real_it.mp4", "rb") as f:
        video_bytes = f.read()

    r = requests.post(f"{base}/api/jobs")
    job_id = r.json()["job_id"]
    requests.put(f"{base}/api/jobs/{job_id}/video",
                 data=video_bytes, headers={"X-Filename": "real_it.mp4"})
    r = requests.post(f"{base}/api/jobs/{job_id}/start",
                       json={"tts": "test", "whisper_engine": "local"})
    assert r.json()["ok"] is True

    # poll until done, asserting we never observe awaiting_review along the way
    deadline = time.time() + 60
    seen_states = []
    data = None
    while time.time() < deadline:
        data = requests.get(f"{base}/api/jobs/{job_id}/status").json()
        seen_states.append(data["state"])
        if data["state"] in ("done", "error"):
            break
        time.sleep(0.2)

    assert data["state"] == "done", f"job did not finish cleanly: {data}"
    assert "awaiting_review" not in seen_states, \
        f"should have skipped review entirely when nothing was flagged, saw: {seen_states}"

    r = requests.get(f"{base}/api/jobs/{job_id}/result")
    assert r.status_code == 200

    server.shutdown()
    print("all-confident transcription skips review and auto-continues "
          "straight to done OK")


def test_skip_review_checkbox_skips_review_even_with_flagged_segments():
    # General "skip review" checkbox: even when a segment IS flagged
    # low-confidence (fake_transcribe_local always flags one), turning
    # skip_review on should still go straight through to dubbing instead
    # of stopping at awaiting_review.
    redub.TTS_BACKENDS["test"] = fake_tts
    transcribe_mod.transcribe_local = fake_transcribe_local

    server, port = start_server()
    base = f"http://127.0.0.1:{port}"

    with open("/tmp/real_it.mp4", "rb") as f:
        video_bytes = f.read()

    r = requests.post(f"{base}/api/jobs")
    job_id = r.json()["job_id"]
    requests.put(f"{base}/api/jobs/{job_id}/video",
                 data=video_bytes, headers={"X-Filename": "real_it.mp4"})
    r = requests.post(f"{base}/api/jobs/{job_id}/start",
                       json={"tts": "test", "whisper_engine": "local", "skip_review": True})
    assert r.json()["ok"] is True

    seen_states = []
    deadline = time.time() + 60
    data = None
    while time.time() < deadline:
        data = requests.get(f"{base}/api/jobs/{job_id}/status").json()
        seen_states.append(data["state"])
        if data["state"] in ("done", "error"):
            break
        time.sleep(0.2)

    assert data["state"] == "done", f"job did not finish cleanly: {data}"
    assert "awaiting_review" not in seen_states, (
        f"skip_review=True should skip the review screen even with a "
        f"flagged segment, saw: {seen_states}"
    )
    # a low-confidence segment really was present in the fake transcription,
    # so this genuinely exercises the "flagged but skipped anyway" path,
    # not just the already-covered "nothing was flagged" path.
    assert any(s["confidence"] < 55 for s in data["segments"])

    server.shutdown()
    print("skip_review=True skips review even with a flagged low-confidence segment OK")


def test_status_always_returns_segments_once_available():
    # _status() should include "segments" whenever they exist, not just
    # while state == "awaiting_review" -- this is what powers the "Edit
    # segments" button on the result screen for an already-finished job.
    redub.TTS_BACKENDS["test"] = fake_tts
    transcribe_mod.transcribe_local = fake_transcribe_local_all_confident

    server, port = start_server()
    base = f"http://127.0.0.1:{port}"

    with open("/tmp/real_it.mp4", "rb") as f:
        video_bytes = f.read()

    r = requests.post(f"{base}/api/jobs")
    job_id = r.json()["job_id"]
    requests.put(f"{base}/api/jobs/{job_id}/video",
                 data=video_bytes, headers={"X-Filename": "real_it.mp4"})
    r = requests.post(f"{base}/api/jobs/{job_id}/start",
                       json={"tts": "test", "whisper_engine": "local"})
    assert r.json()["ok"] is True

    data = wait_for_state(base, job_id, {"done"})
    assert data["state"] == "done"
    assert "segments" in data and len(data["segments"]) == 3, (
        "expected /status to still return segments for a done job, "
        f"got: {data.keys()}"
    )

    server.shutdown()
    print("_status() returns segments for an already-done job OK "
          "(powers the Edit segments safety-net button)")


def test_edit_segments_after_done_allows_redub():
    # End-to-end "Edit segments & redub" safety net: finish a job, fetch its
    # segments back via /status (as the button does), edit one, and confirm
    # /continue -- which has no state guard -- accepts it and redubs even
    # though the job already reached "done" once.
    redub.TTS_BACKENDS["test"] = fake_tts
    transcribe_mod.transcribe_local = fake_transcribe_local_all_confident

    server, port = start_server()
    base = f"http://127.0.0.1:{port}"

    with open("/tmp/real_it.mp4", "rb") as f:
        video_bytes = f.read()

    r = requests.post(f"{base}/api/jobs")
    job_id = r.json()["job_id"]
    requests.put(f"{base}/api/jobs/{job_id}/video",
                 data=video_bytes, headers={"X-Filename": "real_it.mp4"})
    r = requests.post(f"{base}/api/jobs/{job_id}/start",
                       json={"tts": "test", "whisper_engine": "local"})
    assert r.json()["ok"] is True

    data = wait_for_state(base, job_id, {"done"})
    assert data["state"] == "done"
    first_result = requests.get(f"{base}/api/jobs/{job_id}/result").content
    assert len(first_result) > 0

    # simulate clicking "Edit segments & redub": fetch current segments from
    # /status, tweak the text of one, and send them back via /continue.
    status = requests.get(f"{base}/api/jobs/{job_id}/status").json()
    segments = status["segments"]
    segments[0]["text"] = "an edited line typed in after the job was already done"

    r = requests.post(f"{base}/api/jobs/{job_id}/continue",
                       json={"segments": segments, "tts": "test"})
    assert r.json()["ok"] is True, r.json()

    # state briefly leaves "done" and comes back -- poll until it's done again.
    deadline = time.time() + 60
    data = None
    while time.time() < deadline:
        data = requests.get(f"{base}/api/jobs/{job_id}/status").json()
        if data["state"] == "done":
            break
        if data["state"] == "error":
            raise AssertionError(f"redub after edit errored: {data.get('error')}")
        time.sleep(0.2)
    assert data is not None and data["state"] == "done", f"redub after edit did not finish: {data}"
    assert data["segments"][0]["text"] == segments[0]["text"]

    r = requests.get(f"{base}/api/jobs/{job_id}/result")
    assert r.status_code == 200
    assert len(r.content) > 0

    server.shutdown()
    print("Edit segments & redub safety net OK -- a 'done' job accepted edited "
          "segments via /continue and redubbed successfully")


def test_language_mismatch_flags_for_review_even_when_all_confident():
    # A segment can be high-confidence and still wrong -- Whisper decoding
    # it fluently under the *wrong* language. detect_mixed_languages's
    # recheck pass (mocked here; its own logic is covered in
    # test_transcribe.py) flags these separately from low confidence, and
    # app.py's review-gating should treat that as "needs a look" too.
    redub.TTS_BACKENDS["test"] = fake_tts
    transcribe_mod.transcribe_local = fake_transcribe_local_language_mismatch

    server, port = start_server()
    base = f"http://127.0.0.1:{port}"

    with open("/tmp/real_it.mp4", "rb") as f:
        video_bytes = f.read()

    r = requests.post(f"{base}/api/jobs")
    job_id = r.json()["job_id"]
    requests.put(f"{base}/api/jobs/{job_id}/video",
                 data=video_bytes, headers={"X-Filename": "real_it.mp4"})
    r = requests.post(f"{base}/api/jobs/{job_id}/start",
                       json={"tts": "test", "whisper_engine": "local",
                             "detect_mixed_languages": True})
    assert r.json()["ok"] is True

    data = wait_for_state(base, job_id, {"awaiting_review"})
    assert any(s.get("language_mismatch") for s in data["segments"]), (
        "expected the language-mismatch segment to survive into the "
        f"awaiting_review payload: {data['segments']}"
    )
    # every segment is >=88 confidence -- it's the language flag alone that
    # should have triggered review here, not low confidence.
    assert all(s["confidence"] >= 55 for s in data["segments"])

    # continuing through review (as the user would after checking it) should
    # complete normally.
    r = requests.post(f"{base}/api/jobs/{job_id}/continue",
                       json={"segments": data["segments"], "tts": "test"})
    assert r.json()["ok"] is True
    data = wait_for_state(base, job_id, {"done"})
    assert data["state"] == "done"

    server.shutdown()
    print("language_mismatch segment routes to review even with high "
          "confidence everywhere else OK")


def test_language_mismatch_skipped_when_skip_review_on():
    # skip_review is a blanket "don't stop for anything flagged" switch --
    # a language mismatch shouldn't be special-cased around it.
    redub.TTS_BACKENDS["test"] = fake_tts
    transcribe_mod.transcribe_local = fake_transcribe_local_language_mismatch

    server, port = start_server()
    base = f"http://127.0.0.1:{port}"

    with open("/tmp/real_it.mp4", "rb") as f:
        video_bytes = f.read()

    r = requests.post(f"{base}/api/jobs")
    job_id = r.json()["job_id"]
    requests.put(f"{base}/api/jobs/{job_id}/video",
                 data=video_bytes, headers={"X-Filename": "real_it.mp4"})
    r = requests.post(f"{base}/api/jobs/{job_id}/start",
                       json={"tts": "test", "whisper_engine": "local",
                             "detect_mixed_languages": True, "skip_review": True})
    assert r.json()["ok"] is True

    seen_states = []
    deadline = time.time() + 60
    data = None
    while time.time() < deadline:
        data = requests.get(f"{base}/api/jobs/{job_id}/status").json()
        seen_states.append(data["state"])
        if data["state"] in ("done", "error"):
            break
        time.sleep(0.2)

    assert data["state"] == "done", f"job did not finish cleanly: {data}"
    assert "awaiting_review" not in seen_states, (
        f"skip_review=True should skip review even for a language "
        f"mismatch, saw: {seen_states}"
    )
    assert any(s.get("language_mismatch") for s in data["segments"])

    server.shutdown()
    print("skip_review=True skips review for a language-mismatch flag too OK")


def test_sanitize_voice_clone_backend_always_none():
    assert appmod._sanitize_voice("clone", "anything") is None
    assert appmod._sanitize_voice("clone", None) is None
    print("sanitize_voice clamps 'clone' backend's voice to None OK")


# ---------------------------------------------------------------------
# OpenAI API key config endpoints (real HTTP -- points config_store at a
# scratch file so these never touch the real project's local_config.json,
# and saves/restores any real OPENAI_API_KEY in this process's own
# environment so the test is isolated from whatever's set outside it)
# ---------------------------------------------------------------------

def _config_scratch_path():
    tmp_dir = Path(tempfile.mkdtemp())
    config_store.CONFIG_PATH = tmp_dir / "local_config.json"
    return tmp_dir


def test_openai_key_config_roundtrip():
    import os
    import config_store
    tmp = _config_scratch_path()
    had_env = "OPENAI_API_KEY" in os.environ
    saved_env = os.environ.pop("OPENAI_API_KEY", None)
    try:
        server, port = start_server()
        base = f"http://127.0.0.1:{port}"

        status = requests.get(f"{base}/api/config").json()
        assert status["openai_key_set"] is False
        assert status["openai_key_from_env"] is False

        r = requests.post(f"{base}/api/config/openai-key", json={"key": "sk-test-12345"})
        assert r.json()["ok"] is True

        status = requests.get(f"{base}/api/config").json()
        assert status["openai_key_set"] is True
        assert status["openai_key_from_env"] is False
        assert config_store.get_openai_api_key() == "sk-test-12345"

        r = requests.post(f"{base}/api/config/openai-key/clear")
        assert r.json()["ok"] is True
        status = requests.get(f"{base}/api/config").json()
        assert status["openai_key_set"] is False

        server.shutdown()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        if had_env:
            os.environ["OPENAI_API_KEY"] = saved_env
    print("OpenAI API key save/status/clear roundtrip OK")


def test_openai_key_env_var_takes_priority():
    import os
    import config_store
    tmp = _config_scratch_path()
    had_env = "OPENAI_API_KEY" in os.environ
    saved_env = os.environ.get("OPENAI_API_KEY")
    os.environ["OPENAI_API_KEY"] = "sk-from-env"
    try:
        config_store.save_config({"openai_api_key": "sk-from-file"})
        # env var wins regardless of what's saved locally
        assert config_store.get_openai_api_key() == "sk-from-env"

        server, port = start_server()
        base = f"http://127.0.0.1:{port}"
        status = requests.get(f"{base}/api/config").json()
        assert status["openai_key_from_env"] is True
        assert status["openai_key_set"] is True
        server.shutdown()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        if had_env:
            os.environ["OPENAI_API_KEY"] = saved_env
        else:
            os.environ.pop("OPENAI_API_KEY", None)
    print("OPENAI_API_KEY environment variable takes priority over a saved key OK")


def test_resplit_lyrics_endpoint():
    # Stateless endpoint: doesn't need a job at all, just segments + a
    # pasted lyrics block. Exercises the real HTTP round trip on top of
    # lyrics_resplit.py's already-unit-tested core logic.
    server, port = start_server()
    base = f"http://127.0.0.1:{port}"

    segments = [
        {"start": 0.0, "end": 2.0, "text": "garbled whisper guess one", "confidence": 22.0},
        {"start": 2.0, "end": 4.0, "text": "garbled whisper guess two", "confidence": 18.0},
    ]
    lyrics = "these are the real correct lyrics for this song right here"
    r = requests.post(f"{base}/api/resplit-lyrics", json={"segments": segments, "lyrics": lyrics})
    data = r.json()
    assert data["ok"] is True, data
    assert len(data["segments"]) == 2
    assert data["segments"][0]["start"] == 0.0 and data["segments"][0]["end"] == 2.0
    assert data["segments"][1]["start"] == 2.0 and data["segments"][1]["end"] == 4.0
    reconstructed = " ".join(s["text"] for s in data["segments"])
    assert reconstructed == lyrics
    assert all(s["confidence"] == 100.0 for s in data["segments"])

    server.shutdown()
    print("POST /api/resplit-lyrics OK -- real HTTP round trip redistributed "
          f"lyrics across existing segment timestamps: {[s['text'] for s in data['segments']]}")


def test_resplit_lyrics_endpoint_rejects_missing_segments():
    server, port = start_server()
    base = f"http://127.0.0.1:{port}"

    r = requests.post(f"{base}/api/resplit-lyrics", json={"segments": [], "lyrics": "some words"})
    assert r.status_code == 400
    assert r.json()["ok"] is False

    r2 = requests.post(f"{base}/api/resplit-lyrics",
                        json={"segments": [{"start": 0, "end": 1, "text": "x"}], "lyrics": "   "})
    assert r2.status_code == 400
    assert r2.json()["ok"] is False

    server.shutdown()
    print("POST /api/resplit-lyrics cleanly rejects missing segments/lyrics OK")


def test_set_openai_key_rejects_empty():
    tmp = _config_scratch_path()
    try:
        server, port = start_server()
        base = f"http://127.0.0.1:{port}"
        r = requests.post(f"{base}/api/config/openai-key", json={"key": "  "})
        assert r.status_code == 400
        assert r.json()["ok"] is False
        server.shutdown()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("empty OpenAI key save rejected cleanly OK")


if __name__ == "__main__":
    test_index_page_served()
    test_unknown_job_returns_404()
    test_start_with_no_video_and_no_url_rejected()
    test_sanitize_voice_clamps_incompatible_choices()
    test_path_a_video_and_captions_provided()
    test_progress_field_reported()
    test_path_b_transcribe_then_review_then_dub()
    test_path_b_all_confident_skips_review_and_auto_continues()
    test_skip_review_checkbox_skips_review_even_with_flagged_segments()
    test_language_mismatch_flags_for_review_even_when_all_confident()
    test_language_mismatch_skipped_when_skip_review_on()
    test_status_always_returns_segments_once_available()
    test_edit_segments_after_done_allows_redub()
    test_youtube_url_with_captions_found()
    test_youtube_url_without_captions_falls_back_to_review()
    test_retry_after_dub_failure_does_not_redo_captions_or_video()
    test_retry_after_transcription_failure_does_not_redownload_video()
    test_retry_rejected_when_job_not_in_error_state()
    test_redub_with_different_voice_after_done_reuses_segments()
    test_redub_rejected_before_any_segments_exist()
    test_voice_clone_status_starts_empty()
    test_voice_clone_full_record_and_finish_flow()
    test_voice_clone_delete_sample()
    test_voice_clone_reset_clears_everything()
    test_voice_clone_finish_fails_cleanly_with_no_samples()
    test_sanitize_voice_clone_backend_always_none()
    test_openai_key_config_roundtrip()
    test_openai_key_env_var_takes_priority()
    test_set_openai_key_rejects_empty()
    test_resplit_lyrics_endpoint()
    test_resplit_lyrics_endpoint_rejects_missing_segments()
    print("\nALL APP INTEGRATION TESTS PASSED")
    # (test_index_page_served already covers the Bryce/medium.en default checks)
