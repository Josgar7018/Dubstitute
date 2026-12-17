import subprocess
import numpy as np
import resource
import pytest

from audio_assembly import (
    probe_duration, stretch_to_duration, assemble_track,
    assemble_track_over_background,
)

SR = 24000


def make_tone(path, freq, duration):
    subprocess.run(
        [
            "ffmpeg", "-y", "-f", "lavfi",
            "-i", f"sine=frequency={freq}:duration={duration}:sample_rate={SR}",
            path,
        ],
        capture_output=True, text=True, check=True,
    )


def read_pcm(path):
    out = subprocess.run(
        [
            "ffmpeg", "-y", "-i", path, "-f", "s16le", "-acodec", "pcm_s16le",
            "-ar", str(SR), "-ac", "1", "-",
        ],
        capture_output=True, check=True,
    )
    return np.frombuffer(out.stdout, dtype=np.int16).astype(np.float32)


def rms_window(samples, start_s, end_s):
    a, b = int(start_s * SR), int(end_s * SR)
    a, b = max(0, a), min(len(samples), b)
    if b <= a:
        return 0.0
    seg = samples[a:b]
    return float(np.sqrt(np.mean(seg.astype(np.float64) ** 2)))


def test_stretch_speeds_up_and_hits_target_duration():
    make_tone("/tmp/tone1.wav", 440, 3.0)
    factor = stretch_to_duration("/tmp/tone1.wav", "/tmp/tone1_stretched.wav", 1.5)
    dur = probe_duration("/tmp/tone1_stretched.wav")
    assert abs(dur - 1.5) < 0.05, dur
    assert factor == 2.0  # 3.0/1.5 = 2.0, within clamp
    print(f"stretch (speed up) OK: factor={factor}, out_duration={dur:.3f}")


def test_stretch_slows_down_and_pads_to_target():
    make_tone("/tmp/tone2.wav", 880, 1.0)
    factor = stretch_to_duration("/tmp/tone2.wav", "/tmp/tone2_stretched.wav", 2.5)
    dur = probe_duration("/tmp/tone2_stretched.wav")
    assert abs(dur - 2.5) < 0.05, dur
    print(f"stretch (slow down + pad) OK: factor={factor:.3f}, out_duration={dur:.3f}")


def test_assemble_places_clips_at_correct_offsets():
    total = 10.0
    clips = [
        (0.5, "/tmp/tone1_stretched.wav"),   # ~1.5s tone starting at 0.5 -> active 0.5-2.0
        (5.0, "/tmp/tone2_stretched.wav"),   # real tone ~1.0s then silence-padded to 2.5s, active 5.0-6.0ish
    ]
    assemble_track(clips, total, "/tmp/assembled.wav", sample_rate=SR)

    dur = probe_duration("/tmp/assembled.wav")
    assert abs(dur - total) < 0.1, dur

    samples = read_pcm("/tmp/assembled.wav")

    # tone2's real audio is slowed down (not just silence-padded) to fill
    # most of its 2.5s slot: 1.0s / 0.4545 factor =~ 2.2s of actual tone,
    # so at offset 5.0 it's active ~5.0-7.2, silent after.
    # Expected silent windows (leave margin around transitions)
    silent_windows = [(0.0, 0.4), (2.2, 4.8), (7.4, 10.0)]
    # Expected active (tone present) windows
    active_windows = [(0.7, 1.8), (5.3, 6.9)]

    for s, e in silent_windows:
        r = rms_window(samples, s, e)
        assert r < 300, f"expected silence in [{s},{e}] but rms={r}"

    for s, e in active_windows:
        r = rms_window(samples, s, e)
        assert r > 1000, f"expected tone in [{s},{e}] but rms={r}"

    print("assembly offsets OK -- silence/tone landed exactly where expected")
    print(f"total assembled duration: {dur:.3f}s (target {total}s)")


