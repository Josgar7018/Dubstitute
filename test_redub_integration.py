"""
End-to-end smoke test of the local-file redub pipeline, standing in a fake
TTS backend (a synthetic tone) for piper/openai/elevenlabs, which can't run
in this network-locked sandbox. Exercises: caption parsing, local video
probing, the TTS call site, stretch-to-fit, track assembly, and the final
ffmpeg remux -- i.e. everything except the actual network calls.
"""
import subprocess
import sys

import redub
import vocal_removal
from audio_assembly import probe_duration

SR = 24000


def fake_tts(text, out_wav, voice=None):
    # stand-in for piper/openai/elevenlabs: a tone whose length is loosely
    # tied to text length, just so different segments aren't identical.
    duration = max(0.3, len(text) * 0.05)
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi",
         "-i", f"sine=frequency=300:duration={duration}:sample_rate={SR}",
         out_wav],
        capture_output=True, check=True,
    )


def make_test_video(path, duration=12.0):
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", f"testsrc=duration={duration}:size=320x240:rate=10",
         "-f", "lavfi", "-i", f"anullsrc=r={SR}:cl=mono", "-t", str(duration),
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", path],
        capture_output=True, check=True,
    )


def make_test_vtt(path):
    with open(path, "w") as f:
        f.write(
            "WEBVTT\n\n"
            "00:00:01.000 --> 00:00:03.000\n"
            "so today we are going to talk about docker containers\n\n"
            "00:00:04.000 --> 00:00:06.500\n"
            "and how kubernetes schedules them across nodes\n\n"
            "00:00:08.000 --> 00:00:11.000\n"
            "let's get started with a simple example\n\n"
        )


def test_local_pipeline_end_to_end():
    redub.TTS_BACKENDS["test"] = fake_tts

    make_test_video("/tmp/itest_video.mp4", duration=12.0)
    make_test_vtt("/tmp/itest_captions.vtt")

    redub.run(
        url=None,
        output="/tmp/itest_output.mp4",
        tts_backend="test",
        voice=None,
        keep_workdir=False,
        local_video="/tmp/itest_video.mp4",
        local_captions="/tmp/itest_captions.vtt",
    )

    out_duration = probe_duration("/tmp/itest_output.mp4")
    assert abs(out_duration - 12.0) < 0.5, out_duration

    # confirm it actually has both a video and audio stream
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type",
         "-of", "csv=p=0", "/tmp/itest_output.mp4"],
        capture_output=True, text=True, check=True,
    )
    stream_types = set(probe.stdout.split())
    assert "video" in stream_types and "audio" in stream_types, stream_types

    print(f"end-to-end local pipeline OK -- output duration {out_duration:.2f}s, "
          f"streams: {stream_types}")


def count_frames(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0",
         "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", path],
        capture_output=True, text=True, check=True,
    )
    return int(out.stdout.strip())


def test_no_video_frames_dropped():
    # Regression test for a real bug found on an actual uploaded mp4: AAC
    # encoder priming delay made the synthesized audio track measure a few
    # dozen milliseconds "shorter" than the video, and `-shortest` used it
    # to silently truncate the last few video frames. The fix pads the
    # audio before applying -shortest so the untouched (-c:v copy) video
    # stream is always the one that determines output length.
    redub.TTS_BACKENDS["test"] = fake_tts
    make_test_video("/tmp/itest_video2.mp4", duration=12.0)
    make_test_vtt("/tmp/itest_captions2.vtt")

    src_frames = count_frames("/tmp/itest_video2.mp4")

    redub.run(
        url=None,
        output="/tmp/itest_output2.mp4",
        tts_backend="test",
        voice=None,
        keep_workdir=False,
        local_video="/tmp/itest_video2.mp4",
        local_captions="/tmp/itest_captions2.vtt",
    )

    out_frames = count_frames("/tmp/itest_output2.mp4")
    assert out_frames >= src_frames, (
        f"lost video frames: source had {src_frames}, output only has {out_frames}"
    )
    print(f"frame-preservation OK -- source {src_frames} frames, output {out_frames} frames")


def _vtt_timestamp(seconds):
    ms = int(round((seconds % 1) * 1000))
    return f"00:00:{int(seconds):02d}.{ms:03d}"


def make_test_vtt_many(path, n=8):
    lines = ["WEBVTT", ""]
    t = 1.0
    for i in range(n):
        start, end = t, t + 1.5
        lines.append(f"{_vtt_timestamp(start)} --> {_vtt_timestamp(end)}")
        lines.append(f"segment number {i} has a bit of filler text in it")
        lines.append("")
        t = end + 1.0
    with open(path, "w") as f:
        f.write("\n".join(lines))


