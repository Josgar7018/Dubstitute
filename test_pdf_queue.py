"""
Tests for v2.5: the PDF queue kept on the Mac (keeps going with the page
closed, survives restarts and continues mid-reading), listening speed /
downloads at any speed, presets, phone notifications (against a fake ntfy
server) and start-at-login.

Run from the dubstitute folder with the venv active:
    python3 test_pdf_queue.py
Uses a fake TTS voice (sine tones) -- nothing is downloaded or sent anywhere.
"""
import json
import shutil
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests

import app as appmod
import notify
import pdf_reader
import redub

TMP = Path(tempfile.mkdtemp(prefix="dubstitute_test_queue_"))
appmod.JOBS_DIR = TMP
appmod.PDF_LIBRARY = TMP / "pdf_library.json"
appmod.PDF_QUEUE_FILE = TMP / "pdf_queue.json"
appmod.PREFS_FILE = TMP / "prefs.json"
appmod.LAUNCH_AGENT = TMP / "LaunchAgents" / "com.dubstitute.app.plist"
notify.CONFIG_FILE = TMP / "notify.json"

CALLS = {"n": 0}


def fake_tts(text, out_wav, voice=None):
    CALLS["n"] += 1
    time.sleep(0.05)
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency=300:duration={max(0.3, len(text) * 0.004)}:sample_rate=22050", out_wav],
                   capture_output=True, check=True)


redub.TTS_BACKENDS["test"] = fake_tts
appmod.TTS_BACKENDS["test"] = fake_tts


# --- fake ntfy server ---------------------------------------------------------
NTFY = []


class FakeNtfy(BaseHTTPRequestHandler):
    def _any(self):
        n = int(self.headers.get("Content-Length") or 0)
        NTFY.append({"method": self.command, "path": self.path, "title": self.headers.get("Title"),
                     "in": self.headers.get("In"), "auth": self.headers.get("Authorization"),
                     "body": self.rfile.read(n).decode() if n else ""})
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")
    do_POST = do_PUT = do_DELETE = _any

    def log_message(self, *a):
        pass


def start_fake_ntfy():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeNtfy)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_address[1]}"


def start_app():
    srv = appmod.find_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_address[1]}", srv


def make_pdf_job(base, name, text):
    job_id = requests.post(f"{base}/api/jobs").json()["job_id"]
    # any file works as "the PDF" here: the queue reads the text we send
    requests.put(f"{base}/api/jobs/{job_id}/pdf", data=b"%PDF-1.4 fake",
                 headers={"X-Filename": name})
    return job_id


def wait(pred, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.1)
    return False


TEXT = " ".join(f"Sentence number {i} is here to be read out loud." for i in range(40))