def test_assemble_over_background_keeps_background_everywhere_and_layers_clips():
    make_tone("/tmp/bg_tone.wav", 220, 6.0)    # stand-in for the isolated instrumental
    make_tone("/tmp/clip_tone.wav", 880, 1.5)  # stand-in for a synthesized dub clip

    total = 6.0
    clips = [(2.0, "/tmp/clip_tone.wav")]  # active roughly 2.0-3.5s
    # normalize_background=False here: this test is about the raw mixing/
    # attenuation math (offsets, layering), not loudness normalization --
    # that's covered by its own dedicated regression test below, since a
    # pure test tone doesn't behave like normal program material under
    # EBU R128 loudness measurement (see that test's docstring).
    assemble_track_over_background(
        clips, total, "/tmp/bg_tone.wav", "/tmp/assembled_over_bg.wav",
        sample_rate=SR, background_gain_db=-4.0, normalize_background=False,
    )

    dur = probe_duration("/tmp/assembled_over_bg.wav")
    assert abs(dur - total) < 0.1, dur

    samples = read_pcm("/tmp/assembled_over_bg.wav")

    # Before the clip starts: background tone should still be present (not
    # silence), just attenuated -- this is the whole point of "over
    # background" vs. plain assemble_track's silence-elsewhere behavior.
    bg_only_rms = rms_window(samples, 0.3, 1.7)
    assert bg_only_rms > 1000, f"expected attenuated background tone, got rms={bg_only_rms}"

    # Compare against the raw (un-mixed) background tone to confirm the mix
    # actually attenuated it (~-4dB) rather than passing it through untouched.
    raw_bg_samples = read_pcm("/tmp/bg_tone.wav")
    raw_bg_rms = rms_window(raw_bg_samples, 0.3, 1.7)
    assert bg_only_rms < raw_bg_rms * 0.9, (
        f"background should be attenuated in the mix, "
        f"got mixed={bg_only_rms} vs raw={raw_bg_rms}"
    )

    # During the clip's active window, energy should be noticeably higher
    # than the background-only window, since the clip is layered on top of
    # (not replacing) the background.
    active_rms = rms_window(samples, 2.2, 3.3)
    assert active_rms > bg_only_rms * 1.3, (
        f"expected clip+background to be louder than background alone, "
        f"active={active_rms} vs bg_only={bg_only_rms}"
    )

    # After the clip ends, should fall back toward the background-only level.
    after_rms = rms_window(samples, 4.0, 5.7)
    assert after_rms > 1000, f"expected background tone to continue after clip ends, got rms={after_rms}"
    assert after_rms < active_rms, "should be quieter after the clip ends than during it"

    print("assemble_track_over_background OK: background present throughout "
          f"(attenuated), clip layered on top (bg_only={bg_only_rms:.0f}, "
          f"active={active_rms:.0f}, raw_bg={raw_bg_rms:.0f})")


def test_assemble_over_background_normalizes_regardless_of_source_loudness():
    # Regression test for a real bug: Demucs' separated "instrumental" stem
    # can come back at wildly different, unpredictable loudness from one
    # track to the next -- measured as low as -54dB mean volume for some
    # sources. A flat dB attenuation applied on top of that arbitrary level
    # meant the background could end up essentially inaudible under the
    # narration for some videos while being fine for others, entirely
    # depending on how loud Demucs' output happened to come out.
    # normalize_background (on by default) should make the *audible* level
    # of the background in the final mix land in a similar ballpark
    # regardless of how loud or quiet the source track was.
    make_tone("/tmp/loud_source_bg.wav", 220, 6.0)  # a normal, near-full-scale source
    subprocess.run(  # simulate an unusually quiet Demucs output (~30dB down)
        ["ffmpeg", "-y", "-i", "/tmp/loud_source_bg.wav", "-af", "volume=-30dB",
         "/tmp/quiet_source_bg.wav"],
        capture_output=True, check=True,
    )

    assemble_track_over_background(
        [], 6.0, "/tmp/loud_source_bg.wav", "/tmp/mix_from_loud_source.wav", sample_rate=SR,
    )
    assemble_track_over_background(
        [], 6.0, "/tmp/quiet_source_bg.wav", "/tmp/mix_from_quiet_source.wav", sample_rate=SR,
    )

    loud_source_rms = rms_window(read_pcm("/tmp/mix_from_loud_source.wav"), 1.0, 5.0)
    quiet_source_rms = rms_window(read_pcm("/tmp/mix_from_quiet_source.wav"), 1.0, 5.0)

    # Neither should be anywhere near silent...
    assert quiet_source_rms > 300, (
        f"a quiet-source background still ended up nearly inaudible after "
        f"normalization: rms={quiet_source_rms}"
    )
    # ...and despite a ~30dB gap between the two *sources*, the two *mixed
    # outputs* should land within a much smaller range of each other --
    # proof the normalization is actually doing its job rather than just
    # passing through whatever level Demucs happened to hand back.
    ratio = max(loud_source_rms, quiet_source_rms) / max(1.0, min(loud_source_rms, quiet_source_rms))
    assert ratio < 3.0, (
        f"expected similar audible background loudness regardless of a ~30dB "
        f"gap in source loudness, got loud_source={loud_source_rms:.0f} "
        f"quiet_source={quiet_source_rms:.0f} (ratio {ratio:.2f}x)"
    )

    print("background loudness normalization OK -- a ~30dB gap in source "
          f"loudness (Demucs-style unpredictability) narrowed to a "
          f"{ratio:.2f}x ratio in the final mix (loud_source={loud_source_rms:.0f}, "
          f"quiet_source={quiet_source_rms:.0f})")


