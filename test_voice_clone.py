"""
Real (no mocking of ffmpeg) tests for voice_clone.py's recording/stitching
logic -- the parts that don't need torch/coqui-tts installed, which this
sandbox can't do (no network for those large packages). The actual
tts_clone() synthesis call and device-selection logic get isolated/mocked
tests further down, since torch genuinely isn't available here.

Every test points voice_clone's module-level paths at a fresh temp
directory first, so nothing here touches the real project's cloned_voice/
folder.
"""
import shutil
import subprocess
import tempfile
from pathlib import Path

import voice_clone


def _make_test_dirs():
    tmp_dir = Path(tempfile.mkdtemp())
    voice_clone.VOICE_DIR = tmp_dir
    voice_clone.SAMPLES_DIR = tmp_dir / "samples"
    voice_clone.REFERENCE_WAV = tmp_dir / "reference_voice.wav"
    return tmp_dir


def _make_webm_clip(duration=1.0, freq=300):
    """Simulate a browser MediaRecorder clip: a short opus-in-webm file."""
    fd_path = tempfile.mktemp(suffix=".webm")
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi",
         "-i", f"sine=frequency={freq}:duration={duration}:sample_rate=48000",
         "-c:a", "libopus", fd_path],
        check=True, capture_output=True,
    )
    return Path(fd_path).read_bytes()


def _probe(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    )
    return float(out.stdout.strip())


def _probe_channels_rate(path):
    channels = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=channels", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    rate = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=sample_rate", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    return int(channels), int(rate)


def test_has_reference_voice_false_initially():
    tmp = _make_test_dirs()
    try:
        assert voice_clone.has_reference_voice() is False
        assert voice_clone.reference_recorded_at() is None
        assert voice_clone.list_samples() == []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("has_reference_voice starts False OK")


def test_save_sample_converts_webm_to_correct_wav():
    tmp = _make_test_dirs()
    try:
        raw = _make_webm_clip(duration=1.2)
        out_path = voice_clone.save_sample(1, raw, suffix=".webm")
        assert out_path.exists()
        dur = _probe(out_path)
        assert 1.0 <= dur <= 1.5, f"unexpected duration {dur}"
        channels, rate = _probe_channels_rate(out_path)
        assert channels == 1, f"expected mono, got {channels}"
        assert rate == voice_clone.SAMPLE_RATE, f"expected {voice_clone.SAMPLE_RATE}Hz, got {rate}"
        # the temp incoming file should be cleaned up
        assert not (voice_clone.SAMPLES_DIR / "_incoming_01.webm").exists()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("save_sample converts webm->wav with correct format OK")


def test_stitch_reference_concatenates_and_respects_cap():
    tmp = _make_test_dirs()
    try:
        for i in range(1, 6):
            raw = _make_webm_clip(duration=3.0, freq=200 + i * 20)
            voice_clone.save_sample(i, raw, suffix=".webm")
        assert len(voice_clone.list_samples()) == 5

        ref = voice_clone.stitch_reference(max_duration=8.0)
        assert ref == voice_clone.REFERENCE_WAV
        assert voice_clone.has_reference_voice() is True
        dur = _probe(ref)
        # should stop once it crosses the 8s cap, not concatenate all 15s --
        # 3 clips of 3s each = 9s is the first point >= 8s
        assert 8.0 <= dur <= 9.5, f"expected ~9s (3 clips), got {dur}"
        assert voice_clone.reference_recorded_at() is not None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("stitch_reference concatenates in order and respects max_duration OK")


def test_stitch_reference_uses_all_samples_if_under_cap():
    tmp = _make_test_dirs()
    try:
        for i in range(1, 3):
            raw = _make_webm_clip(duration=1.0)
            voice_clone.save_sample(i, raw, suffix=".webm")
        ref = voice_clone.stitch_reference(max_duration=20.0)
        dur = _probe(ref)
        assert 1.8 <= dur <= 2.3, f"expected ~2s (both clips), got {dur}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("stitch_reference uses everything when under the cap OK")


def test_stitch_reference_raises_with_no_samples():
    tmp = _make_test_dirs()
    try:
        try:
            voice_clone.stitch_reference()
            assert False, "expected RuntimeError"
        except RuntimeError as e:
            assert "No voice samples" in str(e)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("stitch_reference raises clearly with no samples OK")


def test_clear_reference_removes_everything():
    tmp = _make_test_dirs()
    try:
        voice_clone.save_sample(1, _make_webm_clip(1.0), suffix=".webm")
        voice_clone.stitch_reference()
        assert voice_clone.has_reference_voice() is True

        voice_clone.clear_reference()
        assert voice_clone.has_reference_voice() is False
        assert voice_clone.list_samples() == []
        assert not voice_clone.SAMPLES_DIR.exists()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("clear_reference removes samples + reference clip OK")


def test_delete_sample_removes_one():
    tmp = _make_test_dirs()
    try:
        voice_clone.save_sample(1, _make_webm_clip(1.0), suffix=".webm")
        voice_clone.save_sample(2, _make_webm_clip(1.0), suffix=".webm")
        assert len(voice_clone.list_samples()) == 2
        voice_clone.delete_sample(1)
        remaining = voice_clone.list_samples()
        assert len(remaining) == 1
        assert "sample_02" in remaining[0].name
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("delete_sample removes exactly the targeted sample OK")


def test_tts_clone_raises_clear_error_without_reference():
    tmp = _make_test_dirs()
    try:
        try:
            voice_clone.tts_clone("hello", "/tmp/wont_be_written.wav")
            assert False, "expected RuntimeError"
        except RuntimeError as e:
            assert "record your voice" in str(e)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("tts_clone refuses clearly when no reference voice exists yet "
          "(without needing torch installed to fail this fast) OK")


class _FakeMPS:
    def __init__(self, available):
        self._available = available

    def is_available(self):
        return self._available


class _FakeBackends:
    def __init__(self, mps_available):
        self.mps = _FakeMPS(mps_available)


class _FakeTorch:
    def __init__(self, mps_available=False, cuda_available=False):
        self.backends = _FakeBackends(mps_available)
        self._cuda_available = cuda_available

    class _Cuda:
        pass

    @property
    def cuda(self):
        outer = self

        class _C:
            @staticmethod
            def is_available():
                return outer._cuda_available
        return _C()


def test_pick_device_prefers_mps_then_cuda_then_cpu():
    assert voice_clone._pick_device(_FakeTorch(mps_available=True, cuda_available=True)) == "mps"
    assert voice_clone._pick_device(_FakeTorch(mps_available=False, cuda_available=True)) == "cuda"
    assert voice_clone._pick_device(_FakeTorch(mps_available=False, cuda_available=False)) == "cpu"
    print("device selection order (mps > cuda > cpu) OK")


if __name__ == "__main__":
    test_has_reference_voice_false_initially()
    test_save_sample_converts_webm_to_correct_wav()
    test_stitch_reference_concatenates_and_respects_cap()
    test_stitch_reference_uses_all_samples_if_under_cap()
    test_stitch_reference_raises_with_no_samples()
    test_clear_reference_removes_everything()
    test_delete_sample_removes_one()
    test_tts_clone_raises_clear_error_without_reference()
    test_pick_device_prefers_mps_then_cuda_then_cpu()
    print("\nALL VOICE_CLONE TESTS PASSED")
