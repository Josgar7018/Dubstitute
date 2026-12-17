"""
Tests for v2.7: dubbing a YouTube playlist (pick videos with checkboxes,
then the Mac dubs them one after another; survives restarts).

Run from the dubstitute folder with the venv active:
    python3 test_playlist.py
Uses a fake yt-dlp (makes a short test video with ffmpeg) and a fake TTS
voice (sine tones) -- nothing is downloaded from YouTube.
"""
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import requests

import app as appmod
import notify
import playlist
import redub

TMP = Path(tempfile.mkdtemp(prefix="dubstitute_test_playlist_"))
appmod.JOBS_DIR = TMP
appmod.PDF_LIBRARY = TMP / "pdf_library.json"
appmod.PDF_QUEUE_FILE = TMP / "pdf_queue.json"
appmod.PLAYLIST_FILE = TMP / "playlist_queue.json"
appmod.PREFS_FILE = TMP / "prefs.json"
notify.CONFIG_FILE = TMP / "notify.json"

FAILS = []


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        FAILS.append(what)


# --- fake yt-dlp on PATH --------------------------------------------------------
PLAYLIST_JSON = {
    "_type": "playlist", "id": "PLtest", "title": "Psych lectures",
    "entries": [
        {"_type": "url", "ie_key": "Youtube", "id": "aaaaaaaaaaa", "title": "Lecture 1: Memory",
         "duration": 3.0, "channel": "Prof", "availability": None, "live_status": None},
        {"_type": "url", "ie_key": "Youtube", "id": "bbbbbbbbbbb", "title": "[Private video]",
         "duration": None, "availability": None},
        {"_type": "url", "ie_key": "Youtube", "id": "ccccccccccc", "title": "Lecture 2/3: Sleep",
         "duration": 3.0},
        {"_type": "url", "ie_key": "Youtube", "id": "ddddddddddd", "title": "Lecture 4: Stress",
         "duration": 3.0},
        {"_type": "url", "ie_key": "Youtube", "id": "aaaaaaaaaaa", "title": "Lecture 1 again (dupe)"},
        {"_type": "url", "ie_key": "YoutubeTab", "id": "UCsomething", "title": "Nested tab"},
        {"_type": "url", "ie_key": "Youtube", "id": "eeeeeeeeeee", "title": "Upcoming",
         "live_status": "is_upcoming"},
    ],
}
BIN = TMP / "bin"
BIN.mkdir()
(TMP / "playlist.json").write_text(json.dumps(PLAYLIST_JSON))
FAKE = f'''#!{sys.executable}
import sys, subprocess, pathlib, os
args = sys.argv[1:]
log = pathlib.Path({str(TMP / "ytdlp_calls.txt")!r})
with log.open("a") as f:
    f.write(" ".join(args) + "\\n")
url = args[-1]
if "--flat-playlist" in args:
    if "doesnotexist" in url:
        sys.stderr.write("ERROR: [youtube:tab] PLx: The playlist does not exist.\\n"); sys.exit(1)
    print(open({str(TMP / "playlist.json")!r}).read()); sys.exit(0)
out = args[args.index("-o") + 1]
if "--skip-download" in args:
    if "--write-subs" in args:
        vid = url.split("v=")[-1]
        p = pathlib.Path(out.replace("%(id)s", vid) + ".en.vtt")
        p.write_text("WEBVTT\\n\\n00:00:00.200 --> 00:00:01.200\\nhello there\\n\\n00:00:01.500 --> 00:00:02.600\\nthis is a test\\n")
    sys.exit(0)
if "ddddddddddd" in url:
    sys.stderr.write("ERROR: [youtube] ddddddddddd: Video unavailable\\n"); sys.exit(1)
import time; time.sleep(float(os.environ.get("FAKE_YTDLP_DELAY", "0")))
dest = out.replace("%(ext)s", "mp4")
subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=black:s=160x90:d=3", "-f", "lavfi",
                "-i", "sine=frequency=200:duration=3", "-shortest", "-c:v", "libx264", "-c:a", "aac", dest],
               capture_output=True, check=True)
'''
(BIN / "yt-dlp").write_text(FAKE)
(BIN / "yt-dlp").chmod((BIN / "yt-dlp").stat().st_mode | stat.S_IEXEC)
os.environ["PATH"] = f"{BIN}{os.pathsep}{os.environ['PATH']}"


