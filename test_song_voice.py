#!/usr/bin/env python3
"""Tests for building the cloned voice from videos where you sing. Demucs is
faked (it needs a large model download), everything else is real: ffmpeg
extraction, silence removal, the reference stitching, and the app endpoints.
Run: python3 test_song_voice.py"""
import json, shutil, subprocess, tempfile, threading, time, urllib.request
from pathlib import Path

import voice_clone, vocal_removal, redub
import app as appmod
from audio_assembly import probe_duration

tmp = Path(tempfile.mkdtemp())
voice_clone.VOICE_DIR = tmp / "cloned_voice"
voice_clone.SAMPLES_DIR = voice_clone.VOICE_DIR / "samples"
voice_clone.SONGS_DIR = voice_clone.VOICE_DIR / "songs"
voice_clone.REFERENCE_WAV = voice_clone.VOICE_DIR / "reference_voice.wav"
voice_clone.SAVED_VOICES_DIR = tmp / "piper_voices"
appmod.JOBS_DIR = tmp / "jobs"; appmod.JOBS_DIR.mkdir()
appmod.PDF_LIBRARY = appmod.JOBS_DIR / "pdf_library.json"


def ff(*args):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True)


def make_video(path, seconds=40):
    # "singing": a tone that switches on and off (2.5s on, 1.5s off)
    ff("-f", "lavfi", "-i", f"color=c=black:s=160x120:d={seconds}",
       "-f", "lavfi", "-i", f"sine=frequency=330:duration={seconds}",
       "-af", "volume='if(lt(mod(t,4),2.5),1,0)':eval=frame",
       "-shortest", "-c:v", "libx264", "-c:a", "aac", str(path))


def fake_isolate(audio_wav, out_dir, on_progress=None):
    if on_progress:
        on_progress({"percent": 50, "remaining": 12.0, "downloading": False})
    # stand-in for Demucs: the "vocals" are just the mix itself
    out = Path(out_dir) / "htdemucs" / Path(audio_wav).stem / "vocals.wav"
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(audio_wav, out)
    return str(out)


vocal_removal.isolate_vocals = fake_isolate
vocal_removal.is_available = lambda: True

# --- long videos: only a few windows go to Demucs ---
long_vid = tmp / "concert.mp4"
make_video(long_vid, seconds=600)
got = voice_clone.extract_song_windows(str(long_vid), str(tmp / "win.wav"))
win = probe_duration(str(tmp / "win.wav"))
assert abs(win - 180) < 2 and got == 180, (win, got)
print("long video sampled OK", win)

# --- Demucs progress lines ---
assert vocal_removal.parse_progress(" 45%|####5 | 52.6/117.0 [00:30<00:37,  1.70seconds/s]") == \
    {"percent": 45, "remaining": 37.0, "downloading": False}
assert vocal_removal.parse_progress("12%|#2 | 9.4M/80.2M [00:02<00:15, 4.5MB/s]")["downloading"]
assert vocal_removal.parse_progress("Separating track x.wav") is None
print("progress parsing OK")

# --- add_song: silences removed, reference built from the song alone ---
vid = tmp / "me_singing.mp4"
make_video(vid)
info = voice_clone.add_song(str(vid), "me singing", "abc123", str(tmp / "work1"), log=lambda m: None)
assert 20 < info["seconds"] < 32, info  # ~25s of tone out of 40s, gaps cut
assert voice_clone.has_reference_voice()
ref = probe_duration(str(voice_clone.REFERENCE_WAV))
assert 20 < ref <= 31, ref
assert voice_clone.reference_parts() == {"spoken": 0, "songs": 1}
print("add_song OK", info["seconds"], ref)

# --- too little singing is rejected ---
quiet = tmp / "quiet.mp4"
ff("-f", "lavfi", "-i", "color=c=black:s=160x120:d=6", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
   "-t", "6", "-c:v", "libx264", "-c:a", "aac", str(quiet))
try:
    voice_clone.add_song(str(quiet), "quiet", "q1", str(tmp / "work2"), log=lambda m: None)
    raise SystemExit("expected rejection")
except RuntimeError as e:
    assert "singing" in str(e)
assert len(voice_clone.list_songs()) == 1
print("silent video rejected OK")

# --- mixed with spoken samples: speech first, songs share the rest ---
voice_clone.SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
for i in range(1, 6):
    ff("-f", "lavfi", "-i", "sine=frequency=200:duration=5", "-ac", "1", "-ar", "24000",
       str(voice_clone.SAMPLES_DIR / f"sample_{i:02d}.wav"))
voice_clone.stitch_reference()
ref = probe_duration(str(voice_clone.REFERENCE_WAV))
assert 26 < ref <= 31, ref
assert voice_clone.reference_parts() == {"spoken": 5, "songs": 1}
print("mixed reference OK", ref)