def test_synthesis_progress_reports_eta():
    # Estimated-time-remaining feature: the synthesis loop should emit an
    # ETA once it has more than one data point to project from, but not on
    # the very first segment (too noisy a sample size of one to trust).
    redub.TTS_BACKENDS["test"] = fake_tts
    make_test_video("/tmp/itest_video3.mp4", duration=20.0)
    make_test_vtt_many("/tmp/itest_captions3.vtt", n=8)

    messages = []
    redub.run(
        url=None,
        output="/tmp/itest_output3.mp4",
        tts_backend="test",
        voice=None,
        keep_workdir=False,
        local_video="/tmp/itest_video3.mp4",
        local_captions="/tmp/itest_captions3.vtt",
        on_progress=messages.append,
    )

    segment_lines = [m for m in messages if "segments done" in m]
    assert segment_lines, messages
    assert "1/8 segments done" in segment_lines[0], segment_lines[0]
    assert "remaining" not in segment_lines[0], segment_lines[0]
    later = [m for m in segment_lines if "remaining" in m]
    assert later, segment_lines  # at least one later line should carry an ETA
    assert "8/8 segments done" in segment_lines[-1], segment_lines[-1]
    print("synthesis progress reports ETA after the first data point, not "
          "before OK:", segment_lines)


def fake_separate_vocals(audio_wav_path, out_dir):
    # Stand-in for vocal_removal.separate_vocals: real Demucs can't run in
    # this sandbox (heavy torch dependency), so this produces a synthetic
    # "instrumental" (a steady tone) in the same place the real function
    # would put its output, to exercise redub.py's music-video wiring --
    # step count, calling assemble_track_over_background instead of
    # assemble_track -- without needing Demucs itself to work.
    import os
    os.makedirs(out_dir, exist_ok=True)
    instrumental_path = os.path.join(out_dir, "fake_instrumental.wav")
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi",
         "-i", f"sine=frequency=110:duration=12.0:sample_rate={SR}",
         instrumental_path],
        capture_output=True, check=True,
    )
    return instrumental_path


def test_background_preserved_by_default_uses_six_steps_and_overlays_instrumental():
    # Background preservation is now automatic -- no flag needed at all --
    # whenever the optional demucs package is available. One extra step for
    # isolating the background, and the final mix should be assembled over
    # the isolated instrumental instead of over silence.
    # vocal_removal.is_available/separate_vocals are monkeypatched since
    # real Demucs isn't installed in this sandbox; extract_audio_for_separation
    # runs for real since it's just ffmpeg.
    redub.TTS_BACKENDS["test"] = fake_tts
    original_is_available = vocal_removal.is_available
    original_separate = vocal_removal.separate_vocals
    vocal_removal.is_available = lambda: True
    vocal_removal.separate_vocals = fake_separate_vocals

    make_test_video("/tmp/itest_video_mv.mp4", duration=12.0)
    make_test_vtt("/tmp/itest_captions_mv.vtt")

    messages = []
    try:
        redub.run(
            url=None,
            output="/tmp/itest_output_mv.mp4",
            tts_backend="test",
            voice=None,
            keep_workdir=False,
            local_video="/tmp/itest_video_mv.mp4",
            local_captions="/tmp/itest_captions_mv.vtt",
            on_progress=messages.append,
            # no preserve_background passed -- proving the default (True) is
            # what actually triggers this, no opt-in flag required anymore.
        )
    finally:
        # Restore BOTH monkeypatched attributes -- leaving separate_vocals
        # patched to the fake would leak into every other test module that
        # runs afterward in the same pytest process (a real bug this test
        # suite had: only is_available was being restored here).
        vocal_removal.is_available = original_is_available
        vocal_removal.separate_vocals = original_separate

    joined = "\n".join(messages)
    assert "Step 1/6" in joined and "Step 6/6" in joined, joined
    assert any("isolating background audio" in m for m in messages), messages
    assert any("overlaid on the instrumental" in m for m in messages), messages

    out_duration = probe_duration("/tmp/itest_output_mv.mp4")
    assert abs(out_duration - 12.0) < 0.5, out_duration

    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type",
         "-of", "csv=p=0", "/tmp/itest_output_mv.mp4"],
        capture_output=True, text=True, check=True,
    )
    stream_types = set(probe.stdout.split())
    assert "video" in stream_types and "audio" in stream_types, stream_types

    print(f"background preservation on by default (no checkbox/flag) OK -- "
          f"6-step pipeline, instrumental overlay wired correctly, output "
          f"duration {out_duration:.2f}s")


def test_background_preservation_skipped_when_demucs_unavailable():
    # With demucs unavailable (the real, unmocked state in this sandbox --
    # and the common case for anyone who skipped that optional install),
    # this should transparently fall back to the plain 5-step pipeline
    # rather than erroring or hanging waiting on a package that isn't there.
    redub.TTS_BACKENDS["test"] = fake_tts
    original_is_available = vocal_removal.is_available
    vocal_removal.is_available = lambda: False

    make_test_video("/tmp/itest_video_nodemucs.mp4", duration=8.0)
    make_test_vtt("/tmp/itest_captions_nodemucs.vtt")

    messages = []
    try:
        redub.run(
            url=None,
            output="/tmp/itest_output_nodemucs.mp4",
            tts_backend="test",
            voice=None,
            keep_workdir=False,
            local_video="/tmp/itest_video_nodemucs.mp4",
            local_captions="/tmp/itest_captions_nodemucs.vtt",
            on_progress=messages.append,
        )
    finally:
        vocal_removal.is_available = original_is_available

    joined = "\n".join(messages)
    assert "Step 1/5" in joined and "Step 5/5" in joined, joined
    assert not any("isolating background audio" in m for m in messages), messages
    print("background preservation cleanly skipped (plain 5-step pipeline) "
          "when demucs isn't available OK")