def fake_tts(text, out_wav, voice=None):
    time.sleep(0.05)
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency=300:duration={max(0.3, len(text) * 0.03)}:sample_rate=22050", out_wav],
                   capture_output=True, check=True)


redub.TTS_BACKENDS["test"] = fake_tts
appmod.TTS_BACKENDS["test"] = fake_tts
# Demucs isn't available in the test machine's sense of "fast" -- skip background isolation
appmod.vocal_removal.is_available = lambda: False
redub.vocal_removal.is_available = lambda: False

SENT = []
notify.send_async = lambda *a, **k: SENT.append(a)


def start_app():
    srv = appmod.find_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_address[1]}"


def wait_for(fn, timeout=60, what="condition"):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.2)
    print(f"  (timed out waiting for {what})")
    return None


# ------------------------------------------------------------------------------
print("Link detection")
C = playlist.classify
check(C("https://www.youtube.com/playlist?list=PL123") == "playlist", "playlist link")
check(C("https://www.youtube.com/watch?v=abcdefghijk&list=PL123&index=2") == "video_in_playlist", "video inside a playlist")
check(C("https://youtu.be/abcdefghijk?list=PL123") == "video_in_playlist", "short link inside a playlist")
check(C("https://www.youtube.com/watch?v=abcdefghijk") == "video", "plain video")
check(C("https://www.youtube.com/@SomeChannel") == "playlist", "channel link")
check(C("https://www.youtube.com/@SomeChannel/videos") == "playlist", "channel videos tab")
check(C("https://vimeo.com/123") == "other", "not YouTube")
check(playlist.playlist_url("https://www.youtube.com/watch?v=abcdefghijk&list=PL123")
      == "https://www.youtube.com/playlist?list=PL123", "watch+list -> the playlist")
check(playlist.playlist_url("https://www.youtube.com/@SomeChannel")
      == "https://www.youtube.com/@SomeChannel/videos", "channel -> its Videos tab")

print("Reading the playlist")
info = playlist.parse(PLAYLIST_JSON)
ids = [e["id"] for e in info["entries"]]
check(ids == ["aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc", "ddddddddddd", "eeeeeeeeeee"],
      "videos in order, duplicate and nested tab dropped")
check(not info["entries"][1]["available"] and info["entries"][1]["note"] == "Private video", "private video marked")
check(not info["entries"][4]["available"] and "Not out yet" in info["entries"][4]["note"], "upcoming video marked")

URL = start_app()
r = requests.post(f"{URL}/api/playlist/expand", json={"url": "https://www.youtube.com/playlist?list=PLtest"}).json()
check(r.get("ok") and r["title"] == "Psych lectures" and len(r["entries"]) == 5, "expand endpoint lists videos")
calls = (TMP / "ytdlp_calls.txt").read_text()
check("--flat-playlist" in calls and "--playlist-end" in calls, "uses yt-dlp's fast flat listing, capped")
r = requests.post(f"{URL}/api/playlist/expand", json={"url": "https://www.youtube.com/watch?v=abcdefghijk"}).json()
check(not r.get("ok") and "playlist" in r["error"], "plain video link refused with a clear message")
r = requests.post(f"{URL}/api/playlist/expand", json={"url": "https://www.youtube.com/playlist?list=doesnotexist"}).json()
check(not r.get("ok") and "Private" in r["error"], "missing/private playlist explained")

print("Queueing the ticked videos")
# hold the worker until everything is queued
appmod._other_work_running = (lambda real: (lambda own: "test hold" if HOLD["on"] else real(own)))(appmod._other_work_running)
HOLD = {"on": True}
appmod.start_playlist_worker()
entries = {e["id"]: e for e in playlist.parse(PLAYLIST_JSON)["entries"]}
picked = [entries["aaaaaaaaaaa"], entries["ccccccccccc"], entries["ddddddddddd"], entries["eeeeeeeeeee"]]
settings = {"tts": "test", "voice": None, "whisper_engine": "local", "whisper_model": "tiny.en",
            "translate": False, "detect_mixed_languages": False, "label": "Test voice"}
