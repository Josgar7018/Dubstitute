"""
Tests for the live preview while dubbing: redub.run()'s on_plan/on_clip
hooks, and app.py's preview endpoints (per-line clips as they finish, and
Range support on the source video so the preview player can seek).

Run from the dubstitute folder with the venv active:
    python3 test_live_preview.py
Needs ffmpeg on PATH. Uses a fake TTS voice, no Piper needed.
"""
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import requests

import app as appmod
import redub

SR = 24000


def fake_tts(text, out_wav, voice=None):
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency=300:duration=1.0:sample_rate={SR}", out_wav],
                   capture_output=True, check=True)


def make_video(path, seconds=10):
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size=160x120:rate=25",
                    "-f", "lavfi", "-i", f"sine=frequency=220:duration={seconds}",
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", path],
                   capture_output=True, check=True)


CAPTIONS = ("WEBVTT\n\n"
            "00:00:00.500 --> 00:00:02.500\nfirst line here\n\n"
            "00:00:03.000 --> 00:00:05.000\nsecond line here\n\n"
            "00:00:06.000 --> 00:00:08.000\nthird line here\n\n")


def test_redub_run_hooks():
    tmp = Path(tempfile.mkdtemp())
    try:
        make_video(str(tmp / "v.mp4"))
        (tmp / "c.vtt").write_text(CAPTIONS)
        redub.TTS_BACKENDS["test"] = fake_tts
        plans, clips = [], []
        redub.run(None, str(tmp / "out.mp4"), "test", None, False,
                  local_video=str(tmp / "v.mp4"), local_captions=str(tmp / "c.vtt"),
                  preserve_background=False, on_plan=plans.append,
                  on_clip=lambda i, start, path: clips.append((i, start, Path(path).exists())))
        assert plans == [[(0.5, 2.5), (3.0, 5.0), (6.0, 8.0)]], plans
        assert clips == [(0, 0.5, True), (1, 3.0, True), (2, 6.0, True)], clips
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("redub.run preview hooks OK")


def test_app_preview_endpoints():
    redub.TTS_BACKENDS["test"] = fake_tts
    server = appmod.find_server(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    tmp = Path(tempfile.mkdtemp())
    try:
        make_video(str(tmp / "v.mp4"))
        job = requests.post(f"{base}/api/jobs").json()["job_id"]
        requests.put(f"{base}/api/jobs/{job}/video", data=(tmp / "v.mp4").read_bytes(),
                     headers={"X-Filename": "v.mp4"})
        requests.put(f"{base}/api/jobs/{job}/captions", data=CAPTIONS.encode(),
                     headers={"X-Filename": "c.vtt"})
        requests.post(f"{base}/api/jobs/{job}/start", json={"tts": "test"})
        deadline = time.time() + 60
        while time.time() < deadline:
            st = requests.get(f"{base}/api/jobs/{job}/status").json()
            if st["state"] in ("done", "error"):
                break
            time.sleep(0.2)
        assert st["state"] == "done", st
        assert st["preview"]["ready"] == 3 and len(st["preview"]["plan"]) == 3, st["preview"]
        r = requests.get(f"{base}/api/jobs/{job}/preview/clip/1")
        assert r.status_code == 200 and r.content[:4] == b"RIFF"
        assert requests.get(f"{base}/api/jobs/{job}/preview/clip/3").status_code == 404
        assert requests.get(f"{base}/api/jobs/{job}/preview/clip/x").status_code == 404
        assert requests.get(f"{base}/api/jobs/{job}/preview/background").status_code == 404
        part = requests.get(f"{base}/api/jobs/{job}/video", headers={"Range": "bytes=0-99"})
        assert part.status_code == 206 and len(part.content) == 100
        res = requests.get(f"{base}/api/jobs/{job}/result", headers={"Range": "bytes=0-9"})
        assert res.status_code == 206 and res.headers["Content-Type"] == "video/mp4"
    finally:
        server.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
    print("app preview endpoints OK")


if __name__ == "__main__":
    test_redub_run_hooks()
    test_app_preview_endpoints()
    print("\nALL LIVE PREVIEW TESTS PASSED")