def test_background_preservation_falls_back_gracefully_on_separation_failure():
    # This is now unconditional for every video, so a Demucs hiccup on any
    # one file must not take down the whole job -- it should fall back to
    # plain audio replacement (assemble_track, not
    # assemble_track_over_background) instead of raising.
    redub.TTS_BACKENDS["test"] = fake_tts
    original_is_available = vocal_removal.is_available
    original_separate = vocal_removal.separate_vocals
    vocal_removal.is_available = lambda: True

    def failing_separate_vocals(audio_wav_path, out_dir):
        raise RuntimeError("simulated demucs failure")

    vocal_removal.separate_vocals = failing_separate_vocals

    make_test_video("/tmp/itest_video_failsep.mp4", duration=8.0)
    make_test_vtt("/tmp/itest_captions_failsep.vtt")

    messages = []
    try:
        redub.run(
            url=None,
            output="/tmp/itest_output_failsep.mp4",
            tts_backend="test",
            voice=None,
            keep_workdir=False,
            local_video="/tmp/itest_video_failsep.mp4",
            local_captions="/tmp/itest_captions_failsep.vtt",
            on_progress=messages.append,
        )
    finally:
        vocal_removal.is_available = original_is_available
        vocal_removal.separate_vocals = original_separate

    joined = "\n".join(messages)
    # step count was decided upfront (attempt was going to be made), so it
    # stays 6 even though the attempt itself failed -- the fallback is
    # reported within that same step, not by silently renumbering.
    assert "Step 1/6" in joined and "Step 6/6" in joined, joined
    assert any("couldn't isolate background audio" in m for m in messages), messages
    assert any("falling back to replacing the audio outright" in m for m in messages), messages
    assert not any("overlaid on the instrumental" in m for m in messages), messages
    assert any("Done -- wrote" in m for m in messages), (
        "job should still complete successfully despite the separation failure", messages
    )

    out_duration = probe_duration("/tmp/itest_output_failsep.mp4")
    assert abs(out_duration - 8.0) < 0.5, out_duration

    print("a Demucs separation failure falls back to plain audio replacement "
          "instead of failing the whole job OK")


def test_no_background_music_flag_skips_the_attempt():
    # preserve_background=False (the web UI has no way to set this right
    # now, but the CLI's --no-background-music does) should skip the
    # attempt entirely, even when demucs is available -- for a video the
    # user already knows has nothing worth preserving.
    redub.TTS_BACKENDS["test"] = fake_tts
    original_is_available = vocal_removal.is_available
    vocal_removal.is_available = lambda: True  # even though it's "available"...

    make_test_video("/tmp/itest_video_optout.mp4", duration=8.0)
    make_test_vtt("/tmp/itest_captions_optout.vtt")

    messages = []
    try:
        redub.run(
            url=None,
            output="/tmp/itest_output_optout.mp4",
            tts_backend="test",
            voice=None,
            keep_workdir=False,
            local_video="/tmp/itest_video_optout.mp4",
            local_captions="/tmp/itest_captions_optout.vtt",
            on_progress=messages.append,
            preserve_background=False,  # ...the explicit opt-out wins
        )
    finally:
        vocal_removal.is_available = original_is_available

    joined = "\n".join(messages)
    assert "Step 1/5" in joined and "Step 5/5" in joined, joined
    assert not any("isolating background audio" in m for m in messages), messages
    print("preserve_background=False skips the attempt even when demucs is "
          "available OK")


def test_fmt_duration():
    assert redub._fmt_duration(5) == "5s"
    assert redub._fmt_duration(59) == "59s"
    assert redub._fmt_duration(60) == "1m"
    assert redub._fmt_duration(65) == "1m 05s"
    assert redub._fmt_duration(3600) == "1h 00m"
    assert redub._fmt_duration(3725) == "1h 02m"
    print("_fmt_duration formats coarse, readable ETAs OK")


if __name__ == "__main__":
    test_local_pipeline_end_to_end()
    test_no_video_frames_dropped()
    test_synthesis_progress_reports_eta()
    test_background_preserved_by_default_uses_six_steps_and_overlays_instrumental()
    test_background_preservation_skipped_when_demucs_unavailable()
    test_background_preservation_falls_back_gracefully_on_separation_failure()
    test_no_background_music_flag_skips_the_attempt()
    test_fmt_duration()
    print("\nALL INTEGRATION TESTS PASSED")