r = requests.post(f"{URL}/api/playlist/add", json={
    "title": "Psych lectures", "settings": settings,
    "videos": picked + [{"id": "../../etc", "title": "evil"}, {"id": "aaaaaaaaaaa", "title": "dupe"}]}).json()
check(r.get("ok") and r["added"] == 3 and r["skipped"] == 1 and r["already_queued"] == 1,
      "3 queued, unavailable one listed as skipped, duplicate ignored, bad id rejected")
items = requests.get(f"{URL}/api/playlist").json()["items"]
check([i["state"] for i in items] == ["queued", "queued", "queued", "skipped"], "states in order")
check(items[3]["error"] == "Not out yet (upcoming premiere or stream)", "skip reason kept")
check(all(i["voice"] == "Test voice" for i in items), "voice label shown")
saved = json.loads(appmod.PLAYLIST_FILE.read_text())
check(all(q["url"].startswith("https://www.youtube.com/watch?v=") for q in saved["items"]), "links rebuilt from ids")
s = requests.get(f"{URL}/api/playlist").json()["summary"]
check(s["waiting_for"] == "test hold" and s["total"] == 3, "waits while something else is running")

r = requests.post(f"{URL}/api/playlist/add", json={"title": "x", "settings": settings, "videos": [entries["aaaaaaaaaaa"]]}).json()
check(r["added"] == 0 and r["already_queued"] == 1, "same video not queued twice")
exp = requests.post(f"{URL}/api/playlist/expand", json={"url": "https://www.youtube.com/playlist?list=PLtest"}).json()
check({e["id"]: e["queued"] for e in exp["entries"]}["aaaaaaaaaaa"] == "queued", "picker knows what's already queued")

# remove the 2nd video before it starts
cid = items[1]["id"]
check(requests.post(f"{URL}/api/playlist/{cid}/remove").json()["ok"], "remove a waiting video")
check(len(requests.get(f"{URL}/api/playlist").json()["items"]) == 3, "it's gone")

print("Dubbing")
HOLD["on"] = False
with appmod.PLAYLIST_WAKE:
    appmod.PLAYLIST_WAKE.notify_all()
seen_pct = []


def all_settled():
    d = requests.get(f"{URL}/api/playlist").json()
    for i in d["items"]:
        if i["state"] == "working" and i["pct"] is not None:
            seen_pct.append(i["pct"])
    return d if not any(i["state"] in ("queued", "working") for i in d["items"]) else None


d = wait_for(all_settled, 120, "playlist to finish")
check(d is not None, "playlist finished")
st = {i["video_id"]: i for i in d["items"]}
check(st["aaaaaaaaaaa"]["state"] == "done" and st["aaaaaaaaaaa"]["job_id"], "first video dubbed")
check(st["ddddddddddd"]["state"] == "error" and "unavailable" in st["ddddddddddd"]["error"],
      "unavailable video fails with the plain-English reason, queue carries on")
check(d["summary"]["done"] == 1 and d["summary"]["failed"] == 1 and d["summary"]["pct"] == 50.0,
      "overall progress counts done + failed")
check(bool(seen_pct), "per-video progress reported while dubbing")
job = st["aaaaaaaaaaa"]["job_id"]
res = requests.get(f"{URL}/api/jobs/{job}/result")
check(res.status_code == 200 and len(res.content) > 1000, "finished video can be watched")
dl = requests.get(f"{URL}/api/jobs/{job}/result?download=1")
cd = dl.headers.get("Content-Disposition", "")
check(dl.status_code == 200 and "attachment" in cd and "Lecture 1 - Memory (dubbed).mp4" in cd,
      "Download video saves it named after the video")