# --- saving named voices ---
info = voice_clone.save_voice("  José   Lopez ")
assert info["id"] == "alex-rivera" and info["name"] == "Álex Rivera" and info["spoken"] == 5 and info["songs"] == 1
assert (voice_clone.SAVED_VOICES_DIR / "alex-rivera_cloned.wav").exists()
voice_clone.save_voice("Friend")
assert [v["name"] for v in voice_clone.list_saved_voices()] == ["Friend", "Álex Rivera"]
assert not voice_clone.list_saved_voices()[0]["prepared"]
voice_clone.save_voice("friend")  # same name -> replaces, no duplicate
assert len(voice_clone.list_saved_voices()) == 2
print("save voices OK")

# --- dubbing with a saved voice uses its stored embedding ---
calls = []
class FakeXtts:
    class config:
        gpt_cond_len = 30; gpt_cond_chunk_len = 4; max_ref_len = 30; sound_norm_refs = False
    def clone_voice(self, speaker_wav, speaker_id, voice_dir, **kw):
        calls.append(("clone", speaker_id, kw["max_ref_length"]))
        (Path(voice_dir) / f"{speaker_id}.pth").write_bytes(b"x")
class FakeModel:
    class synthesizer:
        tts_model = FakeXtts()
    def tts_to_file(self, text, file_path, language, speaker=None, speaker_wav=None, voice_dir=None):
        calls.append(("tts", speaker, speaker_wav))
        ff("-f", "lavfi", "-i", "sine=duration=0.5", file_path)
voice_clone._load_model = lambda device=None: FakeModel()
out = str(tmp / "x.wav")
voice_clone.tts_clone("hello", out, "alex-rivera")
voice_clone.tts_clone("again", out, "alex-rivera")
assert calls == [("clone", "alex-rivera_cloned", 30), ("tts", "alex-rivera_cloned", None),
                 ("tts", "alex-rivera_cloned", None)], calls
assert [v["prepared"] for v in voice_clone.list_saved_voices()] == [False, True]
calls.clear()
voice_clone.tts_clone("builder", out, None)
assert calls == [("tts", None, str(voice_clone.REFERENCE_WAV))], calls
calls.clear()
voice_clone.tts_clone("gone", out, "deleted-voice")  # unknown -> current voice
assert calls[0][2] == str(voice_clone.REFERENCE_WAV)
voice_clone.warm_up()  # prepares "friend" too
assert all(v["prepared"] for v in voice_clone.list_saved_voices())
print("stored voice embedding OK")

# --- start a new voice: builder cleared, saved voices kept ---
voice_clone.start_new_voice()
assert not voice_clone.has_reference_voice() and not voice_clone.list_songs() and not voice_clone.list_samples()
assert len(voice_clone.list_saved_voices()) == 2
voice_clone.delete_saved_voice("friend")
assert [v["id"] for v in voice_clone.list_saved_voices()] == ["alex-rivera"]
assert not list(voice_clone.SAVED_VOICES_DIR.glob("friend_cloned*"))
print("new voice / delete saved OK")

# rebuild a builder state for the following checks
voice_clone.SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
for i in range(1, 6):
    ff("-f", "lavfi", "-i", "sine=frequency=200:duration=5", "-ac", "1", "-ar", "24000",
       str(voice_clone.SAMPLES_DIR / f"sample_{i:02d}.wav"))
voice_clone.add_song(str(vid), "me singing", "abc123", str(tmp / "work3"), log=lambda m: None)

# --- re-record keeps songs; removing the last song with no samples clears it ---
voice_clone.clear_reference()
assert voice_clone.has_reference_voice() and voice_clone.reference_parts()["spoken"] == 0
voice_clone.delete_song("abc123")
assert not voice_clone.has_reference_voice()
print("reset/delete OK")

# --- app: songs interrupted by closing the app resume at startup ---
d = appmod.JOBS_DIR / "song_resume1"; d.mkdir()
shutil.copy(vid, d / "upload.mp4")
(d / "song_mix.wav").write_bytes(b"partial")
d2 = appmod.JOBS_DIR / "song_empty"; d2.mkdir()   # nothing usable -> cleaned
assert appmod.restore_song_jobs() == 1
for _ in range(120):
    if appmod.SONG_JOBS["resume1"]["state"] in ("done", "error"):
        break
    time.sleep(0.25)
assert appmod.SONG_JOBS["resume1"]["state"] == "done", appmod.SONG_JOBS["resume1"]
assert voice_clone.song_wav("resume1") and not d.exists() and not d2.exists()
voice_clone.delete_song("resume1")
appmod.SONG_JOBS.clear()
print("resume after restart OK")