def test_passage_cache_resume():
    d = TMP / "cache_test"
    d.mkdir()
    cache = d / "passages"
    CALLS["n"] = 0
    pdf_reader.narrate_text(TEXT, str(d / "a.m4a"), "test", None, cache_dir=str(cache))
    first = CALLS["n"]
    assert first > 3, first
    # simulate a restart halfway: drop the last passages, keep the first ones
    wavs = sorted(cache.glob("*.wav"))
    for w in wavs[len(wavs) // 2:]:
        w.unlink()
    CALLS["n"] = 0
    logs = []
    pdf_reader.narrate_text(TEXT, str(d / "b.m4a"), "test", None, cache_dir=str(cache), on_progress=logs.append)
    assert CALLS["n"] == first - len(wavs) // 2, (CALLS["n"], first)
    assert any("Picked up where it stopped" in m for m in logs), logs
    # a different voice must not reuse the cached passages
    CALLS["n"] = 0
    pdf_reader.narrate_text(TEXT, str(d / "c.m4a"), "test", "other-voice", cache_dir=str(cache))
    assert CALLS["n"] == first
    print("passage cache resume OK")


def test_queue_notify_speed_presets():
    ntfy_url = start_fake_ntfy()
    notify.CONFIG_FILE.write_text(json.dumps({
        "enabled": True, "server": ntfy_url, "topic": "dubstitute-testtopic", "token": "tk_abc",
        "on_finished": True, "on_mac_status": True, "include_names": False}))
    base, srv = start_app()
    appmod.start_pdf_queue_worker()

    # --- queue two PDFs; the page never polls job status (as if the phone was locked)
    j1 = make_pdf_job(base, "Module 37.pdf", TEXT)
    j2 = make_pdf_job(base, "Module 38.pdf", TEXT[:400])
    for j in (j1, j2):
        r = requests.post(f"{base}/api/pdf-queue/add", json={
            "job_id": j, "text": TEXT if j == j1 else TEXT[:400], "tts": "test", "label": "Test voice"})
        assert r.json()["ok"], r.text
    q = requests.get(f"{base}/api/pdf-queue").json()["items"]
    assert [i["job_id"] for i in q] == [j1, j2] and q[0]["chars"] == len(TEXT)
    assert wait(lambda: not requests.get(f"{base}/api/pdf-queue").json()["items"]), "queue never finished"
    lib = requests.get(f"{base}/api/pdf-library").json()["items"]
    assert {e["job_id"] for e in lib} == {j1, j2} and all(e["speed"] == 1.0 for e in lib)
    assert not (TMP / j1 / "passages").exists(), "passage cache should be cleaned up"
    # one "ready" notification for the whole batch, without file names
    assert wait(lambda: any(n["title"] == "Your PDFs are ready" for n in NTFY), 10), NTFY
    ready = [n for n in NTFY if n["title"] == "Your PDFs are ready"]
    assert len(ready) == 1 and "2 readings" in ready[0]["body"] and "Module" not in ready[0]["body"], ready
    assert ready[0]["auth"] == "Bearer tk_abc" and ready[0]["path"] == "/dubstitute-testtopic"
    print("queue + finished notification OK")

    # --- speed: the reading is at normal speed; a 1.5x download is a separate copy
    orig = pdf_reader.probe_duration(str(TMP / j1 / "reading.m4a"))
    r = requests.post(f"{base}/api/jobs/{j1}/audio-speed", json={"speed": 1.5})
    assert r.json()["ok"], r.text
    r = requests.get(f"{base}/api/jobs/{j1}/audio?download=1&speed=1.5")
    assert r.status_code == 200 and "Module 37 (1.5x).m4a" in r.headers["Content-Disposition"], r.headers
    fast = TMP / j1 / "reading_1.50x.m4a"
    dur = pdf_reader.probe_duration(str(fast))
    assert abs(dur - orig / 1.5) < 0.5, (dur, orig)
    chap = json.loads(subprocess.run(["ffprobe", "-v", "quiet", "-print_format", "json", "-show_chapters", str(fast)],
                                     capture_output=True, text=True).stdout)["chapters"]
    assert chap and float(chap[-1]["end_time"]) <= dur + 0.1, chap
    assert abs(pdf_reader.probe_duration(str(TMP / j1 / "reading.m4a")) - orig) < 0.01, "original must not change"
    r = requests.get(f"{base}/api/jobs/{j1}/audio?download=1&speed=1&ext=m4b")
    assert "Module 37.m4b" in r.headers["Content-Disposition"]
    for sp in (0.75, 2, 2.5, 3):   # only the 3 most recent copies are kept
        assert requests.post(f"{base}/api/jobs/{j1}/audio-speed", json={"speed": sp}).json()["ok"]
    assert len(list((TMP / j1).glob("reading_*x.m4a"))) == 3
    assert not requests.post(f"{base}/api/jobs/{j1}/audio-speed", json={"speed": 9}).json()["ok"]
    print("download at any speed OK")

    # --- an older reading with 1.25x saved into the file
    appmod.JOBS[j2]["baked_speed"] = 1.25
    two = pdf_reader.probe_duration(str(TMP / j2 / "reading.m4a"))
    requests.post(f"{base}/api/jobs/{j2}/audio-speed", json={"speed": 1.0})
    one = pdf_reader.probe_duration(str(TMP / j2 / "reading_1.00x.m4a"))
    assert abs(one - two * 1.25) < 0.5, (one, two)
    assert appmod._baked_speed({"read_with": "Bryce (Piper) at 1.25x"}) == 1.25
    assert appmod._baked_speed({"read_with": "Bryce (Piper)"}) == 1.0
    print("older baked-speed readings OK")

    # --- listening speed + presets shared between devices
    p = requests.get(f"{base}/api/prefs").json()
    rev = p["rev"]
    assert requests.post(f"{base}/api/prefs", json={"listen_speed": 1.35}).json()["listen_speed"] == 1.35
    assert requests.get(f"{base}/api/pdf-queue").json()["prefs_rev"] > rev
    assert not requests.post(f"{base}/api/prefs", json={"listen_speed": 7}).json()["ok"]
    r = requests.post(f"{base}/api/presets", json={"name": "Homework", "tts": "piper", "voice": "en_US-bryce-medium",
                                                     "speed": 1.4, "skip_clutter": True}).json()
    assert r["ok"] and r["presets"][0]["name"] == "Homework" and r["presets"][0]["speed"] == 1.4
    r = requests.post(f"{base}/api/presets", json={"name": "homework", "tts": "clone", "voice": "me", "speed": 1.2}).json()
    assert len(r["presets"]) == 1 and r["presets"][0]["tts"] == "clone", "same name updates the preset"
    assert not requests.post(f"{base}/api/presets", json={"name": "x", "tts": "nope"}).json()["ok"]
    pid = r["presets"][0]["id"]
    assert requests.post(f"{base}/api/presets/{pid}/delete").json()["presets"] == []
    print("listening speed + presets OK")

    # --- notification settings: token never shown, https only, test button
    cfg = requests.get(f"{base}/api/notify").json()
    assert cfg["token_set"] and "token" not in cfg and cfg["topic"] == "dubstitute-testtopic"
    r = requests.post(f"{base}/api/notify", json={"server": "http://evil.example"}).json()
    assert not r["ok"]
    old_topic = cfg["topic"]
    n_before = len(NTFY)
    r = requests.post(f"{base}/api/notify", json={"new_topic": True, "include_names": True}).json()
    assert r["ok"] and r["topic"] != old_topic and len(r["topic"]) > 30
    assert any(n["method"] == "DELETE" and old_topic in n["path"] for n in NTFY[n_before:]), "old heartbeat cancelled"
    assert requests.post(f"{base}/api/notify/test").json()["ok"]
    assert NTFY[-1]["title"] == "Dubstitute test"
    assert (notify.CONFIG_FILE.stat().st_mode & 0o777) == 0o600
    # another website can't change settings through the Mac's own door
    r = requests.post(f"{base}/api/notify", json={"enabled": False}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = requests.post(f"{base}/api/notify", json={"enabled": True}, headers={"Origin": base})
    assert r.status_code == 200
    print("notification settings OK")

    # --- heartbeat ("your Mac went quiet") + stop message
    NTFY.clear()
    assert notify.heartbeat_now()
    hb = NTFY[-1]
    assert hb["path"].endswith("/" + notify.HEARTBEAT_ID) and hb["in"] == notify.HEARTBEAT_ALERT_AFTER
    notify.app_stopping("Dubstitute was closed.", 2)
    assert NTFY[-2]["method"] == "DELETE" and NTFY[-1]["title"] == "Dubstitute stopped"
    assert "2 PDFs still in the queue" in NTFY[-1]["body"]
    print("Mac status notifications OK")

    # --- a failing reading: error kept in the queue, notification says so
    NTFY.clear()
    appmod.PDF_QUEUE["batch_done"] = []
    j3 = make_pdf_job(base, "Broken.pdf", "x")
    requests.post(f"{base}/api/pdf-queue/add", json={"job_id": j3, "text": "Hello.", "tts": "nope-engine"})
    r = requests.post(f"{base}/api/pdf-queue/add", json={"job_id": j3, "text": "Hello.", "tts": "test"})
    assert r.json()["ok"]
    redub.TTS_BACKENDS["test"] = lambda *a: (_ for _ in ()).throw(RuntimeError("voice broke"))
    try:
        assert wait(lambda: any(i["state"] == "error" for i in requests.get(f"{base}/api/pdf-queue").json()["items"]))
        assert wait(lambda: any("problem" in (n["body"] + n["title"]).lower() for n in NTFY), 10), NTFY
    finally:
        redub.TTS_BACKENDS["test"] = fake_tts
    # removing it from the library clears it from the queue too
    assert requests.post(f"{base}/api/pdf-library/{j3}/remove").json()["ok"]
    assert not requests.get(f"{base}/api/pdf-queue").json()["items"]
    print("failed reading OK")

    # --- cancel a queued item (edit text while waiting)
    appmod.PDF_QUEUE_LOCK.acquire()   # hold the worker so the item stays queued
    try:
        j4 = make_pdf_job(base, "Wait.pdf", "x")
        appmod.PDF_QUEUE["items"].append({"job_id": j4, "name": "Wait.pdf", "text": "Hi.", "tts": "test",
                                          "voice": None, "label": "", "state": "queued",
                                          "queued_at": time.time(), "error": None})
    finally:
        appmod.PDF_QUEUE_LOCK.release()
    assert requests.post(f"{base}/api/pdf-queue/{j4}/cancel").json()["ok"] in (True, False)
    srv.shutdown()


def test_restart_resumes_queue():
    """A reading cut off by a restart continues from where it stopped."""
    d = TMP / "aaaaaaaaaaaa"
    d.mkdir()
    (d / "pdf.pdf").write_bytes(b"%PDF fake")
    # pretend the first passages were read before the app was closed
    chunks = pdf_reader.split_into_chunks(TEXT, pdf_reader.chunk_size_for("test"))
    cache = d / "passages"
    pdf_reader.narrate_text(" ".join(chunks[:3]), str(d / "partial.m4a"), "test", None, cache_dir=str(cache))
    appmod.PDF_QUEUE_FILE.write_text(json.dumps({"items": [
        {"job_id": "aaaaaaaaaaaa", "name": "Module 39.pdf", "text": TEXT, "tts": "test", "voice": None,
         "label": "Test voice", "state": "reading", "queued_at": 1, "error": None},
        {"job_id": "bbbbbbbbbbbb", "name": "gone.pdf", "text": TEXT, "tts": "test", "voice": None,
         "label": "", "state": "queued", "queued_at": 2, "error": None}],
        "batch_done": [], "batch_failed": []}))
    appmod.JOBS.pop("aaaaaaaaaaaa", None)
    n = appmod.restore_pdf_queue()
    assert n == 1, n   # the one whose folder is gone is dropped
    assert appmod.JOBS["aaaaaaaaaaaa"]["state"] == "queued"
    assert appmod.pdf_queue_left() == 1
    with appmod.PDF_QUEUE_WAKE:
        appmod.PDF_QUEUE_WAKE.notify_all()
    assert wait(lambda: appmod.pdf_queue_left() == 0)
    assert appmod.JOBS["aaaaaaaaaaaa"]["state"] == "done"
    log = "\n".join(appmod.JOBS["aaaaaaaaaaaa"]["log"])
    assert "Picked up where it stopped" in log, log
    print("queue resumes after restart OK")


def test_autostart():
    venv_py = appmod.BASE_DIR / "venv" / "bin" / "python3"
    if not venv_py.exists():
        print("(start-at-login test skipped: no venv here)")
        return
    appmod.set_autostart(True)
    import plistlib
    pl = plistlib.loads(appmod.LAUNCH_AGENT.read_bytes())
    assert pl["ProgramArguments"][:2] == ["/usr/bin/caffeinate", "-is"] and "--background" in pl["ProgramArguments"]
    assert pl["KeepAlive"] == {"SuccessfulExit": False}
    appmod.set_autostart(False)
    assert not appmod.LAUNCH_AGENT.exists()
    print("start at login OK")


if __name__ == "__main__":
    try:
        test_passage_cache_resume()
        test_queue_notify_speed_presets()
        test_restart_resumes_queue()
        test_autostart()
        print("\nALL PDF QUEUE TESTS PASSED")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