check(len(SENT) == 1 and "dubbed" in SENT[0][0] and "1 video" in SENT[0][1] and "couldn't be dubbed" in SENT[0][1],
      "one notification for the whole batch (no titles by default)")

print("Restart")
saved = json.loads(appmod.PLAYLIST_FILE.read_text())
appmod.JOBS.clear()
with appmod.PLAYLIST_LOCK:
    appmod.PLAYLIST["items"] = []
n = appmod.restore_playlist()
d = requests.get(f"{URL}/api/playlist").json()
st = {i["video_id"]: i for i in d["items"]}
check(n == 0 and st["aaaaaaaaaaa"]["state"] == "done" and st["aaaaaaaaaaa"]["job_id"],
      "finished video still listed after restart")
check(requests.get(f"{URL}/api/jobs/{job}/result").status_code == 200, "and still watchable")
check(st["ddddddddddd"]["state"] == "error", "failed one still shows why")

# a restart in the middle of dubbing: the item goes back in line, download reused
saved = json.loads(appmod.PLAYLIST_FILE.read_text())
mid = dict(saved["items"][0])
mid.update(id="midmidmid0", video_id="fffffffffff", url="https://www.youtube.com/watch?v=fffffffffff",
           title="Half-done", state="working", job_id="0123456789ab")
jd = TMP / "0123456789ab"
jd.mkdir()
subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=black:s=160x90:d=3", "-f", "lavfi",
                "-i", "sine=frequency=200:duration=3", "-shortest", "-c:v", "libx264", "-c:a", "aac",
                str(jd / "source.mp4")], capture_output=True, check=True)
(jd / "fffffffffff.en.vtt").write_text("WEBVTT\n\n00:00:00.200 --> 00:00:01.200\nresumed line\n")
saved["items"].append(mid)
appmod.PLAYLIST_FILE.write_text(json.dumps(saved))
appmod.JOBS.clear()
before = (TMP / "ytdlp_calls.txt").read_text().count("fffffffffff")
n = appmod.restore_playlist()
check(n == 1, "cut-off video is back in line after restart")
with appmod.PLAYLIST_WAKE:
    appmod.PLAYLIST_WAKE.notify_all()
d = wait_for(all_settled, 60, "resumed video")
st = {i["video_id"]: i for i in d["items"]}
check(st["fffffffffff"]["state"] == "done", "resumed video finished")
check((TMP / "ytdlp_calls.txt").read_text().count("fffffffffff") == before, "its download was reused")

print("Try again / stop / clear")
did = st["ddddddddddd"]["id"]
(TMP / "bin" / "yt-dlp").write_text(FAKE.replace('if "ddddddddddd" in url:', 'if False:'))
os.environ["FAKE_YTDLP_DELAY"] = "4"
check(requests.post(f"{URL}/api/playlist/{did}/retry").json()["ok"], "retry a failed video")


def working():
    d = requests.get(f"{URL}/api/playlist").json()
    return next((i for i in d["items"] if i["state"] == "working"), None)


w = wait_for(working, 20, "retry to start")
check(w is not None and w["video_id"] == "ddddddddddd", "retried video is being dubbed")
r = requests.post(f"{URL}/api/playlist/{did}/remove").json()
check(r.get("stopping"), "Stop on the video being dubbed")
d = wait_for(lambda: (lambda x: x if not any(i["video_id"] == "ddddddddddd" for i in x["items"]) else None)(
    requests.get(f"{URL}/api/playlist").json()), 40, "stopped video to go")
check(d is not None, "stopped video taken off the list")
check(not (TMP / (w["job_id"] or "x")).exists(), "its files were cleaned up")
os.environ["FAKE_YTDLP_DELAY"] = "0"
r = requests.post(f"{URL}/api/playlist/clear-finished").json()
check(r["ok"] and r["removed"] >= 2, "clear finished")
check(requests.get(f"{URL}/api/playlist").json()["items"] == [], "list is empty")
check(not (TMP / job).exists(), "finished dub deleted with it")

print()
print("ALL PASSED" if not FAILS else f"{len(FAILS)} FAILED: {FAILS}")
sys.exit(1 if FAILS else 0)
