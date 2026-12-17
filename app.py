#!/usr/bin/env python3
"""
app.py -- Dubstitute's local web app: drop a video (and optionally its
captions) in the browser, and it runs the same transcribe -> review -> dub
pipeline as the CLI scripts, in one page.

Run:
    python3 app.py
Then open the URL it prints (it also tries to open your browser
automatically).

The server itself uses only the Python standard library, so it adds no
extra installs beyond what the CLI tools already need:
    pip3 install yt-dlp piper-tts faster-whisper
    brew install ffmpeg   (or your OS's package manager)

This is a single-user tool. It binds to 127.0.0.1 only (not your
network), and processes exactly one job at a time. To use it from your
iPhone or another computer, turn on "Use on iPhone & other devices" in the
app: that adds a second, password-protected door (also 127.0.0.1 only) that
Tailscale forwards your own devices to over HTTPS -- see remote_access.py.
"""

from __future__ import annotations

import json
import mimetypes
import os
import re
import shutil
import subprocess
import threading
import time
import traceback
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote, quote

from captions import parse_caption_file
import config_store
import transcribe
import redub
import voice_clone
import vocal_removal
import lyrics_resplit
import pdf_reader
import remote_access
import notify
import playlist
from redub import TTS_BACKENDS, run as redub_run

BASE_DIR = Path(__file__).resolve().parent
JOBS_DIR = BASE_DIR / "web_jobs"
JOBS_DIR.mkdir(exist_ok=True)
INDEX_HTML = BASE_DIR / "web" / "index.html"
VERSION_FILE = BASE_DIR / "VERSION"
APP_VERSION = VERSION_FILE.read_text().strip() if VERSION_FILE.exists() else "0.0.0"

HOST = "127.0.0.1"
DEFAULT_PORT = 8420
REMOTE_PORT = 8421          # password-protected door that Tailscale forwards to
REMOTE = {"server": None, "port": None}
REMOTE_LOCK = threading.Lock()

JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()


# Songs being turned into voice material (see voice_clone.add_song). Kept
# apart from JOBS: they aren't dub jobs, and they run one at a time since
# Demucs is heavy.
SONG_JOBS: dict[str, dict] = {}
SONG_RUN_LOCK = threading.Lock()


def run_song_job(song_id: str) -> None:
    job = SONG_JOBS.get(song_id)
    if job is None:
        return

    def log(msg):
        job["message"] = msg
        job["remaining"] = None

    def progress(info):
        # Demucs' own progress bar -> "45% -- about 40s left"
        job["percent"] = info["percent"]
        job["remaining"] = info["remaining"]
        job["message"] = ("Downloading the Demucs model (first time only)" if info["downloading"]
                          else "Removing the instruments")

    with SONG_RUN_LOCK:
        job["state"] = "working"
        try:
            src = job.get("source_path")
            if job.get("url"):
                log("Downloading the video...")
                try:
                    src = str(redub.fetch_video(job["url"], job["dir"]))
                except redub.YouTubeDownloadError as e:
                    raise RuntimeError(str(e)) from e
                if job["name"] == job["url"]:
                    job["name"] = _yt_title(job["url"]) or job["name"]
            if song_id not in SONG_JOBS:
                return  # removed while it was waiting
            voice_clone.add_song(src, job["name"], song_id, job["dir"], log=log, on_progress=progress)
            if song_id not in SONG_JOBS:  # removed while it was being processed
                voice_clone.delete_song(song_id)
                return
            job["state"] = "done"
            job["message"] = "Added to your voice"
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            job["state"] = "error"
            job["error"] = str(e) or e.__class__.__name__
        finally:
            shutil.rmtree(job["dir"], ignore_errors=True)


def _yt_title(url: str) -> str | None:
    try:
        r = subprocess.run(["yt-dlp", "--get-title", "--no-warnings", url],
                           capture_output=True, text=True, timeout=60)
        t = r.stdout.strip().splitlines()
        return t[0] if t else None
    except Exception:  # noqa: BLE001
        return None


def start_song_job(name: str, source_path: str | None = None, url: str | None = None,
                   song_id: str | None = None, work_dir: Path | None = None) -> str:
    song_id = song_id or uuid.uuid4().hex[:12]
    work_dir = work_dir or (JOBS_DIR / f"song_{song_id}")
    work_dir.mkdir(parents=True, exist_ok=True)
    # remembered on disk so a song still being processed when the app is
    # closed picks up again next time instead of vanishing
    (work_dir / "job.json").write_text(json.dumps(
        {"name": name, "source_path": source_path, "url": url}), encoding="utf-8")
    SONG_JOBS[song_id] = {"state": "queued", "name": name, "message": "Waiting its turn...",
                          "error": None, "dir": str(work_dir), "source_path": source_path, "url": url}
    threading.Thread(target=run_song_job, args=(song_id,), daemon=True).start()
    return song_id


