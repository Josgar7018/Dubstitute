"""
Tests for vocal_removal.py that don't require Demucs (or its torch/
torchaudio dependency chain) to actually be installed -- covering the
file-layout logic and availability/error-message plumbing, which is where
real bugs (wrong path, wrong glob) would show up without needing to run
an actual, slow, GB-scale source-separation model.
"""
from pathlib import Path

from vocal_removal import find_instrumental_output, is_available, DEMUCS_MODEL


def test_find_instrumental_output_standard_layout():
    tmp = Path("/tmp/vocal_removal_test_standard")
    out_root = tmp / "out"
    track_dir = out_root / DEMUCS_MODEL / "my_song"
    track_dir.mkdir(parents=True, exist_ok=True)
    (track_dir / "no_vocals.wav").write_bytes(b"fake-wav-data")
    (track_dir / "vocals.wav").write_bytes(b"fake-wav-data")

    source_audio_path = str(tmp / "my_song.wav")
    result = find_instrumental_output(out_root, source_audio_path)

    assert result == track_dir / "no_vocals.wav", result
    print("find_instrumental_output: standard <out_root>/<model>/<stem>/no_vocals.wav layout OK")


def test_find_instrumental_output_falls_back_to_glob_on_model_mismatch():
    # Simulates a differently-named/versioned Demucs model directory --
    # should still find the file via the defensive glob fallback instead
    # of failing outright over a naming mismatch.
    tmp = Path("/tmp/vocal_removal_test_fallback")
    out_root = tmp / "out"
    track_dir = out_root / "htdemucs_ft" / "another_song"  # not DEMUCS_MODEL
    track_dir.mkdir(parents=True, exist_ok=True)
    (track_dir / "no_vocals.wav").write_bytes(b"fake-wav-data")

    source_audio_path = str(tmp / "another_song.wav")
    result = find_instrumental_output(out_root, source_audio_path)

    assert result == track_dir / "no_vocals.wav", result
    print("find_instrumental_output: falls back to glob for a mismatched model dir name OK")


def test_find_instrumental_output_returns_none_when_missing():
    tmp = Path("/tmp/vocal_removal_test_missing")
    out_root = tmp / "out"
    out_root.mkdir(parents=True, exist_ok=True)

    result = find_instrumental_output(out_root, str(tmp / "nonexistent_track.wav"))
    assert result is None
    print("find_instrumental_output: returns None when no output exists OK")


def test_is_available_reflects_real_import_state():
    # In this sandbox demucs (a heavy torch-based optional dep) isn't
    # installed, so this should honestly report False rather than assume
    # success -- same "don't lie about optional deps" expectation as
    # voice_clone.py's equivalent checks.
    try:
        import demucs  # noqa: F401
        expected = True
    except ImportError:
        expected = False
    assert is_available() == expected
    print(f"is_available() matches real import state (demucs installed: {expected}) OK")


def test_separate_vocals_raises_clear_error_when_demucs_missing():
    import vocal_removal as vr
    if vr.is_available():
        print("skipping (demucs is actually installed in this environment)")
        return
    try:
        vr.separate_vocals("/tmp/does_not_matter.wav", "/tmp/vocal_removal_test_missing_dep_out")
        raise AssertionError("expected RuntimeError when demucs isn't installed")
    except RuntimeError as e:
        assert "demucs" in str(e).lower()
        print("separate_vocals() raises a clear, actionable RuntimeError when demucs is missing OK")


if __name__ == "__main__":
    test_find_instrumental_output_standard_layout()
    test_find_instrumental_output_falls_back_to_glob_on_model_mismatch()
    test_find_instrumental_output_returns_none_when_missing()
    test_is_available_reflects_real_import_state()
    test_separate_vocals_raises_clear_error_when_demucs_missing()
    print("\nALL VOCAL REMOVAL TESTS PASSED")