assert appmod._sanitize_voice("clone", "alex-rivera") == "alex-rivera"
assert appmod._sanitize_voice("clone", "../etc") is None

# --- app endpoints ---
srv = appmod.find_server(8431)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_address[1]}"


def get(path):
    return json.loads(urllib.request.urlopen(base + path).read())


def post(path, body=None):
    req = urllib.request.Request(base + path, data=json.dumps(body or {}).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        return json.loads(urllib.request.urlopen(req).read())
    except urllib.error.HTTPError as e:
        return json.loads(e.read())


req = urllib.request.Request(base + "/api/voice-clone/songs", data=vid.read_bytes(), method="PUT",
                             headers={"X-Filename": "My%20Song%20%C3%A9.mp4"})
r = json.loads(urllib.request.urlopen(req).read())
assert r["ok"], r
for _ in range(120):
    st = get("/api/voice-clone/status")
    if not st["song_jobs"]:
        break
    time.sleep(0.25)
assert st["has_reference"] and len(st["songs"]) == 1 and st["songs"][0]["name"] == "My Song é", st
assert st["parts"]["songs"] == 1 and st["vocal_isolation_available"]
audio = urllib.request.urlopen(base + f"/api/voice-clone/songs/{st['songs'][0]['id']}/audio").read()
assert audio[:4] == b"RIFF"
assert urllib.request.urlopen(base + "/api/voice-clone/reference").read()[:4] == b"RIFF"
assert not any(p.name.startswith("song_") for p in appmod.JOBS_DIR.iterdir()), "work dir left behind"
print("upload endpoint OK")

# link: fake yt-dlp download
def fake_fetch(url, workdir):
    out = Path(workdir) / "source.mp4"; shutil.copy(vid, out); return out
redub.fetch_video = fake_fetch
appmod._yt_title = lambda url: "Me live at the open mic"
assert not post("/api/voice-clone/songs-link", {"url": "not a link"})["ok"]
r = post("/api/voice-clone/songs-link", {"url": "https://youtu.be/xyz"})
assert r["ok"], r
for _ in range(120):
    st = get("/api/voice-clone/status")
    if not st["song_jobs"]:
        break
    time.sleep(0.25)
assert [s["name"] for s in st["songs"]] == ["My Song é", "Me live at the open mic"], st["songs"]
print("link endpoint OK")

# failure shows as an error row, dismissable
appmod.redub.fetch_video = lambda url, wd: (_ for _ in ()).throw(RuntimeError("video unavailable"))
r = post("/api/voice-clone/songs-link", {"url": "https://youtu.be/bad"})
for _ in range(40):
    st = get("/api/voice-clone/status")
    if st["song_jobs"] and st["song_jobs"][0]["state"] == "error":
        break
    time.sleep(0.25)
assert st["song_jobs"][0]["error"] == "video unavailable", st
assert post(f"/api/voice-clone/songs/{r['id']}/delete")["ok"]
for s in st["songs"]:
    assert post(f"/api/voice-clone/songs/{s['id']}/delete")["ok"]
st = get("/api/voice-clone/status")
assert not st["songs"] and not st["song_jobs"] and not st["has_reference"]
print("errors + remove OK")

# saved voices over HTTP
voice_clone.SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
ff("-f", "lavfi", "-i", "sine=duration=6", "-ac", "1", "-ar", "24000", str(voice_clone.SAMPLES_DIR / "sample_01.wav"))
assert post("/api/voice-clone/finish")["ok"]
assert post("/api/voice-clone/save", {"name": "Temp"})["ok"]
st = get("/api/voice-clone/status")
assert any(v["id"] == "alex-rivera" for v in st["saved_voices"]) and "engine" in st
assert urllib.request.urlopen(base + "/api/voice-clone/saved/alex-rivera/audio").read()[:4] == b"RIFF"
assert not post("/api/voice-clone/save", {"name": "  "})["ok"]
assert post("/api/voice-clone/saved/temp/delete")["ok"]
assert post("/api/voice-clone/new")["ok"]
st = get("/api/voice-clone/status")
assert not st["has_reference"] and not post("/api/voice-clone/save", {"name": "X"})["ok"]
assert [v["id"] for v in st["saved_voices"]] == ["alex-rivera"]
print("saved voice endpoints OK")

# without demucs the upload is refused with a clear message
vocal_removal.is_available = lambda: False
r = post("/api/voice-clone/songs-link", {"url": "https://youtu.be/xyz"})
assert not r["ok"] and "demucs" in r["error"]
srv.shutdown()
shutil.rmtree(tmp, ignore_errors=True)
print("\nALL SONG VOICE TESTS PASSED")