def test_assemble_survives_low_fd_limit_with_many_clips():
    # Regression test for a real crash: a ~15-minute video with 383 caption
    # segments produced a single ffmpeg command with 384 simultaneous open
    # inputs (one per clip, plus the background track), which blew past
    # macOS's default per-process file-descriptor limit (commonly 256) and
    # crashed with a cryptic "exit status 232" -- no clear error message,
    # since the bare subprocess.CalledProcessError doesn't include stderr.
    #
    # This test reproduces that failure mode directly: artificially lower
    # this process's fd soft limit well below the number of clips we're
    # about to assemble, then confirm assemble_track/assemble_track_over_
    # background raise it back internally and succeed anyway -- rather than
    # crashing the way the real run did.
    make_tone("/tmp/many_clip_tone.wav", 660, 0.05)

    n_clips = 300
    clips = [(i * 0.5, "/tmp/many_clip_tone.wav") for i in range(n_clips)]
    total = n_clips * 0.5 + 1.0

    soft_before, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    low_limit = min(soft_before, 200)  # well below n_clips + background input
    if hard != resource.RLIM_INFINITY and hard < low_limit:
        pytest.skip("sandbox hard fd limit is already below the test's target -- can't lower further")
    resource.setrlimit(resource.RLIMIT_NOFILE, (low_limit, hard))
    try:
        confirmed_soft, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
        assert confirmed_soft <= low_limit, "test setup didn't actually lower the limit"

        # Plain assemble_track: n_clips simultaneous inputs, no background.
        assemble_track(clips, total, "/tmp/many_clips_assembled.wav", sample_rate=SR)
        assert abs(probe_duration("/tmp/many_clips_assembled.wav") - total) < 0.2

        # assemble_track_over_background: n_clips + 1 simultaneous inputs --
        # this is the exact shape of the real crash (384 = 383 clips + 1 bg).
        make_tone("/tmp/many_clip_bg.wav", 220, total)
        assemble_track_over_background(
            clips, total, "/tmp/many_clip_bg.wav",
            "/tmp/many_clips_assembled_over_bg.wav", sample_rate=SR,
            normalize_background=False,
        )
        assert abs(probe_duration("/tmp/many_clips_assembled_over_bg.wav") - total) < 0.2
    finally:
        # Restore whatever the limit was before this test touched it, so we
        # don't leak a lowered fd limit into other tests running in the same
        # process.
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft_before, hard))

    print(f"survived {n_clips}-clip assembly despite a {low_limit}-fd process "
          f"limit (started at soft={soft_before}) -- internal fd-limit raise worked")


def test_ffmpeg_failure_surfaces_real_error_detail():
    # Regression test for the flip side of the same real bug report: when
    # ffmpeg *does* fail, the error the user sees needs to explain why, not
    # just "returned non-zero exit status 232" with no further detail --
    # that's what made the original report so hard to diagnose (it took two
    # separate message fragments just to see the tail of the ffmpeg command).
    with pytest.raises(RuntimeError) as exc_info:
        assemble_track([(0.0, "/tmp/definitely_does_not_exist_12345.wav")], 2.0,
                        "/tmp/should_not_be_created.wav", sample_rate=SR)
    msg = str(exc_info.value)
    assert "ffmpeg" in msg.lower()
    # Should include *some* real detail from ffmpeg's stderr, not just a bare
    # "exit status N" with nothing else -- e.g. ffmpeg's own "No such file"
    # complaint about the missing input.
    assert "Details:" in msg or "no such file" in msg.lower()
    print(f"error surfacing OK -- got real detail instead of a bare exit code: {msg[:200]}")


if __name__ == "__main__":
    test_stretch_speeds_up_and_hits_target_duration()
    test_stretch_slows_down_and_pads_to_target()
    test_assemble_places_clips_at_correct_offsets()
    test_assemble_over_background_keeps_background_everywhere_and_layers_clips()
    test_assemble_over_background_normalizes_regardless_of_source_loudness()
    test_assemble_survives_low_fd_limit_with_many_clips()
    test_ffmpeg_failure_surfaces_real_error_detail()
    print("\nALL AUDIO ASSEMBLY TESTS PASSED")