def restore_song_jobs() -> int:
    """At startup: restart songs that were still being processed when the
    app was last closed. Returns how many were picked up again."""
    count = 0
    for d in sorted(JOBS_DIR.glob("song_*")):
        if not d.is_dir():
            continue
        song_id = d.name[len("song_"):]
        if voice_clone.song_wav(song_id) is not None:  # finished, just not cleaned up
            shutil.rmtree(d, ignore_errors=True)
            continue
        meta = {}
        try:
            meta = json.loads((d / "job.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        uploads = sorted(d.glob("upload.*"))
        source = meta.get("source_path") or (str(uploads[0]) if uploads else None)
        url = meta.get("url")
        if not url and not (source and Path(source).exists()):
            shutil.rmtree(d, ignore_errors=True)
            continue
        for leftover in ("song_mix.wav", "separated"):
            p = d / leftover
            shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink(missing_ok=True)
        start_song_job(meta.get("name") or "Song added earlier", source_path=None if url else source,
                       url=url, song_id=song_id, work_dir=d)
        count += 1
    return count


# Loading the cloned-voice model takes a while, so it's started in the
# background as soon as the cloned voice is picked (and after saving a voice),
# instead of at the start of the first dub.
ENGINE = {"state": "idle", "error": None}
ENGINE_LOCK = threading.Lock()


def warm_up_clone_engine() -> None:
    with ENGINE_LOCK:
        if ENGINE["state"] == "loading":
            return
        if not voice_clone.is_engine_installed():
            ENGINE.update(state="unavailable", error=None)
            return
        ENGINE.update(state="loading", error=None)

    def work():
        try:
            def log(msg):
                print(msg)
                if "Measuring" in msg:
                    ENGINE["message"] = "One-time speed check: trying the Apple GPU and the CPU to see which is faster"
            ENGINE["message"] = None
            voice_clone.warm_up(log)
            pref = voice_clone._saved_device_pref()
            ENGINE.update(state="ready", error=None, message=None,
                          device={"mps": "Apple GPU", "cpu": "CPU", "cuda": "GPU"}.get(pref or "", None))
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            ENGINE.update(state="error", error=str(e))

    threading.Thread(target=work, daemon=True).start()


# --------------------------------------------------------------------------
# Job bookkeeping
# --------------------------------------------------------------------------

def _blank_job(job_dir: Path) -> dict:
    return {
        "state": "created",
        "log": [],
        "error": None,
        "segments": None,
        "dir": str(job_dir),
        "video_path": None,
        "captions_path": None,
        "youtube_url": None,
        "output_path": None,
        "progress": None,  # {"step": int, "total": int, "label": str}
        # Pipeline-shape options, fixed once at /start time and reused
        # for the lifetime of the job (retry/continue/redub-voice all
        # read these back rather than needing them re-sent) -- unlike
        # tts backend/voice, which the UI lets you change per-attempt.
        "translate": False,
        "skip_review": False,
        "detect_mixed_languages": False,
        # "Read a PDF" jobs (see run_pdf_read) reuse the same job/status
        # machinery but produce an audio file instead of a video.
        "pdf_path": None,
        "pdf_name": None,
        "audio_path": None,
        "pdf_timeline": None,  # [{"start", "end", "text"}] in the output audio
        # Live preview while dubbing: lines become playable one by one
        # as they're synthesized, so the video can be watched before
        # the whole dub is finished. See _preview_hooks().
        "preview": None,  # {"plan": [[start, end]...], "ready": int, "background": bool}
    # video title (playlist videos, uploaded file name): names the download
    "title": None,
    }


def new_job() -> str:
    job_id = uuid.uuid4().hex[:12]
    job_dir = JOBS_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    with JOBS_LOCK:
        JOBS[job_id] = _blank_job(job_dir)
    return job_id


# Jobs a playlist video was removed from while it was being dubbed: the
# pipeline checks this between steps and stops early.
CANCELLED_JOBS: set[str] = set()


class JobCancelled(RuntimeError):
    pass


def _download_name(job: dict) -> str:
    """'Lecture 1 - Memory (dubbed).mp4' -- or 'redubbed.mp4' with no title."""
    title = (job.get("title") or "").replace(": ", " - ")
    title = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", title)
    title = re.sub(r"\s+", " ", title).strip(" .")[:120]
    return f"{title} (dubbed).mp4" if title else "redubbed.mp4"


def _check_cancel(job_id: str) -> None:
    if job_id in CANCELLED_JOBS:
        raise JobCancelled("Removed from the playlist.")


def log(job_id: str, msg: str) -> None:
    with JOBS_LOCK:
        if job_id in JOBS:
            JOBS[job_id]["log"].append(msg)
    print(f"[{job_id}] {msg}")


def set_state(job_id: str, state: str) -> None:
    with JOBS_LOCK:
        if job_id in JOBS:
            JOBS[job_id]["state"] = state


def set_error(job_id: str, err: str) -> None:
    with JOBS_LOCK:
        if job_id in JOBS:
            JOBS[job_id]["error"] = err
    set_state(job_id, "error")


def set_progress(job_id: str, step: int, total: int, label: str) -> None:
    with JOBS_LOCK:
        if job_id in JOBS:
            JOBS[job_id]["progress"] = {
                "step": step, "total": total, "label": label,
                # filled in by set_subprogress() as segment-level updates
                # arrive during step 3 (TTS synthesis) -- None elsewhere.
                "sub_step": None, "sub_total": None, "eta": None,
            }


def set_subprogress(job_id: str, sub_step: int, sub_total: int, eta: str | None) -> None:
    with JOBS_LOCK:
        if job_id in JOBS and JOBS[job_id]["progress"] is not None:
            JOBS[job_id]["progress"]["sub_step"] = sub_step
            JOBS[job_id]["progress"]["sub_total"] = sub_total
            JOBS[job_id]["progress"]["eta"] = eta


# redub.py's on_progress hook emits plain strings like
# "Step 3/5: synthesizing speech for 4 segments with 'piper'..." and, during
# that step, "  40/144 segments done (~1m 45s remaining)" -- parse both back
# into structured progress for the web UI instead of duplicating the step
# list / ETA math here.
_STEP_RE = re.compile(r"^Step (\d+)/(\d+):\s*(.+?)\.*$")
_SEG_RE = re.compile(r"^\s*(\d+)/(\d+) segments done(?: \(~(.+?) remaining\))?\s*$")


def _maybe_parse_step(job_id: str, msg: str) -> None:
    m = _STEP_RE.match(msg)
    if m:
        step, total, label = int(m.group(1)), int(m.group(2)), m.group(3)
        set_progress(job_id, step, total, label)
        return
    m = _SEG_RE.match(msg)
    if m:
        sub_step, sub_total = int(m.group(1)), int(m.group(2))
        set_subprogress(job_id, sub_step, sub_total, m.group(3))


# --------------------------------------------------------------------------
# Pipeline phases (run in background threads)
# --------------------------------------------------------------------------

def run_phase_a(job_id: str, tts_backend: str, voice: str | None,
                 whisper_engine: str, whisper_model: str) -> None:
    """Get usable caption segments: from the uploaded file, from YouTube (if
    a link was pasted instead of dropping a file), or by transcribing. If
    transcribing, stop and wait for review; otherwise go straight on to
    dubbing."""
    job = JOBS[job_id]
    try:
        set_state(job_id, "processing_captions")

        if job["youtube_url"] and not job["video_path"]:
            log(job_id, f"Fetching video from YouTube: {job['youtube_url']}")
            try:
                video_path = redub.fetch_video(job["youtube_url"], job["dir"])
            except redub.YouTubeDownloadError as e:
                if e.detail:
                    log(job_id, f"yt-dlp said: {e.detail}")
                raise RuntimeError(str(e)) from e
            except Exception as e:
                raise RuntimeError(
                    f"Couldn't download that YouTube video -- double check "
                    f"the link, and that yt-dlp installed correctly. ({e})"
                ) from e
            with JOBS_LOCK:
                JOBS[job_id]["video_path"] = str(video_path)
            job = JOBS[job_id]
            log(job_id, f"Video downloaded ({video_path.name}).")
            _check_cancel(job_id)

            if not job["captions_path"]:
                log(job_id, "Checking whether that video already has captions on YouTube...")
                try:
                    caption_path = redub.fetch_captions(job["youtube_url"], job["dir"])
                    with JOBS_LOCK:
                        JOBS[job_id]["captions_path"] = str(caption_path)
                    job = JOBS[job_id]
                    log(job_id, f"Found captions ({caption_path.name}) -- "
                                f"using those, no transcription needed.")
                except Exception:
                    log(job_id, "No usable captions found on YouTube for this "
                                "video -- transcribing the audio instead.")

        translate = job.get("translate", False)
        skip_review = job.get("skip_review", False)
        detect_mixed_languages = job.get("detect_mixed_languages", False)

        if job["captions_path"] and not translate:
            # Translation needs to run Whisper over the audio regardless of
            # whether captions were provided -- an existing .vtt/.srt is in
            # whatever language it's already in, there's nothing to
            # translate it from. So this shortcut only applies when
            # translation wasn't requested.
            log(job_id, "Using your uploaded captions file...")
            segs = parse_caption_file(job["captions_path"])
            if not segs:
                raise RuntimeError(
                    "Couldn't find any usable captions in that file -- "
                    "check it's a valid .vtt or .srt."
                )
            log(job_id, f"{len(segs)} caption segments loaded.")
            with JOBS_LOCK:
                JOBS[job_id]["segments"] = [
                    {"start": s.start, "end": s.end, "text": s.text} for s in segs
                ]
            run_phase_b(job_id, tts_backend, voice)
        else:
            verb_past = "translated" if translate else "transcribed"
            if translate and job["captions_path"]:
                intro = "Ignoring the provided captions file and translating the video's audio to English directly"
            elif translate:
                intro = "Translating the video's audio to English"
            else:
                intro = "No captions provided -- transcribing the video's audio"
            _check_cancel(job_id)
            log(job_id, f"{intro} (this can take a while for longer videos)...")
            set_progress(job_id, 1, 2, "Extracting audio")
            wav_path = str(Path(job["dir"]) / "audio.wav")
            transcribe.extract_audio(job["video_path"], wav_path)
            log(job_id, f"Running speech-to-text ('{whisper_engine}')...")
            set_progress(job_id, 2, 2, "Translating audio" if translate else "Transcribing audio")
            if whisper_engine == "local":
                segs = transcribe.transcribe_local(wav_path, whisper_model, translate=translate,
                                                    detect_mixed_languages=detect_mixed_languages)
            else:
                segs = transcribe.transcribe_openai(wav_path, translate=translate,
                                                     detect_mixed_languages=detect_mixed_languages)
            Path(wav_path).unlink(missing_ok=True)
            _check_cancel(job_id)
            if not segs:
                raise RuntimeError("No speech was detected in this video.")
            # "Flagged" now covers two independent reasons a segment needs a
            # look: low ASR confidence, or (when detect_mixed_languages is
            # on) a different detected language than the rest of the video
            # -- either one routes to the same review screen.
            low_conf = sum(1 for s in segs if s.get("confidence", 100) < 55)
            lang_mismatches = sum(1 for s in segs if s.get("language_mismatch"))
            flagged = sum(1 for s in segs
                          if s.get("confidence", 100) < 55 or s.get("language_mismatch"))
            with JOBS_LOCK:
                JOBS[job_id]["segments"] = segs
            if flagged and not skip_review:
                flag_bits = []
                if low_conf:
                    flag_bits.append(f"{low_conf} low-confidence")
                if lang_mismatches:
                    flag_bits.append(f"{lang_mismatches} different-language")
                log(job_id, f"{len(segs)} segments {verb_past}, "
                            f"{' and '.join(flag_bits)} flagged -- review below.")
                set_state(job_id, "awaiting_review")
            else:
                # Nothing came back flagged, or review was explicitly
                # skipped -- go straight to dubbing (skip_review means
                # exactly "don't make me look at a review screen").
                reason = "review is turned off" if (flagged and skip_review) else "nothing flagged"
                log(job_id, f"{len(segs)} segments {verb_past}, {reason} -- "
                            f"continuing straight to dubbing.")
                run_phase_b(job_id, tts_backend, voice)
    except Exception as e:  # noqa: BLE001 -- surface any failure to the UI
        traceback.print_exc()
        log(job_id, f"Error: {e}")
        set_error(job_id, str(e))


def _sanitize_voice(tts_backend: str, voice: str | None) -> str | None:
    """Defense in depth: the UI's dropdown already only offers voices that
    are actually compatible with the chosen backend, but clamp to the
    backend's own default here too rather than letting a stray/invalid
    voice id reach the TTS call and fail the job over it. ElevenLabs has no
    fixed catalog to check against, so anything typed there passes through."""
    if tts_backend == "piper":
        allowed = {v["id"] for v in redub.PIPER_VOICES}
        if voice and voice not in allowed:
            return None
    elif tts_backend == "openai":
        allowed = {v["id"] for v in redub.OPENAI_VOICES}
        if voice and voice not in allowed:
            return None
    elif tts_backend == "clone":
        # a saved voice's id, or None for the voice currently being built
        if voice and voice_clone.saved_voice_wav(voice) is None:
            return None
    return voice


def _preview_dir(job_id: str) -> Path:
    return Path(JOBS[job_id]["dir"]) / "preview"


def _preview_hooks(job_id: str):
    """Callbacks for redub.run() that copy each finished line (and the
    isolated background, if any) somewhere the browser can fetch it while
    the rest of the dub is still being synthesized."""
    pdir = _preview_dir(job_id)
    shutil.rmtree(pdir, ignore_errors=True)
    pdir.mkdir(parents=True, exist_ok=True)
    with JOBS_LOCK:
        JOBS[job_id]["preview"] = None

    def on_plan(plan):
        with JOBS_LOCK:
            JOBS[job_id]["preview"] = {
                "plan": [[round(a, 3), round(b, 3)] for a, b in plan],
                "ready": 0, "background": False,
            }

    def on_clip(index, start, wav_path):
        shutil.copyfile(wav_path, pdir / f"{index:05d}.wav")
        with JOBS_LOCK:
            pv = JOBS[job_id]["preview"]
            if pv is not None:
                # lines finish strictly in order, so "ready" = how many
                # from the start are playable
                pv["ready"] = max(pv["ready"], index + 1)

    def on_background(instrumental_wav):
        # Same loudness treatment the final mix gives the background
        # (audio_assembly.assemble_track_over_background), compressed to
        # .m4a so it's quick to stream. Done in its own thread so it never
        # delays synthesis of the first lines.
        src = pdir / "background_src.wav"
        shutil.copyfile(instrumental_wav, src)

        def convert():
            out = pdir / "background.m4a"
            r = subprocess.run(
                ["ffmpeg", "-y", "-i", str(src), "-af", "loudnorm=I=-18:TP=-2:LRA=11,volume=-4dB",
                 "-c:a", "aac", "-b:a", "128k", str(out)],
                capture_output=True,
            )
            src.unlink(missing_ok=True)
            if r.returncode == 0:
                with JOBS_LOCK:
                    if JOBS[job_id]["preview"] is not None:
                        JOBS[job_id]["preview"]["background"] = True
        threading.Thread(target=convert, daemon=True).start()

    return {"on_plan": on_plan, "on_clip": on_clip, "on_background": on_background}


def _pdf_preview_hooks(job_id: str, speed: float):
    """Like _preview_hooks, for "Read a PDF aloud": each passage becomes
    playable (already at the chosen reading speed) as soon as it's read,
    so you can start listening before the whole document is done."""
    pdir = _preview_dir(job_id)
    shutil.rmtree(pdir, ignore_errors=True)
    pdir.mkdir(parents=True, exist_ok=True)
    with JOBS_LOCK:
        JOBS[job_id]["preview"] = None
        JOBS[job_id]["pdf_timeline"] = None
    factor = min(2.0, max(0.5, speed))

    def on_chunks(texts):
        with JOBS_LOCK:
            JOBS[job_id]["preview"] = {
                "kind": "pdf", "plan": [], "ready": 0, "background": False,
                "total": len(texts), "texts": texts, "durations": [],
                "gap": round(pdf_reader.GAP_SECONDS / factor, 3),
            }

    def on_chunk(index, wav_path, duration):
        dest = pdir / f"{index:05d}.wav"
        if abs(factor - 1.0) > 1e-3:
            r = subprocess.run(["ffmpeg", "-y", "-i", wav_path, "-af", f"atempo={factor}", str(dest)],
                               capture_output=True)
            if r.returncode != 0:
                return
            duration = duration / factor
        else:
            shutil.copyfile(wav_path, dest)
        with JOBS_LOCK:
            pv = JOBS[job_id]["preview"]
            if pv is not None:
                pv["durations"].append(round(duration, 3))
                pv["ready"] = index + 1

    return {"on_chunks": on_chunks, "on_chunk": on_chunk}


def run_phase_b(job_id: str, tts_backend: str, voice: str | None) -> None:
    """Write the (possibly user-edited) segments to a captions file and
    run the dub."""
    voice = _sanitize_voice(tts_backend, voice)
    job = JOBS[job_id]
    try:
        set_state(job_id, "dubbing")
        # cleared once redub.py's own Step 1/N progress line arrives --
        # background preservation is attempted automatically whenever the
        # optional demucs package is available (see redub.py's run()), so
        # the initial step count guess mirrors that same check.
        set_progress(job_id, 0, 6 if vocal_removal.is_available() else 5, "Starting")
        segs = job["segments"]
        vtt_path = str(Path(job["dir"]) / "final_captions.vtt")
        transcribe.write_vtt(segs, vtt_path)

        output_path = str(Path(job["dir"]) / "output.mp4")

        def on_progress(msg: str) -> None:
            _check_cancel(job_id)
            log(job_id, msg)
            _maybe_parse_step(job_id, msg)

        _check_cancel(job_id)
        redub_run(
            url=None,
            output=output_path,
            tts_backend=tts_backend,
            voice=voice,
            keep_workdir=False,
            local_video=job["video_path"],
            local_captions=vtt_path,
            on_progress=on_progress,
            **_preview_hooks(job_id),
        )
        with JOBS_LOCK:
            JOBS[job_id]["output_path"] = output_path
        set_state(job_id, "done")
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        log(job_id, f"Error: {e}")
        set_error(job_id, str(e))


# --------------------------------------------------------------------------
# PDF library: finished readings survive restarts (saved in
# web_jobs/pdf_library.json next to each job's folder), so you can close
# the app and pick a reading back up later. Listening position is kept by
# the browser (localStorage), per reading.
# --------------------------------------------------------------------------
PDF_LIBRARY = JOBS_DIR / "pdf_library.json"
PDF_LIBRARY_LOCK = threading.Lock()


def _load_pdf_library() -> list[dict]:
    try:
        return json.loads(PDF_LIBRARY.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def _save_pdf_library(entries: list[dict]) -> None:
    tmp = PDF_LIBRARY.with_suffix(".tmp")
    tmp.write_text(json.dumps(entries), encoding="utf-8")
    tmp.replace(PDF_LIBRARY)


def _library_add(job_id: str, label: str | None, text: str) -> None:
    job = JOBS[job_id]
    entry = {
        "job_id": job_id, "name": job.get("pdf_name") or "reading.pdf",
        "read_with": label or "", "text": text, "timeline": job["pdf_timeline"],
        "created": time.time(), "speed": job.get("baked_speed", 1.0),
    }
    with PDF_LIBRARY_LOCK:
        entries = [e for e in _load_pdf_library() if e.get("job_id") != job_id]
        entries.append(entry)
        _save_pdf_library(entries)


def _library_remove(job_id: str) -> None:
    with PDF_LIBRARY_LOCK:
        entries = _load_pdf_library()
        _save_pdf_library([e for e in entries if e.get("job_id") != job_id])
    with JOBS_LOCK:
        job = JOBS.pop(job_id, None)
    if job and Path(job["dir"]).resolve().parent == JOBS_DIR.resolve():
        shutil.rmtree(job["dir"], ignore_errors=True)


def _baked_speed(entry: dict) -> float:
    """Speed the audio file itself was made at. Since v2.5 always 1.0; older
    readings had the speed saved into the file ("... at 1.25x")."""
    try:
        if entry.get("speed"):
            return float(entry["speed"])
        m = re.search(r" at ([0-9.]+)x$", entry.get("read_with") or "")
        return float(m.group(1)) if m else 1.0
    except (TypeError, ValueError):
        return 1.0


def restore_pdf_library() -> None:
    """Re-register saved readings as jobs, so their audio, chapters and
    "Edit text / pages" (re-extracting from the saved PDF) work again."""
    kept = []
    for e in _load_pdf_library():
        job_dir = JOBS_DIR / str(e.get("job_id", ""))
        audio = job_dir / "reading.m4a"
        if not re.fullmatch(r"[0-9a-f]{12}", str(e.get("job_id", ""))) or not audio.exists():
            continue
        pdfs = sorted(job_dir.glob("pdf.*"))
        with JOBS_LOCK:
            JOBS[e["job_id"]] = {
                "state": "done", "log": [], "error": None, "segments": None, "dir": str(job_dir),
                "video_path": None, "captions_path": None, "youtube_url": None, "output_path": None,
                "progress": None, "translate": False, "skip_review": False,
                "detect_mixed_languages": False,
                "pdf_path": str(pdfs[0]) if pdfs else None, "pdf_name": e.get("name"),
                "audio_path": str(audio), "pdf_timeline": e.get("timeline") or [], "preview": None,
                "baked_speed": _baked_speed(e),
            }
        kept.append(e)
    if kept or PDF_LIBRARY.exists():
        with PDF_LIBRARY_LOCK:
            _save_pdf_library(kept)


def run_pdf_read(job_id: str, text: str, tts_backend: str, voice: str | None,
                 speed: float = 1.0, label: str | None = None) -> None:
    """Narrate (already extracted, possibly user-edited) PDF text into one
    audio file with the chosen voice -- same TTS backends as dubbing."""
    voice = _sanitize_voice(tts_backend, voice)
    job = JOBS[job_id]
    try:
        set_state(job_id, "reading_pdf")
        set_progress(job_id, 0, 3, "Starting")
        output_path = str(Path(job["dir"]) / "reading.m4a")

        def on_progress(msg: str) -> None:
            log(job_id, msg)
            _maybe_parse_step(job_id, msg)

        # Always made at normal speed: the listening speed is applied when
        # playing (and to downloaded copies), so it can be changed any time
        # and a too-fast choice never ruins the reading.
        passages = Path(job["dir"]) / "passages"
        timeline = pdf_reader.narrate_text(text, output_path, tts_backend, voice,
                                           on_progress=on_progress, speed=1.0,
                                           cache_dir=str(passages),
                                           **_pdf_preview_hooks(job_id, 1.0))
        shutil.rmtree(passages, ignore_errors=True)
        for old_copy in Path(job["dir"]).glob("reading_*x.m4a"):
            old_copy.unlink(missing_ok=True)   # speed copies of an earlier reading
        # chapter markers (one per section heading) + title, so phone
        # players (Apple Podcasts/Books, VLC...) can skip between sections
        try:
            chapters = pdf_reader.build_chapters(
                timeline, pdf_reader.probe_duration(output_path))
            title = Path(job.get("pdf_name") or "Reading").stem
            pdf_reader.write_chapters(output_path, chapters, title=title)
            log(job_id, f"Added {len(chapters)} chapter marker(s) to the audio file.")
        except Exception as e:  # noqa: BLE001 -- chapters are a nice-to-have
            log(job_id, f"(couldn't add chapter markers: {e})")
        with JOBS_LOCK:
            JOBS[job_id]["audio_path"] = output_path
            JOBS[job_id]["pdf_timeline"] = timeline
            JOBS[job_id]["baked_speed"] = 1.0
        try:
            _library_add(job_id, label, text)
        except OSError as e:
            log(job_id, f"(couldn't save to the PDF library: {e})")
        set_state(job_id, "done")
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        log(job_id, f"Error: {e}")
        set_error(job_id, str(e))


# --------------------------------------------------------------------------
# PDF queue, kept on the Mac (since v2.5). Add PDFs from any device, close
# the page or lock the phone, and the Mac keeps reading them one after
# another. Saved in web_jobs/pdf_queue.json, so if the app is closed or the
# Mac restarts, the queue carries on when the app starts again (a reading
# that was cut off continues from the passage where it stopped). When
# everything queued is done, your phone gets a notification (notify.py).
# --------------------------------------------------------------------------
PDF_QUEUE_FILE = JOBS_DIR / "pdf_queue.json"
PDF_QUEUE_LOCK = threading.Lock()
PDF_QUEUE_WAKE = threading.Condition(PDF_QUEUE_LOCK)
PDF_QUEUE: dict = {"items": [], "batch_done": [], "batch_failed": []}


def _save_pdf_queue() -> None:
    """Caller holds PDF_QUEUE_LOCK."""
    tmp = PDF_QUEUE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(PDF_QUEUE), encoding="utf-8")
    tmp.replace(PDF_QUEUE_FILE)


def pdf_queue_left() -> int:
    with PDF_QUEUE_LOCK:
        return sum(1 for q in PDF_QUEUE["items"] if q["state"] in ("queued", "reading"))


def _register_pdf_job(job_id: str, name: str | None, state: str) -> bool:
    job_dir = JOBS_DIR / job_id
    if not re.fullmatch(r"[0-9a-f]{12}", job_id) or not job_dir.is_dir():
        return False
    with JOBS_LOCK:
        if job_id in JOBS:
            return True
        pdfs = sorted(job_dir.glob("pdf.*"))
        audio = job_dir / "reading.m4a"
        JOBS[job_id] = {
            "state": state, "log": [], "error": None, "segments": None, "dir": str(job_dir),
            "video_path": None, "captions_path": None, "youtube_url": None, "output_path": None,
            "progress": None, "translate": False, "skip_review": False,
            "detect_mixed_languages": False,
            "pdf_path": str(pdfs[0]) if pdfs else None, "pdf_name": name,
            "audio_path": str(audio) if audio.exists() else None, "pdf_timeline": None,
            "preview": None, "baked_speed": 1.0,
        }
    return True


def restore_pdf_queue() -> int:
    """At startup: load the saved queue; readings that were cut off go back
    to the front of the line. Returns how many are left to read."""
    try:
        data = json.loads(PDF_QUEUE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    items = []
    for q in data.get("items") or []:
        if q.get("state") not in ("queued", "reading") or not q.get("text"):
            continue
        if not _register_pdf_job(str(q.get("job_id", "")), q.get("name"), "queued"):
            continue
        q["state"] = "queued"
        items.append(q)
    with PDF_QUEUE_LOCK:
        PDF_QUEUE["items"] = items
        PDF_QUEUE["batch_done"] = list(data.get("batch_done") or [])
        PDF_QUEUE["batch_failed"] = list(data.get("batch_failed") or [])
        _save_pdf_queue()
    return len(items)


def pdf_queue_add(job_id: str, text: str, tts: str, voice: str | None, label: str,
                  name: str | None) -> None:
    with PDF_QUEUE_WAKE:
        cur = next((q for q in PDF_QUEUE["items"] if q["job_id"] == job_id), None)
        if cur and cur["state"] == "reading":
            raise ValueError("That PDF is being read right now.")
        PDF_QUEUE["items"] = [q for q in PDF_QUEUE["items"] if q["job_id"] != job_id]
        PDF_QUEUE["items"].append({
            "job_id": job_id, "name": name or "reading.pdf", "text": text, "tts": tts,
            "voice": voice, "label": label, "state": "queued", "queued_at": time.time(),
            "error": None,
        })
        _save_pdf_queue()
        PDF_QUEUE_WAKE.notify_all()
    with JOBS_LOCK:
        JOBS[job_id]["state"] = "queued"
        JOBS[job_id]["error"] = None
        JOBS[job_id]["log"] = []
        JOBS[job_id]["progress"] = None
        JOBS[job_id]["preview"] = None


def pdf_queue_cancel(job_id: str) -> bool:
    with PDF_QUEUE_LOCK:
        cur = next((q for q in PDF_QUEUE["items"] if q["job_id"] == job_id), None)
        if not cur or cur["state"] == "reading":
            return False
        PDF_QUEUE["items"].remove(cur)
        _save_pdf_queue()
    with JOBS_LOCK:
        if job_id in JOBS and JOBS[job_id]["state"] == "queued":
            JOBS[job_id]["state"] = "created"
    return True


def pdf_queue_snapshot() -> list[dict]:
    with PDF_QUEUE_LOCK:
        return [{"job_id": q["job_id"], "name": q["name"], "state": q["state"], "label": q["label"],
                 "tts": q["tts"], "chars": len(q["text"]), "queued_at": q["queued_at"],
                 "error": q.get("error")} for q in PDF_QUEUE["items"]]


def _pdf_queue_finished_batch() -> None:
    """Everything queued is done: one notification for the whole batch."""
    with PDF_QUEUE_LOCK:
        done, failed = PDF_QUEUE["batch_done"], PDF_QUEUE["batch_failed"]
        PDF_QUEUE["batch_done"], PDF_QUEUE["batch_failed"] = [], []
        _save_pdf_queue()
    if not done and not failed:
        return
    if done:
        what = notify.names_or_count(done)
        title = "Your PDFs are ready" if len(done) > 1 else "Your PDF is ready"
        msg = (f"{what} finished reading and {'are' if len(done) > 1 else 'is'} ready to listen to."
               if notify.load()["include_names"] else
               f"{what} finished and {'are' if len(done) > 1 else 'is'} ready to listen to.")
    else:
        title, msg = "PDF reading had a problem", ""
    if failed:
        msg += f" {notify.names_or_count(failed)} had a problem -- open Dubstitute to see what went wrong."
    notify.send_async(title, msg.strip(), "finished", "default", "books")


def pdf_queue_worker() -> None:
    while True:
        with PDF_QUEUE_WAKE:
            nxt = None
            while nxt is None:
                waiting = sorted((q for q in PDF_QUEUE["items"] if q["state"] == "queued"),
                                 key=lambda q: q["queued_at"])
                if waiting:
                    nxt = waiting[0]
                    break
                PDF_QUEUE_WAKE.wait()
            nxt["state"] = "reading"
            nxt["started_at"] = time.time()
            _save_pdf_queue()
        job_id = nxt["job_id"]
        if job_id in JOBS:
            run_pdf_read(job_id, nxt["text"], nxt["tts"], nxt["voice"], 1.0, nxt["label"])
            ok = JOBS[job_id]["state"] == "done"
            err = JOBS[job_id]["error"]
        else:
            ok, err = False, "This PDF's files are gone."
        with PDF_QUEUE_LOCK:
            if nxt in PDF_QUEUE["items"]:
                PDF_QUEUE["items"].remove(nxt)
            (PDF_QUEUE["batch_done"] if ok else PDF_QUEUE["batch_failed"]).append(nxt["name"])
            if not ok:
                # keep failed ones visible (with the reason) until re-queued or removed
                nxt["state"], nxt["error"] = "error", err or "Something went wrong."
                PDF_QUEUE["items"].append(nxt)
            more = any(q["state"] in ("queued", "reading") for q in PDF_QUEUE["items"])
            _save_pdf_queue()
        if not more:
            _pdf_queue_finished_batch()


def start_pdf_queue_worker() -> None:
    threading.Thread(target=pdf_queue_worker, daemon=True, name="pdf-queue").start()


def pdf_queue_forget(job_id: str) -> None:
    with PDF_QUEUE_LOCK:
        before = len(PDF_QUEUE["items"])
        PDF_QUEUE["items"] = [q for q in PDF_QUEUE["items"]
                              if not (q["job_id"] == job_id and q["state"] != "reading")]
        if len(PDF_QUEUE["items"]) != before:
            _save_pdf_queue()


# --------------------------------------------------------------------------
# Playlist queue: paste a YouTube playlist (or channel) link, tick the
# videos you want, and the Mac dubs them one after another with the voice
# and settings you had chosen. Kept in web_jobs/playlist_queue.json, so the
# queue -- and the finished videos -- survive closing the app or restarting
# the Mac; a video that was cut off starts again (its download is reused).
# Review is always skipped (nobody's there to look). When everything queued
# is done, your phone gets one notification (notify.py).
# --------------------------------------------------------------------------
PLAYLIST_FILE = JOBS_DIR / "playlist_queue.json"
PLAYLIST_LOCK = threading.Lock()
PLAYLIST_WAKE = threading.Condition(PLAYLIST_LOCK)
PLAYLIST: dict = {"items": [], "batch_done": [], "batch_failed": [], "waiting_for": None}
_BUSY_STATES = ("processing_captions", "dubbing", "reading_pdf")
_SETTINGS_KEYS = ("tts", "voice", "whisper_engine", "whisper_model", "translate",
                  "detect_mixed_languages", "label")


def _save_playlist() -> None:
    """Caller holds PLAYLIST_LOCK."""
    data = {k: PLAYLIST[k] for k in ("items", "batch_done", "batch_failed")}
    tmp = PLAYLIST_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(PLAYLIST_FILE)


def _playlist_job_ids() -> set[str]:
    with PLAYLIST_LOCK:
        return {q["job_id"] for q in PLAYLIST["items"] if q.get("job_id")}


def playlist_left() -> int:
    with PLAYLIST_LOCK:
        return sum(1 for q in PLAYLIST["items"] if q["state"] in ("queued", "working"))


def _register_video_job(job_id: str, url: str, settings: dict, done: bool,
                        title: str | None = None) -> bool:
    """Re-create a playlist video's job after a restart, reusing whatever it
    already has on disk (the downloaded video, captions, the finished dub)."""
    job_dir = JOBS_DIR / str(job_id)
    if not re.fullmatch(r"[0-9a-f]{12}", str(job_id)) or not job_dir.is_dir():
        return False
    output = job_dir / "output.mp4"
    if done and not output.exists():
        return False
    with JOBS_LOCK:
        if job_id in JOBS:
            return True
        job = _blank_job(job_dir)
        sources = sorted(p for p in job_dir.glob("source.*") if p.suffix not in (".part", ".ytdl"))
        caps = sorted(job_dir.glob("*.vtt"))
        caps = [c for c in caps if c.name != "final_captions.vtt"]
        job.update(
            state="done" if done else "created", youtube_url=url, skip_review=True,
            translate=bool(settings.get("translate")),
            detect_mixed_languages=bool(settings.get("detect_mixed_languages")),
            video_path=str(sources[0]) if sources else None,
            captions_path=str(caps[0]) if caps and not settings.get("translate") else None,
            output_path=str(output) if done else None, title=title,
        )
        JOBS[job_id] = job
    return True


def restore_playlist() -> int:
    """At startup: load the saved playlist queue. Videos that were being
    dubbed go back in line; finished ones stay watchable."""
    try:
        data = json.loads(PLAYLIST_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    items = []
    for q in data.get("items") or []:
        if not isinstance(q, dict) or not playlist.VIDEO_ID_RE.match(str(q.get("video_id", ""))):
            continue
        st = q.get("state")
        q.pop("remove_requested", None)
        if st == "done":
            if not _register_video_job(q.get("job_id"), q["url"], q.get("settings") or {}, True, q.get("title")):
                continue
        elif st in ("queued", "working"):
            q["state"] = "queued"
            if q.get("job_id") and not _register_video_job(q["job_id"], q["url"], q.get("settings") or {}, False, q.get("title")):
                q["job_id"] = None
        elif st == "error":
            if q.get("job_id") and not _register_video_job(q["job_id"], q["url"], q.get("settings") or {}, False, q.get("title")):
                q["job_id"] = None
        elif st != "skipped":
            continue
        items.append(q)
    with PLAYLIST_LOCK:
        PLAYLIST["items"] = items
        PLAYLIST["batch_done"] = list(data.get("batch_done") or [])
        PLAYLIST["batch_failed"] = list(data.get("batch_failed") or [])
        _save_playlist()
    return sum(1 for q in items if q["state"] == "queued")


def _clean_settings(opts: dict) -> dict:
    tts = opts.get("tts") if opts.get("tts") in TTS_BACKENDS else "piper"
    return {
        "tts": tts,
        "voice": (str(opts["voice"])[:200] if opts.get("voice") else None),
        "whisper_engine": "openai" if opts.get("whisper_engine") == "openai" else "local",
        "whisper_model": str(opts.get("whisper_model") or "medium.en")[:40],
        "translate": bool(opts.get("translate")),
        "detect_mixed_languages": bool(opts.get("detect_mixed_languages")),
        "label": str(opts.get("label") or "")[:120],
    }


def playlist_add(videos: list, settings: dict, playlist_title: str | None) -> dict:
    """Queue the picked videos. Unavailable ones are listed as skipped (with
    the reason) so it's clear why they weren't dubbed; videos already
    waiting or being dubbed aren't added twice."""
    settings = _clean_settings(settings or {})
    title = (str(playlist_title or "").strip() or "YouTube playlist")[:200]
    added = skipped = dupes = 0
    now = time.time()
    with PLAYLIST_WAKE:
        active = {q["video_id"] for q in PLAYLIST["items"] if q["state"] in ("queued", "working")}
        for i, v in enumerate(videos or []):
            if not isinstance(v, dict):
                continue
            vid = str(v.get("id") or "")
            if not playlist.VIDEO_ID_RE.match(vid):
                continue
            if vid in active:
                dupes += 1
                continue
            active.add(vid)
            note = v.get("note") if not v.get("available", True) else None
            dur = v.get("duration")
            PLAYLIST["items"].append({
                "id": uuid.uuid4().hex[:10], "video_id": vid,
                # always rebuilt from the id: never pass a link from the page to yt-dlp
                "url": f"https://www.youtube.com/watch?v={vid}",
                "title": str(v.get("title") or vid)[:300],
                "duration": int(dur) if isinstance(dur, (int, float)) and 0 < dur < 10**6 else None,
                "playlist": title, "settings": settings,
                "state": "skipped" if note else "queued",
                "error": str(note)[:200] if note else None,
                "job_id": None, "added_at": now + i * 1e-3, "finished_at": None,
            })
            if note:
                skipped += 1
            else:
                added += 1
        _save_playlist()
        PLAYLIST_WAKE.notify_all()
    return {"added": added, "skipped": skipped, "already_queued": dupes}


def _job_fraction(job: dict) -> float:
    """0..1 for one video: downloading/captions ~first 25%, dubbing the rest."""
    st = job["state"]
    if st == "done":
        return 1.0
    p = job.get("progress") or {}
    frac = 0.0
    if p.get("total"):
        frac = max(0, (p.get("step") or 1) - 1) / p["total"]
        if p.get("sub_total"):
            frac += (p.get("sub_step") or 0) / p["sub_total"] / p["total"]
    frac = min(1.0, max(0.0, frac))
    if st == "processing_captions":
        return 0.03 + 0.22 * frac if job.get("video_path") else 0.01
    if st == "dubbing":
        return 0.25 + 0.75 * frac
    return 0.0


def playlist_snapshot() -> dict:
    with PLAYLIST_LOCK:
        # a failed video fixed by hand (Retry on its error screen) counts as done
        changed = False
        for q in PLAYLIST["items"]:
            job = JOBS.get(q.get("job_id") or "")
            if q["state"] == "error" and job and job["state"] == "done":
                q.update(state="done", error=None, finished_at=time.time())
                changed = True
        if changed:
            _save_playlist()
        items = [dict(q) for q in PLAYLIST["items"]]
        waiting_for = PLAYLIST["waiting_for"]
    out = []
    for q in items:
        pct, step, eta = None, None, None
        job = JOBS.get(q.get("job_id") or "")
        if q["state"] == "working" and job:
            with JOBS_LOCK:
                pct = round(_job_fraction(job) * 100, 1)
                p = job.get("progress") or {}
                step = (p.get("label") or "").strip()
                if job["state"] == "dubbing" and p.get("sub_total"):
                    step = f"Dubbing line {p.get('sub_step') or 0} of {p['sub_total']}"
                elif step:
                    step = re.sub(r" with '[^']*'$", "", step)
                    step = step[:1].upper() + step[1:]
                eta = p.get("eta")
                if job["state"] == "processing_captions" and not job.get("video_path"):
                    step = "Downloading the video"
        elif q["state"] == "done":
            pct = 100.0
        out.append({
            "id": q["id"], "video_id": q["video_id"], "title": q["title"], "duration": q.get("duration"),
            "playlist": q.get("playlist"), "state": q["state"], "error": q.get("error"),
            "job_id": q.get("job_id") if job else None, "pct": pct, "step": step, "eta": eta,
            "stopping": bool(q.get("remove_requested")),
            "voice": (q.get("settings") or {}).get("label") or (q.get("settings") or {}).get("tts"),
        })
    counted = [o for o in out if o["state"] != "skipped"]
    done = sum(1 for o in counted if o["state"] == "done")
    work = sum((o["pct"] or 0) / 100 for o in counted if o["state"] == "working")
    return {
        "items": out,
        "summary": {
            "total": len(counted), "done": done,
            "queued": sum(1 for o in counted if o["state"] == "queued"),
            "working": sum(1 for o in counted if o["state"] == "working"),
            "failed": sum(1 for o in counted if o["state"] == "error"),
            "skipped": len(out) - len(counted),
            "pct": round((done + work) / len(counted) * 100, 1) if counted else 0,
            "waiting_for": waiting_for,
        },
    }


def _delete_job(job_id: str | None) -> None:
    if not job_id:
        return
    with JOBS_LOCK:
        job = JOBS.pop(job_id, None)
    if job and Path(job["dir"]).resolve().parent == JOBS_DIR.resolve():
        shutil.rmtree(job["dir"], ignore_errors=True)


def playlist_remove(item_id: str) -> dict:
    """Waiting/finished/failed: gone at once (a finished dub's files too).
    Being dubbed right now: stopped at the next step, then removed."""
    with PLAYLIST_LOCK:
        q = next((x for x in PLAYLIST["items"] if x["id"] == item_id), None)
        if q is None:
            return {"ok": False, "error": "That video isn't in the playlist queue any more."}
        if q["state"] == "working":
            q["remove_requested"] = True
            if q.get("job_id"):
                CANCELLED_JOBS.add(q["job_id"])
            return {"ok": True, "stopping": True}
        PLAYLIST["items"].remove(q)
        _save_playlist()
    _delete_job(q.get("job_id"))
    return {"ok": True}


def playlist_retry(item_id: str) -> dict:
    with PLAYLIST_WAKE:
        q = next((x for x in PLAYLIST["items"] if x["id"] == item_id), None)
        if q is None or q["state"] not in ("error", "skipped"):
            return {"ok": False, "error": "Only a video that failed or was skipped can be tried again."}
        q.update(state="queued", error=None, added_at=time.time(), finished_at=None)
        _save_playlist()
        PLAYLIST_WAKE.notify_all()
    return {"ok": True}


def playlist_clear_finished() -> int:
    """Take finished/skipped/failed videos off the list (their files too)."""
    with PLAYLIST_LOCK:
        gone = [q for q in PLAYLIST["items"] if q["state"] in ("done", "skipped", "error")]
        PLAYLIST["items"] = [q for q in PLAYLIST["items"] if q not in gone]
        _save_playlist()
    for q in gone:
        _delete_job(q.get("job_id"))
    return len(gone)


def _other_work_running(own: set[str]) -> str | None:
    """Something not from the playlist using the Mac right now (a video you
    started by hand, or a PDF being read)? Then the playlist waits its turn
    rather than making both crawl."""
    with JOBS_LOCK:
        for jid, job in JOBS.items():
            if jid in own or job["state"] not in _BUSY_STATES:
                continue
            return "a PDF that's being read" if job["state"] == "reading_pdf" else "a video you started yourself"
    if any(q["state"] == "reading" for q in pdf_queue_snapshot()):
        return "a PDF that's being read"
    return None


def _notify_name(title: str) -> str:
    # notify.names_or_count() shows file-name stems: keep the whole title
    return title.replace("/", "-").replace("\\", "-") + ".mp4"


def _playlist_finished_batch() -> None:
    with PLAYLIST_LOCK:
        done, failed = PLAYLIST["batch_done"], PLAYLIST["batch_failed"]
        PLAYLIST["batch_done"], PLAYLIST["batch_failed"] = [], []
        _save_playlist()
    if not done and not failed:
        return
    if done:
        what = notify.names_or_count(done, noun="video")
        many = len(done) > 1
        title = "Your playlist videos are dubbed" if many else "Your playlist video is dubbed"
        msg = f"{what} {'are' if many else 'is'} ready to watch."
    else:
        title, msg = "Playlist dubbing had a problem", ""
    if failed:
        msg += f" {notify.names_or_count(failed, noun='video')} couldn't be dubbed -- open Dubstitute to see why."
    notify.send_async(title, msg.strip(), "finished", "default", "clapper")


def _run_playlist_item(q: dict) -> None:
    s = q.get("settings") or {}
    job_id = q.get("job_id")
    if not job_id or job_id not in JOBS:
        job_id = new_job()
        with PLAYLIST_LOCK:
            q["job_id"] = job_id
            _save_playlist()
    with JOBS_LOCK:
        job = JOBS[job_id]
        job.update(youtube_url=q["url"], skip_review=True, error=None, output_path=None, title=q["title"],
                   translate=bool(s.get("translate")),
                   detect_mixed_languages=bool(s.get("detect_mixed_languages")))
    log(job_id, f"Playlist video: {q['title']}")
    tts, voice = s.get("tts") or "piper", s.get("voice") or None
    if JOBS[job_id]["segments"] is not None:
        run_phase_b(job_id, tts, voice)   # captions already done: only the dub failed last time
    else:
        run_phase_a(job_id, tts, voice, s.get("whisper_engine") or "local",
                    s.get("whisper_model") or "medium.en")


def playlist_worker() -> None:
    while True:
        with PLAYLIST_WAKE:
            while True:
                waiting = [q for q in PLAYLIST["items"] if q["state"] == "queued"]
                if waiting:
                    own = {x["job_id"] for x in PLAYLIST["items"] if x.get("job_id")}
                    PLAYLIST_LOCK.release()
                    try:
                        busy = _other_work_running(own)
                    finally:
                        PLAYLIST_LOCK.acquire()
                    PLAYLIST["waiting_for"] = busy
                    if not busy:
                        waiting = [q for q in PLAYLIST["items"] if q["state"] == "queued"]
                        if waiting:
                            break
                PLAYLIST_WAKE.wait(timeout=5 if waiting else None)
            nxt = min(waiting, key=lambda q: q["added_at"])
            nxt["state"] = "working"
            _save_playlist()
        try:
            _run_playlist_item(nxt)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            if nxt.get("job_id") in JOBS:
                set_error(nxt["job_id"], str(e))
        job = JOBS.get(nxt.get("job_id") or "")
        ok = bool(job and job["state"] == "done")
        err = (job or {}).get("error") or "Something went wrong."
        removed = False
        with PLAYLIST_LOCK:
            if nxt.get("remove_requested") or nxt not in PLAYLIST["items"]:
                removed = True
                if nxt in PLAYLIST["items"]:
                    PLAYLIST["items"].remove(nxt)
            else:
                nxt["state"] = "done" if ok else "error"
                nxt["error"] = None if ok else err
                nxt["finished_at"] = time.time()
                (PLAYLIST["batch_done"] if ok else PLAYLIST["batch_failed"]).append(_notify_name(nxt["title"]))
            more = any(q["state"] in ("queued", "working") for q in PLAYLIST["items"])
            _save_playlist()
        if removed:
            CANCELLED_JOBS.discard(nxt.get("job_id"))
            _delete_job(nxt.get("job_id"))
        if not more:
            _playlist_finished_batch()


def start_playlist_worker() -> None:
    threading.Thread(target=playlist_worker, daemon=True, name="playlist").start()


# --------------------------------------------------------------------------
# Listening speed + presets: saved on the Mac (web_jobs/prefs.json), so the
# iPhone and the Mac share them. "rev" goes up on every change, so open
# pages notice and pick up a change made on another device.
# --------------------------------------------------------------------------
PREFS_FILE = JOBS_DIR / "prefs.json"
PREFS_LOCK = threading.Lock()
LISTEN_SPEEDS = (0.5, 0.75, 0.9, 1.0, 1.1, 1.15, 1.2, 1.25, 1.3, 1.4, 1.5, 1.6, 1.75, 2.0, 2.25, 2.5, 3.0)


def load_prefs() -> dict:
    prefs = {"listen_speed": None, "presets": [], "rev": 0}
    try:
        prefs.update(json.loads(PREFS_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    return prefs


def _save_prefs(prefs: dict) -> dict:
    prefs["rev"] = int(prefs.get("rev") or 0) + 1
    tmp = PREFS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(prefs, indent=2), encoding="utf-8")
    tmp.replace(PREFS_FILE)
    return prefs


def _clean_speed(v) -> float | None:
    try:
        f = round(float(v), 2)
    except (TypeError, ValueError):
        return None
    return f if 0.5 <= f <= 3.0 else None


def _clean_preset(data: dict) -> dict:
    name = re.sub(r"\s+", " ", str(data.get("name") or "")).strip()[:40]
    if not name:
        raise ValueError("Give the preset a name.")
    tts = str(data.get("tts") or "piper")
    if tts not in TTS_BACKENDS:
        raise ValueError("Unknown voice engine.")
    voice = data.get("voice")
    voice = str(voice)[:200] if voice else None
    return {
        "id": uuid.uuid4().hex[:8], "name": name, "tts": tts, "voice": voice,
        "voice_label": str(data.get("voice_label") or "")[:120],
        "speed": _clean_speed(data.get("speed")) or 1.0,
        "skip_clutter": data.get("skip_clutter", True) is not False,
    }


# --------------------------------------------------------------------------
# Downloading a reading at another speed: copies are made on request (the
# original stays at normal speed), kept next to the reading so asking again
# is instant. Only the 3 most recent copies are kept per reading.
# --------------------------------------------------------------------------
SPEED_COPY_LOCKS: dict[str, threading.Lock] = {}


def pdf_speed_copy(job_id: str, speed: float) -> Path:
    job = JOBS[job_id]
    src = Path(job["audio_path"])
    baked = float(job.get("baked_speed") or 1.0)
    factor = speed / baked
    if abs(factor - 1.0) < 1e-3:
        return src
    dest = src.with_name(f"reading_{speed:.2f}x.m4a")
    with SPEED_COPY_LOCKS.setdefault(job_id, threading.Lock()):
        if dest.exists() and dest.stat().st_mtime >= src.stat().st_mtime:
            os.utime(dest)   # mark as recently used
            return dest
        title = Path(job.get("pdf_name") or "Reading").stem + f" ({speed:g}x)"
        pdf_reader.render_at_speed(str(src), str(dest), factor, job.get("pdf_timeline") or [], title)
        copies = sorted(src.parent.glob("reading_*x.m4a"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in copies[3:]:
            old.unlink(missing_ok=True)
    return dest


# --------------------------------------------------------------------------
# Start automatically when you log in to the Mac (a per-user LaunchAgent).
# Runs in the background (no Terminal window), keeps the Mac awake like
# the launcher does, and restarts the app if it ever crashes. Needed for
# "the queue continues after the Mac restarts": after a restart, the app
# starts as soon as you log in.
# --------------------------------------------------------------------------
LAUNCH_AGENT_LABEL = "com.dubstitute.app"
LAUNCH_AGENT = Path.home() / "Library" / "LaunchAgents" / f"{LAUNCH_AGENT_LABEL}.plist"


def autostart_enabled() -> bool:
    return LAUNCH_AGENT.exists()


def set_autostart(on: bool) -> None:
    import plistlib
    if not on:
        LAUNCH_AGENT.unlink(missing_ok=True)
        return
    py = BASE_DIR / "venv" / "bin" / "python3"
    if not py.exists():
        raise RuntimeError("Run \"1. Install and Run.command\" once first (it sets up the app's Python).")
    LAUNCH_AGENT.parent.mkdir(parents=True, exist_ok=True)
    plist = {
        "Label": LAUNCH_AGENT_LABEL,
        "ProgramArguments": ["/usr/bin/caffeinate", "-is", str(py), str(BASE_DIR / "app.py"), "--background"],
        "WorkingDirectory": str(BASE_DIR),
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},   # restart after a crash, not after a normal quit
        "ThrottleInterval": 30,
        "ProcessType": "Interactive",
        "EnvironmentVariables": {
            "PATH": f"{BASE_DIR / 'venv' / 'bin'}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "VIRTUAL_ENV": str(BASE_DIR / "venv"),
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        "StandardOutPath": str(JOBS_DIR / "app.log"),
        "StandardErrorPath": str(JOBS_DIR / "app.log"),
    }
    tmp = LAUNCH_AGENT.with_suffix(".tmp")
    with open(tmp, "wb") as f:
        plistlib.dump(plist, f)
    tmp.replace(LAUNCH_AGENT)


# --------------------------------------------------------------------------
# HTTP handler
# --------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = f"Dubstitute/{APP_VERSION}"
    protocol_version = "HTTP/1.1"
    remote = False   # True on the password-protected door other devices use

    # -- remote access (iPhone & other devices) -------------------------------

    _PUBLIC_PATHS = ("/apple-touch-icon.png", "/manifest.webmanifest", "/favicon.ico")

    def _remote_gate(self) -> bool:
        """On the remote door: let a request through only with a valid login
        cookie. Answers it (login page / 401) and returns False otherwise."""
        if not self.remote:
            # The Mac's own door: still refuse changes that another website
            # open in the browser tries to send here (cross-site request
            # forgery) -- e.g. pointing your notifications somewhere else.
            origin = self.headers.get("Origin")
            if self.command != "GET" and origin and origin != "null":
                o = urlparse(origin)
                host = (self.headers.get("Host") or "").lower()
                if o.netloc.lower() != host or (o.hostname or "") not in ("127.0.0.1", "localhost"):
                    self._drain_body()
                    self._send_json({"ok": False, "error": "Request from another site refused."}, 403)
                    return False
            return True
        path = urlparse(self.path).path
        if path in self._PUBLIC_PATHS:
            return True
        # Refuse requests that another website's page tries to send here
        # (cross-site request forgery): browsers always say where they come from.
        origin = self.headers.get("Origin")
        if self.command != "GET" and origin:
            allowed = {h.lower() for h in (self.headers.get("Host"), self.headers.get("X-Forwarded-Host")) if h}
            o = urlparse(origin)
            if o.netloc.lower() not in allowed and (o.hostname or "").lower() not in remote_access.own_hostnames():
                self._drain_body()
                self._send_json({"ok": False, "error": "Request from another site refused."}, 403)
                return False
        if self.command == "POST" and path == "/api/login":
            self._login()
            return False
        token = remote_access.token_from_cookie_header(self.headers.get("Cookie"))
        if remote_access.has_password() and remote_access.valid_session(token):
            return True
        self._drain_body()
        if self.command == "GET" and not path.startswith("/api/"):
            self._send_html(remote_access.login_page())
        else:
            self._send_json({"ok": False, "error": "Please log in again.", "login": True}, 401)
        return False

    def _drain_body(self):
        """Read (and drop) a request body we won't use, so the connection
        stays usable and the browser gets our answer."""
        length = int(self.headers.get("Content-Length", 0) or 0)
        while length > 0:
            chunk = self.rfile.read(min(65536, length))
            if not chunk:
                break
            length -= len(chunk)

    def _login(self):
        try:
            body = self._read_json_body()
        except ValueError:
            body = {}
        if not remote_access.has_password():
            return self._send_json({"ok": False, "error": "Set a password on your Mac first."}, 403)
        try:
            ok = remote_access.check_password(str(body.get("password", "")))
        except remote_access.LockedOut:
            print("Remote access: too many wrong passwords -- logins paused for 15 minutes.")
            return self._send_json({"ok": False, "error": (
                "Too many wrong passwords. Logins are paused for 15 minutes.")}, 429)
        if not ok:
            print(f"Remote access: wrong password from {self.headers.get('Tailscale-User-Login') or 'a device'}.")
            return self._send_json({"ok": False, "error": "Wrong password."}, 403)
        token = remote_access.new_session()
        data = json.dumps({"ok": True}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Set-Cookie", remote_access.session_cookie(token))
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _logout(self):
        token = remote_access.token_from_cookie_header(self.headers.get("Cookie"))
        remote_access.end_session(token)
        data = json.dumps({"ok": True}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Set-Cookie", remote_access.clear_cookie())
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_html(self, html: str, status: int = 200):
        data = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _remote_status(self):
        port = REMOTE["port"]
        info = remote_access.tailscale_status(port) if not self.remote else {}
        self._send_json({
            "this_is_remote": self.remote,
            "enabled": remote_access.is_enabled(),
            "has_password": remote_access.has_password(),
            "door_open": port is not None,
            "tailscale": info,
            "tailscale_launch": dict(remote_access.launch_state) if not self.remote else {},
        })

    def _remote_setup(self, action):
        # Only from the Mac itself: a phone can't change the password or
        # switch access on/off.
        try:
            body = self._read_json_body()
        except ValueError:
            body = {}
        if self.remote:
            return self._send_json({"ok": False, "error": "Change this on your Mac."}, 403)
        if action == "password":
            try:
                remote_access.set_password(str(body.get("password", "")))
            except ValueError as e:
                return self._send_json({"ok": False, "error": str(e)}, 400)
            return self._send_json({"ok": True})
        if action == "enable":
            if not remote_access.has_password():
                return self._send_json({"ok": False, "error": "Choose a password first."}, 400)
            if not remote_access.tailscale_cli():
                return self._send_json({"ok": False, "error": "Install Tailscale on this Mac first."}, 400)
            remote_access.set_enabled(True)
            port = open_remote_door()
            remote_access.start_serving(port)
            return self._send_json({"ok": True})
        if action == "disable":
            remote_access.set_enabled(False)
            remote_access.stop_serving()
            close_remote_door()
            return self._send_json({"ok": True})
        if action == "logout-all":
            remote_access.logout_everywhere()
            return self._send_json({"ok": True})
        if action == "open-tailscale":
            if not remote_access.open_tailscale_app():
                return self._send_json({"ok": False, "error": "Couldn't find the Tailscale app on this Mac."}, 400)
            return self._send_json({"ok": True})
        self.send_error(404)

    def log_message(self, fmt, *args):  # quiet default access logging
        pass

    # -- helpers -----------------------------------------------------------

    def _send_json(self, obj, status=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b""
        return json.loads(raw) if raw else {}

    def _serve_file(self, path: Path, content_type: str):
        if not path.exists():
            self.send_error(404)
            return
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _serve_index(self):
        if not INDEX_HTML.exists():
            self.send_error(404)
            return
        html = (
            INDEX_HTML.read_text(encoding="utf-8")
            .replace("{{VERSION}}", APP_VERSION)
            .replace("{{PIPER_VOICES_JSON}}", json.dumps(redub.PIPER_VOICES))
            .replace("{{OPENAI_VOICES_JSON}}", json.dumps(redub.OPENAI_VOICES))
            .replace("{{IS_REMOTE}}", "true" if self.remote else "false")
        )
        data = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    # -- GET -----------------------------------------------------------

    def do_GET(self):
        if not self._remote_gate():
            return
        parsed = urlparse(self.path)
        path = parsed.path
        parts = path.strip("/").split("/")

        if path in ("/", "/index.html"):
            return self._serve_index()

        if path == "/apple-touch-icon.png" or path == "/favicon.ico":
            return self._serve_file(BASE_DIR / "web" / "apple-touch-icon.png", "image/png")
        if path == "/manifest.webmanifest":
            data = remote_access.MANIFEST.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/manifest+json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/api/remote/status":
            return self._remote_status()

        if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "status":
            return self._status(parts[2])

        if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "result":
            want_download = "download" in parse_qs(parsed.query)
            return self._result(parts[2], want_download)

        if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "video":
            return self._source_video(parts[2])

        if len(parts) == 6 and parts[:2] == ["api", "jobs"] and parts[3:5] == ["preview", "clip"]:
            return self._preview_clip(parts[2], parts[5])

        if len(parts) == 5 and parts[:2] == ["api", "jobs"] and parts[3:] == ["preview", "background"]:
            if parts[2] not in JOBS:
                return self.send_error(404)
            return self._send_ranged(_preview_dir(parts[2]) / "background.m4a", "audio/mp4")

        if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "audio":
            q = parse_qs(parsed.query)
            ext = "m4b" if q.get("ext") == ["m4b"] else "m4a"
            speed = _clean_speed((q.get("speed") or [None])[0]) if "download" in q else None
            return self._pdf_audio(parts[2], "download" in q, ext, speed)

        if parts == ["api", "pdf-library"]:
            entries = sorted(_load_pdf_library(), key=lambda e: e.get("created", 0))
            return self._send_json({"items": [dict(e, speed=_baked_speed(e))
                                              for e in entries if e.get("job_id") in JOBS]})

        if parts == ["api", "pdf-queue"]:
            # polled every few seconds by open pages (Mac and phone alike)
            return self._send_json({"items": pdf_queue_snapshot(), "prefs_rev": load_prefs()["rev"]})

        if parts == ["api", "playlist"]:
            return self._send_json(playlist_snapshot())

        if parts == ["api", "prefs"]:
            return self._send_json(dict(load_prefs(), speeds=LISTEN_SPEEDS))

        if parts == ["api", "notify"]:
            return self._send_json(dict(notify.public_config(), can_edit=True))

        if parts == ["api", "autostart"]:
            return self._send_json({"enabled": autostart_enabled(), "can_edit": not self.remote})

        if parts == ["api", "voice-clone", "status"]:
            return self._voice_clone_status()

        if len(parts) == 5 and parts[:3] == ["api", "voice-clone", "songs"] and parts[4] == "audio":
            wav = voice_clone.song_wav(parts[3])
            if wav is None:
                return self.send_error(404)
            return self._send_ranged(wav, "audio/wav")

        if len(parts) == 5 and parts[:3] == ["api", "voice-clone", "saved"] and parts[4] == "audio":
            wav = voice_clone.saved_voice_wav(parts[3])
            if wav is None:
                return self.send_error(404)
            return self._send_ranged(wav, "audio/wav")

        if parts == ["api", "voice-clone", "reference"]:
            if not voice_clone.REFERENCE_WAV.exists():
                return self.send_error(404)
            return self._send_ranged(voice_clone.REFERENCE_WAV, "audio/wav")

        if parts == ["api", "config"]:
            return self._get_config()

        self.send_error(404)

    def _get_config(self):
        # Never echo the actual key back to the browser once saved -- only
        # whether one is set (from the environment or saved locally) and,
        # if it came from the environment, say so (saving one in the UI
        # would be redundant/confusing in that case).
        self._send_json({
            "openai_key_set": bool(config_store.get_openai_api_key()),
            "openai_key_from_env": bool(os.environ.get("OPENAI_API_KEY")),
            "background_preservation_available": vocal_removal.is_available(),
            "pdf_reading_available": pdf_reader.is_available(),
        })

    def _voice_clone_status(self):
        samples = voice_clone.list_samples()
        sample_indices = []
        for p in samples:
            try:
                sample_indices.append(int(p.stem.split("_")[1]))
            except (IndexError, ValueError):
                continue
        self._send_json({
            "has_reference": voice_clone.has_reference_voice(),
            "recorded_at": voice_clone.reference_recorded_at(),
            "prompts": voice_clone.PROMPTS,
            "sample_indices": sorted(sample_indices),
            "parts": voice_clone.reference_parts(),
            "songs": [{k: v for k, v in song.items() if k != "path"} for song in voice_clone.list_songs()],
            "song_jobs": [
                {"id": sid, "name": j["name"], "state": j["state"], "message": j["message"], "error": j["error"],
                 "percent": j.get("percent"), "remaining": j.get("remaining")}
                for sid, j in SONG_JOBS.items() if j["state"] != "done"
            ],
            "vocal_isolation_available": vocal_removal.is_available(),
            "saved_voices": voice_clone.list_saved_voices(),
            "engine": dict(ENGINE),
        })

    def _status(self, job_id):
        if job_id not in JOBS:
            return self.send_error(404, "unknown job")
        with JOBS_LOCK:
            job = JOBS[job_id]
            payload = {
                "state": job["state"], "log": job["log"], "error": job["error"],
                "progress": job["progress"],
            }
            # Included whenever available (not just mid-review) so the
            # "Edit segments" button on the result screen can fetch them
            # for an already-finished job too.
            if job["segments"] is not None:
                payload["segments"] = job["segments"]
            if job["pdf_timeline"] is not None:
                payload["pdf_timeline"] = job["pdf_timeline"]
            if job["preview"] is not None:
                payload["preview"] = job["preview"]
        self._send_json(payload)

    def _pdf_audio(self, job_id, want_download, ext="m4a", speed=None):
        if job_id not in JOBS or not JOBS[job_id]["audio_path"]:
            return self.send_error(404)
        name = None
        path = Path(JOBS[job_id]["audio_path"])
        if want_download:
            stem = re.sub(r"[^A-Za-z0-9._ -]", "", Path(JOBS[job_id].get("pdf_name") or "reading").stem)
            if speed:
                try:
                    path = pdf_speed_copy(job_id, speed)
                except Exception as e:  # noqa: BLE001
                    return self._send_json({"ok": False, "error": str(e)}, 500)
                if abs(speed - 1.0) > 1e-3:
                    stem = f"{stem or 'reading'} ({speed:g}x)"
            # .m4b = same file; Apple Books treats it as an audiobook with chapters
            name = f"{stem or 'reading'}.{ext}"
        return self._send_ranged(path, "audio/mp4", download_name=name)

    def _send_ranged(self, path: Path, content_type: str, download_name: str | None = None):
        """Serve a file with HTTP Range support: Safari refuses to play
        (and no browser can seek in) <video>/<audio> sources without it."""
        if not path.exists():
            return self.send_error(404)
        size = path.stat().st_size
        start, end = 0, size - 1
        status = 200
        m = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range", "").strip())
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                if m.group(2):
                    end = min(int(m.group(2)), size - 1)
            else:  # suffix range: last N bytes
                start = max(0, size - int(m.group(2)))
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = 206
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if download_name:
            # plain-ASCII fallback + the real (possibly non-English) name
            ascii_name = re.sub(r'[^A-Za-z0-9 ._()-]', "_", download_name).strip() or "download"
            self.send_header("Content-Disposition",
                             f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(download_name)}")
        self.end_headers()
        try:
            with open(path, "rb") as f:
                f.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = f.read(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass  # browser cancelled (e.g. seeked elsewhere) -- normal for media

    def _source_video(self, job_id):
        # Serves the source video back to the browser for the review-screen
        # player. When the video was dropped in the browser, the frontend
        # already has it locally as a blob and doesn't need this -- this is
        # for the YouTube-link path, where the video only exists server-side.
        # Also used by the live preview while dubbing, which needs seeking
        # (Range requests) to work.
        if job_id not in JOBS or not JOBS[job_id]["video_path"]:
            return self.send_error(404)
        path = Path(JOBS[job_id]["video_path"])
        ctype = mimetypes.guess_type(path.name)[0] or "video/mp4"
        return self._send_ranged(path, ctype)

    def _preview_clip(self, job_id, index_str):
        if job_id not in JOBS or JOBS[job_id]["preview"] is None:
            return self.send_error(404)
        try:
            index = int(index_str)
        except ValueError:
            return self.send_error(404)
        if index < 0 or index >= JOBS[job_id]["preview"]["ready"]:
            return self.send_error(404)
        return self._send_ranged(_preview_dir(job_id) / f"{index:05d}.wav", "audio/wav")

    def _result(self, job_id, want_download):
        if job_id not in JOBS or not JOBS[job_id]["output_path"]:
            return self.send_error(404)
        path = Path(JOBS[job_id]["output_path"])
        return self._send_ranged(path, "video/mp4",
                                 download_name=_download_name(JOBS[job_id]) if want_download else None)

    # -- PUT (raw file uploads) --------------------------------------------

    def do_PUT(self):
        if not self._remote_gate():
            return
        parts = urlparse(self.path).path.strip("/").split("/")
        if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] in ("video", "captions", "pdf"):
            return self._upload(parts[2], parts[3])
        if len(parts) == 4 and parts[:3] == ["api", "voice-clone", "samples"]:
            return self._voice_clone_upload_sample(parts[3])
        if parts == ["api", "voice-clone", "songs"]:
            return self._voice_clone_upload_song()
        self.send_error(404)

    def _voice_clone_upload_song(self):
        if not vocal_removal.is_available():
            return self._send_json({"ok": False, "error": (
                "Separating your voice from the music needs the optional 'demucs' package, "
                "which isn't installed. Re-run \"1. Install and Run.command\" to install it.")}, 400)
        filename = unquote(self.headers.get("X-Filename", "song.mp4"))
        song_id = uuid.uuid4().hex[:12]
        work_dir = JOBS_DIR / f"song_{song_id}"
        work_dir.mkdir(parents=True, exist_ok=True)
        dest = work_dir / ("upload" + (Path(filename).suffix or ".mp4"))
        remaining = int(self.headers.get("Content-Length", 0))
        with open(dest, "wb") as f:
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                f.write(chunk)
                remaining -= len(chunk)
        if dest.stat().st_size == 0:
            shutil.rmtree(work_dir, ignore_errors=True)
            return self._send_json({"ok": False, "error": "empty file"}, 400)
        start_song_job(Path(filename).stem or "Song", source_path=str(dest), song_id=song_id, work_dir=work_dir)
        self._send_json({"ok": True, "id": song_id})

    def _voice_clone_upload_sample(self, index_str):
        try:
            index = int(index_str)
        except ValueError:
            return self._send_json({"ok": False, "error": "invalid sample index"}, 400)

        content_type = self.headers.get("Content-Type", "audio/webm")
        suffix = ".webm"
        if "ogg" in content_type:
            suffix = ".ogg"
        elif "mp4" in content_type or "m4a" in content_type:
            suffix = ".m4a"
        elif "wav" in content_type:
            suffix = ".wav"

        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return self._send_json({"ok": False, "error": "empty recording"}, 400)

        try:
            voice_clone.save_sample(index, raw, suffix=suffix)
        except Exception as e:  # noqa: BLE001
            return self._send_json({"ok": False, "error": str(e)}, 500)
        self._send_json({"ok": True})

    def _upload(self, job_id, kind):
        if job_id not in JOBS:
            return self.send_error(404, "unknown job")
        filename = unquote(self.headers.get("X-Filename", f"{kind}.bin"))
        ext = Path(filename).suffix or {"video": ".mp4", "pdf": ".pdf"}.get(kind, ".vtt")
        dest = Path(JOBS[job_id]["dir"]) / f"{kind}{ext}"

        length = int(self.headers.get("Content-Length", 0))
        remaining = length
        written = 0
        with open(dest, "wb") as f:
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                f.write(chunk)
                written += len(chunk)
                remaining -= len(chunk)

        with JOBS_LOCK:
            JOBS[job_id][f"{kind}_path"] = str(dest)
            if kind == "video":
                JOBS[job_id]["title"] = Path(unquote(filename)).stem[:150] or None
            if kind == "pdf":
                # the browser sends this one URL-encoded, so non-ASCII
                # document names survive the HTTP header
                JOBS[job_id]["pdf_name"] = unquote(filename)
        self._send_json({"ok": True, "bytes": written})

    # -- POST (job lifecycle) -----------------------------------------------

    def do_POST(self):
        if not self._remote_gate():
            return
        parts = urlparse(self.path).path.strip("/").split("/")

        if parts == ["api", "logout"]:
            return self._logout()
        if len(parts) == 3 and parts[:2] == ["api", "remote"]:
            return self._remote_setup(parts[2])

        if parts == ["api", "jobs"]:
            job_id = new_job()
            return self._send_json({"job_id": job_id})

        if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "start":
            return self._start(parts[2])

        if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "continue":
            return self._continue(parts[2])

        if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "retry":
            return self._retry(parts[2])

        if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "redub":
            return self._redub_voice(parts[2])

        if len(parts) == 4 and parts[:2] == ["api", "pdf-library"] and parts[3] == "remove":
            job_id = parts[2]
            if job_id not in JOBS or JOBS[job_id]["state"] in ("reading_pdf", "dubbing", "processing_captions"):
                return self._send_json({"ok": False, "error": "not found or still busy"}, 400)
            pdf_queue_forget(job_id)
            _library_remove(job_id)
            return self._send_json({"ok": True})

        if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "pdf-extract":
            return self._pdf_extract(parts[2])

        if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "pdf-read":
            return self._pdf_read(parts[2])

        if parts == ["api", "pdf-queue", "add"]:
            return self._pdf_queue_add()

        if parts == ["api", "playlist", "expand"]:
            return self._playlist_expand()

        if parts == ["api", "playlist", "add"]:
            data = self._read_json_body()
            videos = data.get("videos")
            if not isinstance(videos, list) or not videos:
                return self._send_json({"ok": False, "error": "Tick at least one video first."}, 400)
            res = playlist_add(videos[:playlist.MAX_VIDEOS], data.get("settings") or {}, data.get("title"))
            return self._send_json(dict(res, ok=True, **playlist_snapshot()))

        if parts == ["api", "playlist", "clear-finished"]:
            return self._send_json({"ok": True, "removed": playlist_clear_finished()})

        if len(parts) == 4 and parts[:2] == ["api", "playlist"] and parts[3] in ("remove", "retry"):
            fn = playlist_remove if parts[3] == "remove" else playlist_retry
            res = fn(parts[2])
            return self._send_json(res, 200 if res.get("ok") else 400)

        if len(parts) == 4 and parts[:2] == ["api", "pdf-queue"] and parts[3] == "cancel":
            return self._send_json({"ok": pdf_queue_cancel(parts[2])})

        if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "audio-speed":
            # make the sped-up/slowed-down copy before the download starts,
            # so the page can show "Preparing..." instead of a stuck download
            job_id = parts[2]
            if job_id not in JOBS or not JOBS[job_id]["audio_path"]:
                return self._send_json({"ok": False, "error": "That reading isn't finished yet."}, 404)
            speed = _clean_speed(self._read_json_body().get("speed"))
            if not speed:
                return self._send_json({"ok": False, "error": "Pick a speed between 0.5x and 3x."}, 400)
            try:
                pdf_speed_copy(job_id, speed)
            except Exception as e:  # noqa: BLE001
                return self._send_json({"ok": False, "error": str(e)}, 500)
            return self._send_json({"ok": True})

        if parts == ["api", "prefs"]:
            data = self._read_json_body()
            with PREFS_LOCK:
                prefs = load_prefs()
                if "listen_speed" in data:
                    sp = _clean_speed(data.get("listen_speed"))
                    if not sp:
                        return self._send_json({"ok": False, "error": "Pick a speed between 0.5x and 3x."}, 400)
                    prefs["listen_speed"] = sp
                prefs = _save_prefs(prefs)
            return self._send_json(dict(prefs, ok=True))

        if parts == ["api", "presets"]:
            try:
                preset = _clean_preset(self._read_json_body())
            except ValueError as e:
                return self._send_json({"ok": False, "error": str(e)}, 400)
            with PREFS_LOCK:
                prefs = load_prefs()
                # same name = update that preset
                prefs["presets"] = [p for p in prefs["presets"] if p["name"].lower() != preset["name"].lower()]
                if len(prefs["presets"]) >= 12:
                    return self._send_json({"ok": False, "error": "You have 12 presets -- remove one first."}, 400)
                prefs["presets"].append(preset)
                prefs = _save_prefs(prefs)
            return self._send_json(dict(prefs, ok=True))

        if len(parts) == 4 and parts[:2] == ["api", "presets"] and parts[3] == "delete":
            with PREFS_LOCK:
                prefs = load_prefs()
                prefs["presets"] = [p for p in prefs["presets"] if p["id"] != parts[2]]
                prefs = _save_prefs(prefs)
            return self._send_json(dict(prefs, ok=True))

        if parts == ["api", "notify"]:
            try:
                return self._send_json(dict(notify.update(self._read_json_body()), ok=True))
            except ValueError as e:
                return self._send_json({"ok": False, "error": str(e)}, 400)

        if parts == ["api", "notify", "test"]:
            ok = notify.send("Dubstitute test", "Notifications from your Mac are working.",
                             tags="tada", force=True)
            cfg = notify.public_config()
            return self._send_json({"ok": ok, "error": None if ok else (cfg["last_error"] or "Couldn't send.")})

        if parts == ["api", "autostart"]:
            if self.remote:
                return self._send_json({"ok": False, "error": "Change this on your Mac."}, 403)
            try:
                set_autostart(bool(self._read_json_body().get("enabled")))
            except Exception as e:  # noqa: BLE001
                return self._send_json({"ok": False, "error": str(e)}, 400)
            return self._send_json({"ok": True, "enabled": autostart_enabled()})

        if parts == ["api", "voice-clone", "finish"]:
            return self._voice_clone_finish()

        if parts == ["api", "voice-clone", "reset"]:
            return self._voice_clone_reset()

        if parts == ["api", "voice-clone", "save"]:
            try:
                info = voice_clone.save_voice(self._read_json_body().get("name") or "")
            except Exception as e:  # noqa: BLE001
                return self._send_json({"ok": False, "error": str(e)}, 400)
            warm_up_clone_engine()  # prepares the new voice's embedding too
            return self._send_json({"ok": True, "voice": info})

        if len(parts) == 5 and parts[:3] == ["api", "voice-clone", "saved"] and parts[4] == "delete":
            voice_clone.delete_saved_voice(parts[3])
            return self._send_json({"ok": True})

        if parts == ["api", "voice-clone", "new"]:
            for sid in list(SONG_JOBS):
                SONG_JOBS.pop(sid, None)
            voice_clone.start_new_voice()
            return self._send_json({"ok": True})

        if parts == ["api", "voice-clone", "warmup"]:
            warm_up_clone_engine()
            return self._send_json({"ok": True, "engine": dict(ENGINE)})

        if parts == ["api", "voice-clone", "songs-link"]:
            if not vocal_removal.is_available():
                return self._send_json({"ok": False, "error": (
                    "Separating your voice from the music needs the optional 'demucs' package, "
                    "which isn't installed. Re-run \"1. Install and Run.command\" to install it.")}, 400)
            url = (self._read_json_body().get("url") or "").strip()
            if not re.match(r"^https?://", url):
                return self._send_json({"ok": False, "error": "Paste a full video link (https://...)."}, 400)
            return self._send_json({"ok": True, "id": start_song_job(url, url=url)})

        if len(parts) == 5 and parts[:3] == ["api", "voice-clone", "songs"] and parts[4] == "delete":
            SONG_JOBS.pop(parts[3], None)
            try:
                voice_clone.delete_song(parts[3])
            except Exception as e:  # noqa: BLE001
                return self._send_json({"ok": False, "error": str(e)}, 500)
            return self._send_json({"ok": True})

        if len(parts) == 5 and parts[:3] == ["api", "voice-clone", "samples"] and parts[4] == "delete":
            return self._voice_clone_delete_sample(parts[3])

        if parts == ["api", "config", "openai-key"]:
            return self._set_openai_key()

        if parts == ["api", "config", "openai-key", "clear"]:
            return self._clear_openai_key()

        if parts == ["api", "resplit-lyrics"]:
            return self._resplit_lyrics()

        self.send_error(404)

    def _playlist_expand(self):
        url = (self._read_json_body().get("url") or "").strip()
        if playlist.classify(url) not in ("playlist", "video_in_playlist"):
            return self._send_json({"ok": False, "error": (
                "That isn't a YouTube playlist or channel link. Open the playlist on YouTube "
                "and copy the link from the address bar or the Share button.")}, 400)
        try:
            info = playlist.expand(url)
        except playlist.PlaylistError as e:
            return self._send_json({"ok": False, "error": str(e)}, 400)
        with PLAYLIST_LOCK:
            state = {}
            for q in PLAYLIST["items"]:
                state[q["video_id"]] = q["state"]
        for e in info["entries"]:
            e["queued"] = state.get(e["id"])  # "done", "queued", "working"... or None
        return self._send_json(dict(info, ok=True))

    def _pdf_extract(self, job_id):
        # Pull the text out of an uploaded PDF, page by page, so the browser
        # can show it (editable) and let you pick a page range before any
        # slow TTS work starts.
        if job_id not in JOBS or not JOBS[job_id]["pdf_path"]:
            return self._send_json({"ok": False, "error": "no PDF uploaded for this job"}, 400)
        if not pdf_reader.is_available():
            return self._send_json({"ok": False, "error":
                "Reading PDFs needs the 'pypdf' package, which isn't installed -- "
                "re-run \"1. Install and Run.command\" (or ./setup.sh) to install it."}, 500)
        try:
            data = self._read_json_body()
            skip = data.get("skip_clutter", True) is not False
            pages = pdf_reader.extract_pages(JOBS[job_id]["pdf_path"], skip_clutter=skip)
        except Exception as e:  # noqa: BLE001
            return self._send_json({"ok": False, "error": f"Couldn't read that PDF: {e}"}, 400)
        self._send_json({"ok": True, "pages": pages, "page_count": len(pages)})

    def _pdf_read(self, job_id):
        if job_id not in JOBS:
            return self.send_error(404, "unknown job")
        if JOBS[job_id]["state"] in ("reading_pdf", "dubbing", "processing_captions"):
            return self._send_json({"ok": False, "error": "job is still busy"}, 400)
        data = self._read_json_body()
        text = (data.get("text") or "").strip()
        if not text:
            return self._send_json({"ok": False, "error": "no text to read"}, 400)
        try:
            # baked into the audio file itself (pitch-preserving), so the
            # download plays at this speed anywhere, not just in the browser
            speed = min(2.0, max(0.5, float(data.get("speed") or 1.0)))
        except (TypeError, ValueError):
            speed = 1.0
        with JOBS_LOCK:
            JOBS[job_id]["error"] = None
            JOBS[job_id]["log"] = []
        t = threading.Thread(
            target=run_pdf_read,
            args=(job_id, text, data.get("tts", "piper"), data.get("voice") or None, speed,
                  (data.get("label") or "")[:200]),
            daemon=True,
        )
        t.start()
        self._send_json({"ok": True})

    def _pdf_queue_add(self):
        data = self._read_json_body()
        job_id = str(data.get("job_id") or "")
        if job_id not in JOBS or not JOBS[job_id]["pdf_path"]:
            return self._send_json({"ok": False, "error": "That PDF isn't on the Mac any more -- add it again."}, 404)
        if JOBS[job_id]["state"] in ("reading_pdf", "dubbing", "processing_captions"):
            return self._send_json({"ok": False, "error": "That PDF is being read right now."}, 400)
        text = (data.get("text") or "").strip()
        if not text:
            return self._send_json({"ok": False, "error": "no text to read"}, 400)
        tts = data.get("tts") or "piper"
        if tts not in TTS_BACKENDS:
            return self._send_json({"ok": False, "error": "Unknown voice engine."}, 400)
        try:
            pdf_queue_add(job_id, text, tts, data.get("voice") or None,
                          str(data.get("label") or "")[:200], JOBS[job_id].get("pdf_name"))
        except ValueError as e:
            return self._send_json({"ok": False, "error": str(e)}, 400)
        return self._send_json({"ok": True})

    def _set_openai_key(self):
        data = self._read_json_body()
        key = (data.get("key") or "").strip()
        if not key:
            return self._send_json({"ok": False, "error": "no key given"}, 400)
        config_store.save_config({"openai_api_key": key})
        self._send_json({"ok": True})

    def _clear_openai_key(self):
        config_store.clear_key("openai_api_key")
        self._send_json({"ok": True})

    def _resplit_lyrics(self):
        # Stateless utility endpoint (no job_id/lookup needed): takes
        # whatever segments the review screen currently has in the browser
        # plus a pasted block of lyrics/dialogue, and returns those same
        # segments back with their text redistributed across the existing
        # timestamps -- see lyrics_resplit.py for why this exists (editing
        # a whole song line-by-line in 3-second chunks is exactly the
        # tedium this avoids).
        data = self._read_json_body()
        segments = data.get("segments")
        lyrics = data.get("lyrics") or ""
        if not segments:
            return self._send_json({"ok": False, "error": "no segments given"}, 400)
        try:
            new_segments, fallback_count = lyrics_resplit.resplit_text_to_segments(segments, lyrics)
        except ValueError as e:
            return self._send_json({"ok": False, "error": str(e)}, 400)
        self._send_json({"ok": True, "segments": new_segments, "fallback_count": fallback_count})

    def _voice_clone_finish(self):
        try:
            voice_clone.stitch_reference()
        except Exception as e:  # noqa: BLE001
            return self._send_json({"ok": False, "error": str(e)}, 400)
        self._send_json({"ok": True, "recorded_at": voice_clone.reference_recorded_at()})

    def _voice_clone_reset(self):
        voice_clone.clear_reference()
        self._send_json({"ok": True})

    def _voice_clone_delete_sample(self, index_str):
        try:
            index = int(index_str)
        except ValueError:
            return self._send_json({"ok": False, "error": "invalid sample index"}, 400)
        voice_clone.delete_sample(index)
        self._send_json({"ok": True})

    def _start(self, job_id):
        if job_id not in JOBS:
            return self.send_error(404, "unknown job")
        opts = self._read_json_body()
        job = JOBS[job_id]
        youtube_url = (opts.get("youtube_url") or "").strip() or None
        if not job["video_path"] and not youtube_url:
            return self._send_json(
                {"ok": False, "error": "no video uploaded and no YouTube link given"}, 400
            )
        if youtube_url:
            with JOBS_LOCK:
                JOBS[job_id]["youtube_url"] = youtube_url
        with JOBS_LOCK:
            JOBS[job_id]["translate"] = bool(opts.get("translate"))
            JOBS[job_id]["skip_review"] = bool(opts.get("skip_review"))
            JOBS[job_id]["detect_mixed_languages"] = bool(opts.get("detect_mixed_languages"))

        t = threading.Thread(
            target=run_phase_a,
            args=(job_id, opts.get("tts", "piper"), opts.get("voice") or None,
                  opts.get("whisper_engine", "local"), opts.get("whisper_model", "medium.en")),
            daemon=True,
        )
        t.start()
        self._send_json({"ok": True})

    def _continue(self, job_id):
        if job_id not in JOBS:
            return self.send_error(404, "unknown job")
        data = self._read_json_body()
        segments = data.get("segments")
        if not segments:
            return self._send_json({"ok": False, "error": "no segments"}, 400)
        with JOBS_LOCK:
            JOBS[job_id]["segments"] = segments
        t = threading.Thread(
            target=run_phase_b,
            args=(job_id, data.get("tts", "piper"), data.get("voice") or None),
            daemon=True,
        )
        t.start()
        self._send_json({"ok": True})

    def _retry(self, job_id):
        # Re-attempt a job that landed in "error", reusing everything it
        # already has on disk/in memory -- an already-downloaded/uploaded
        # video, already-fetched or already-reviewed captions -- instead of
        # starting over from nothing. Only whatever step actually failed
        # runs again. A changed TTS voice/backend or whisper setting in the
        # request body is picked up for that retry; anything already
        # resolved (the video, finished captions) is left untouched.
        if job_id not in JOBS:
            return self.send_error(404, "unknown job")
        job = JOBS[job_id]
        if job["state"] != "error":
            return self._send_json({"ok": False, "error": "job is not in an error state"}, 400)
        opts = self._read_json_body()
        with JOBS_LOCK:
            JOBS[job_id]["error"] = None
        tts_backend = opts.get("tts", "piper")
        voice = opts.get("voice") or None

        if job["segments"] is not None:
            # We'd already resolved usable caption segments (from an
            # uploaded file, or a completed+reviewed transcription) before
            # the failure -- so the failure was in dubbing. Only redo that.
            t = threading.Thread(target=run_phase_b, args=(job_id, tts_backend, voice), daemon=True)
        else:
            # No segments yet -- the failure was somewhere in phase A. Redo
            # it, but it'll skip re-downloading/re-transcribing anything
            # that already succeeded (see the guards in run_phase_a).
            t = threading.Thread(
                target=run_phase_a,
                args=(job_id, tts_backend, voice,
                      opts.get("whisper_engine", "local"), opts.get("whisper_model", "medium.en")),
                daemon=True,
            )
        t.start()
        self._send_json({"ok": True})

    def _redub_voice(self, job_id):
        # Lets you try a different voice on a job that already finished (or
        # errored) without redoing captions/transcription/video-fetching --
        # the timing/segments are already known, only the TTS step reruns.
        if job_id not in JOBS:
            return self.send_error(404, "unknown job")
        job = JOBS[job_id]
        if job["segments"] is None:
            return self._send_json(
                {"ok": False, "error": "no segments available to redub yet"}, 400
            )
        if job["state"] not in ("done", "error"):
            return self._send_json({"ok": False, "error": "job is still busy"}, 400)
        opts = self._read_json_body()
        tts_backend = opts.get("tts", "piper")
        voice = opts.get("voice") or None
        with JOBS_LOCK:
            JOBS[job_id]["error"] = None
        t = threading.Thread(target=run_phase_b, args=(job_id, tts_backend, voice), daemon=True)
        t.start()
        self._send_json({"ok": True})


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

class RemoteHandler(Handler):
    remote = True

    def end_headers(self):
        # browser-side protections for everything the remote door sends
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Strict-Transport-Security", "max-age=31536000")
        super().end_headers()


def find_server(preferred_port: int, handler=None) -> ThreadingHTTPServer:
    handler = handler or Handler
    try:
        return ThreadingHTTPServer((HOST, preferred_port), handler)
    except OSError:
        return ThreadingHTTPServer((HOST, 0), handler)  # OS picks a free port


def open_remote_door() -> int:
    """Start the password-protected server (127.0.0.1 only) that Tailscale
    forwards your other devices to. Returns its port."""
    with REMOTE_LOCK:
        if REMOTE["server"] is None:
            srv = find_server(REMOTE_PORT, RemoteHandler)
            srv.daemon_threads = True
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            REMOTE["server"] = srv
            REMOTE["port"] = srv.server_address[1]
        return REMOTE["port"]


def close_remote_door() -> None:
    with REMOTE_LOCK:
        srv = REMOTE["server"]
        REMOTE["server"] = None
        REMOTE["port"] = None
    if srv is not None:
        threading.Thread(target=lambda: (srv.shutdown(), srv.server_close()), daemon=True).start()


# --------------------------------------------------------------------------
# One copy at a time. Two copies would both work through the PDF queue. If
# the app is already running (e.g. it started by itself at login) and you
# double-click "1. Install and Run.command", the new copy -- which has the
# latest code -- asks the old one to quit and takes over; the queue
# continues where it was.
# --------------------------------------------------------------------------
LOCK_FILE = JOBS_DIR / "app.lock"
HANDOVER_FILE = JOBS_DIR / "handover"
_LOCK_HANDLE = {"f": None}


def take_single_instance_lock() -> bool:
    """Returns True if an older copy was running and handed over to us."""
    import fcntl
    import signal
    f = open(LOCK_FILE, "a+")
    for attempt in range(40):
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except OSError:
            if attempt == 0:
                f.seek(0)
                try:
                    pid = int((f.read() or "0").strip() or 0)
                except ValueError:
                    pid = 0
                print("Dubstitute is already running -- restarting it with this copy...")
                HANDOVER_FILE.write_text(str(os.getpid()))
                if pid > 1:
                    try:
                        os.kill(pid, signal.SIGTERM)
                    except OSError:
                        pass
            time.sleep(0.5)
    else:
        HANDOVER_FILE.unlink(missing_ok=True)
        raise SystemExit("Another copy of Dubstitute is still running and didn't stop. "
                         "Quit it (or restart the Mac) and try again.")
    f.seek(0)
    f.truncate()
    f.write(str(os.getpid()))
    f.flush()
    _LOCK_HANDLE["f"] = f
    took_over = HANDOVER_FILE.exists()
    HANDOVER_FILE.unlink(missing_ok=True)
    return took_over


_STOPPING = {"done": False}


def on_shutdown(reason: str) -> None:
    """Runs once while quitting: tells your phone (unless this is just a
    newer copy taking over)."""
    if _STOPPING["done"]:
        return
    _STOPPING["done"] = True
    if HANDOVER_FILE.exists():
        print("Handing over to the new copy.")
        return
    try:
        notify.app_stopping(reason, pdf_queue_left(), playlist_left())
    except Exception:  # noqa: BLE001
        pass


def install_signal_handlers() -> None:
    import signal
    reasons = {
        signal.SIGTERM: "Dubstitute was closed -- your Mac may be shutting down, restarting or logging out.",
        signal.SIGHUP: "Dubstitute was closed (its Terminal window was closed).",
    }

    def handler(signum, frame):
        on_shutdown(reasons.get(signum, "Dubstitute was closed."))
        raise SystemExit(0)
    for sig in reasons:
        signal.signal(sig, handler)


def start_tailscale(remote_port: int | None) -> None:
    """Open the Tailscale app alongside Dubstitute (in the background, so
    the app itself starts right away), then -- once Tailscale is connected
    -- point it at the password-protected door if remote access is on. If
    Tailscale isn't installed, signed in or switched on, say so clearly in
    Terminal, in the app, and (if remote access is on) on the phone."""
    remote_on = remote_port is not None

    def work():
        res = remote_access.launch_tailscale()
        if res["state"] == "Running":
            print(res["message"])
            if remote_on:
                remote_access.start_serving(remote_port)  # re-points it in case the port changed
                where = res.get("url") or "your Mac's Tailscale address"
                print(f"On your iPhone & other devices: {where}  (password protected)")
            return
        if res["state"] == "NotInstalled" and not remote_on:
            return  # never set up remote access: nothing to nag about
        print()
        print("!! " + res["message"])
        if remote_on:
            print("!! Until then, your iPhone & other devices can't reach Dubstitute "
                  "(it still works normally on this Mac).")
            try:
                notify.send_async("Tailscale isn't connected",
                                  res["message"] + " Until then your iPhone can't reach Dubstitute.",
                                  kind="mac_status", priority="high", tags="warning")
            except Exception:
                pass
            # Keep checking: as soon as it's signed in / switched on, connect.
            for _ in range(360):          # up to ~30 minutes
                time.sleep(5)
                if remote_access.tailscale_status(None).get("running"):
                    remote_access.launch_state.update(state="Running", message="Tailscale is connected.")
                    remote_access.start_serving(remote_port)
                    print("Tailscale is connected now -- your iPhone & other devices can reach Dubstitute again.")
                    return
        print()

    threading.Thread(target=work, daemon=True, name="tailscale-launch").start()


def main() -> None:
    import shutil as _shutil
    import sys
    background = "--background" in sys.argv[1:]
    for exe in ("ffmpeg", "ffprobe"):
        if _shutil.which(exe) is None:
            raise SystemExit(f"'{exe}' not found on PATH -- see README.md for setup.")

    took_over = take_single_instance_lock()
    install_signal_handlers()
    restore_pdf_library()
    queued = restore_pdf_queue()
    if queued:
        print(f"Continuing the PDF queue: {queued} still to read.")
    start_pdf_queue_worker()
    videos = restore_playlist()
    if videos:
        print(f"Continuing the playlist: {videos} video(s) still to dub.")
    start_playlist_worker()
    notify.app_started(queued, quiet=took_over, videos=videos)
    resumed = restore_song_jobs()
    if resumed:
        print(f"Picking up {resumed} song(s) that were still being processed.")
    server = find_server(DEFAULT_PORT)
    url = f"http://{HOST}:{server.server_address[1]}/"
    print(f"Dubstitute v{APP_VERSION} running at {url}")
    remote_port = open_remote_door() if remote_access.is_enabled() else None
    start_tailscale(remote_port)
    print("(Ctrl+C to stop)")
    if not background:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
        on_shutdown("Dubstitute was stopped on your Mac (Ctrl+C).")
    finally:
        on_shutdown("Dubstitute stopped.")


if __name__ == "__main__":
    main()
