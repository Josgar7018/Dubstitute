"""
Isolated tests for redub.py's Piper voice-download logic.

Piper does NOT auto-download voice models on first use -- confirmed against
the project's own CLI docs (you have to run `python3 -m piper.download_voices
<voice>` yourself first, or every synthesis attempt fails). That's the real
bug behind a genuine "Command 'piper' ... returned non-zero exit status 1"
failure hit while testing this app for real. redub.py now handles the
download itself before ever invoking `piper`.

Piper isn't actually installed in this sandbox (no network), so these
monkeypatch subprocess.run to verify the *logic* -- that a missing model
triggers exactly one download attempt with the right arguments, that an
already-cached model triggers none, and that a real failure's stderr detail
actually reaches the exception message instead of a bare "exit status 1".
"""
import shutil
import subprocess
import tempfile
from pathlib import Path

import redub


class FakeCompletedProcess:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def test_ensure_piper_voice_skips_download_if_already_cached():
    calls = []
    orig_dir = redub.PIPER_VOICES_DIR
    tmp_dir = Path(tempfile.mkdtemp())
    redub.PIPER_VOICES_DIR = tmp_dir
    try:
        (tmp_dir / "en_US-lessac-medium.onnx").write_bytes(b"fake model bytes")

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return FakeCompletedProcess(returncode=0)

        orig_run = subprocess.run
        subprocess.run = fake_run
        try:
            redub._ensure_piper_voice("en_US-lessac-medium")
        finally:
            subprocess.run = orig_run

        assert calls == [], f"should not have attempted a download, but called: {calls}"
    finally:
        redub.PIPER_VOICES_DIR = orig_dir
        shutil.rmtree(tmp_dir, ignore_errors=True)
    print("ensure_piper_voice skip-if-cached OK")


def test_ensure_piper_voice_downloads_if_missing():
    calls = []
    orig_dir = redub.PIPER_VOICES_DIR
    tmp_dir = Path(tempfile.mkdtemp())
    redub.PIPER_VOICES_DIR = tmp_dir
    try:
        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            # simulate the download actually creating the file, like the
            # real `python3 -m piper.download_voices` would
            (tmp_dir / "en_US-amy-medium.onnx").write_bytes(b"fake model bytes")
            return FakeCompletedProcess(returncode=0)

        orig_run = subprocess.run
        subprocess.run = fake_run
        try:
            redub._ensure_piper_voice("en_US-amy-medium")
        finally:
            subprocess.run = orig_run

        assert len(calls) == 1, f"expected exactly one download attempt, got: {calls}"
        cmd = calls[0]
        assert "piper.download_voices" in " ".join(cmd)
        assert "en_US-amy-medium" in cmd
        assert "--data-dir" in cmd
        assert str(tmp_dir) in cmd
    finally:
        redub.PIPER_VOICES_DIR = orig_dir
        shutil.rmtree(tmp_dir, ignore_errors=True)
    print("ensure_piper_voice downloads-if-missing OK")


def test_ensure_piper_voice_raises_with_detail_on_download_failure():
    orig_dir = redub.PIPER_VOICES_DIR
    tmp_dir = Path(tempfile.mkdtemp())
    redub.PIPER_VOICES_DIR = tmp_dir
    try:
        def fake_run(cmd, **kwargs):
            return FakeCompletedProcess(returncode=1, stderr="404: voice not found")

        orig_run = subprocess.run
        subprocess.run = fake_run
        try:
            try:
                redub._ensure_piper_voice("en_US-nonexistent-voice")
                assert False, "expected RuntimeError"
            except RuntimeError as e:
                assert "404: voice not found" in str(e)
                assert "en_US-nonexistent-voice" in str(e)
        finally:
            subprocess.run = orig_run
    finally:
        redub.PIPER_VOICES_DIR = orig_dir
        shutil.rmtree(tmp_dir, ignore_errors=True)
    print("ensure_piper_voice surfaces real error detail on download failure OK")


def test_tts_piper_surfaces_real_stderr_on_failure():
    orig_dir = redub.PIPER_VOICES_DIR
    tmp_dir = Path(tempfile.mkdtemp())
    redub.PIPER_VOICES_DIR = tmp_dir
    try:
        (tmp_dir / "en_US-lessac-medium.onnx").write_bytes(b"fake")

        def fake_run(cmd, **kwargs):
            if cmd[0] == "piper":
                return FakeCompletedProcess(returncode=1, stderr="onnxruntime: invalid model file")
            return FakeCompletedProcess(returncode=0)

        orig_run = subprocess.run
        subprocess.run = fake_run
        try:
            try:
                redub.tts_piper("hello world", "/tmp/wont_be_written.wav", voice="en_US-lessac-medium")
                assert False, "expected RuntimeError"
            except RuntimeError as e:
                assert "onnxruntime: invalid model file" in str(e)
        finally:
            subprocess.run = orig_run
    finally:
        redub.PIPER_VOICES_DIR = orig_dir
        shutil.rmtree(tmp_dir, ignore_errors=True)
    print("tts_piper surfaces real subprocess error detail OK "
          "(previously this was just a bare 'exit status 1')")


def test_tts_piper_defaults_to_bryce_voice():
    # locks in the requested default: Bryce should be used when no voice is
    # specified, both as the first PIPER_VOICES entry (what the UI's
    # dropdown auto-selects) and as tts_piper's own internal fallback.
    assert redub.PIPER_VOICES[0]["id"] == "en_US-bryce-medium"

    orig_dir = redub.PIPER_VOICES_DIR
    tmp_dir = Path(tempfile.mkdtemp())
    redub.PIPER_VOICES_DIR = tmp_dir
    try:
        (tmp_dir / "en_US-bryce-medium.onnx").write_bytes(b"fake")
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return FakeCompletedProcess(returncode=0)

        orig_run = subprocess.run
        subprocess.run = fake_run
        try:
            redub.tts_piper("hello", "/tmp/wont_be_written.wav", voice=None)
        finally:
            subprocess.run = orig_run

        piper_calls = [c for c in calls if c[0] == "piper"]
        assert len(piper_calls) == 1
        assert "en_US-bryce-medium" in piper_calls[0]
    finally:
        redub.PIPER_VOICES_DIR = orig_dir
        shutil.rmtree(tmp_dir, ignore_errors=True)
    print("tts_piper defaults to en_US-bryce-medium OK")


if __name__ == "__main__":
    test_ensure_piper_voice_skips_download_if_already_cached()
    test_ensure_piper_voice_downloads_if_missing()
    test_ensure_piper_voice_raises_with_detail_on_download_failure()
    test_tts_piper_surfaces_real_stderr_on_failure()
    test_tts_piper_defaults_to_bryce_voice()
    print("\nALL REDUB TTS TESTS PASSED")
