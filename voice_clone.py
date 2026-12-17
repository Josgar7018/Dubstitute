#!/usr/bin/env python3
"""
voice_clone.py -- optional "your cloned voice" TTS backend for Dubstitute.

Built from a voice-cloning kit the user already had (record_voice.py /
speak.py, using the open-source XTTS v2 model via coqui-tts). This module
adapts that into the same shape as redub.py's other TTS backends
(tts_fn(text, out_wav, voice) -> None) plus the plumbing app.py needs to
let the recording step happen in the browser instead of a terminal script:
saving each recorded prompt clip, stitching them into one reference clip,
and checking/clearing that state.

torch and TTS.api are ONLY imported inside functions that actually need
them (_load_model, tts_clone) -- importing this module at all (to register
the "clone" backend, or to check has_reference_voice()) must stay cheap
even on a machine where torch/coqui-tts never finished installing, since
those are optional, heavy dependencies (see setup.sh's ensure_optional).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from audio_assembly import probe_duration

BASE_DIR = Path(__file__).resolve().parent
VOICE_DIR = BASE_DIR / "cloned_voice"
SAMPLES_DIR = VOICE_DIR / "samples"
REFERENCE_WAV = VOICE_DIR / "reference_voice.wav"
# Isolated singing from videos/songs you add (instruments removed with
# Demucs). Each is song_<id>.wav + song_<id>.json, and they're mixed into
# reference_voice.wav together with any spoken samples.
SONGS_DIR = VOICE_DIR / "songs"
# XTTS conditions on roughly the first 30s of the reference clip, so the
# reference is capped there and shared between spoken samples and songs.
REFERENCE_BUDGET = 30.0
# Longest stretch of singing kept from one video (after silence is removed).
SONG_KEEP_SECONDS = 60.0
MIN_SONG_VOICE_SECONDS = 4.0
SAMPLE_RATE = 24000

# Same phonetically-varied prompt set as the original record_voice.py, kept
# here as the single source of truth -- app.py serves this list to the
# browser-based recording flow so both sides agree on wording/ordering.
PROMPTS = [
    "The quick brown fox jumps over the lazy dog.",
    "Please call Stella and ask her to bring these things with her from the store.",
    "Six spoons of fresh snow peas, five thick slabs of blue cheese, and maybe a snack for her brother Bob.",
    "We also need a small plastic snake and a big toy frog for the kids.",
    "It's eleven o'clock, and I still haven't had my coffee this morning.",
    "Honestly, I think the best way to learn something new is to just start doing it.",
    "Can you believe how fast this year has gone by already?",
    "The rainbow appeared right after the storm, stretching across the whole valley.",
    "I'll meet you at the corner of Fifth and Main around seven thirty.",
    "That movie was surprisingly good, even though the reviews were pretty mixed.",
    "Wow, I did not expect that at all!",
    "Okay, so here's the plan: we leave early, grab breakfast, and beat the traffic.",
    "A lighthouse stood on the rocky cliff, guiding ships safely through the fog.",
    "Thanks so much for helping me out today, I really appreciate it.",
    "Numbers like twenty-three, forty-seven, and one hundred and two came up in the report.",
]


# --------------------------------------------------------------------------
# Recording state: samples -> stitched reference clip
# --------------------------------------------------------------------------

def has_reference_voice() -> bool:
    return REFERENCE_WAV.exists()


def reference_recorded_at() -> float | None:
    if REFERENCE_WAV.exists():
        return REFERENCE_WAV.stat().st_mtime
    return None


def list_samples() -> list[Path]:
    if not SAMPLES_DIR.exists():
        return []
    return sorted(SAMPLES_DIR.glob("sample_*.wav"))


def save_sample(index: int, raw_bytes: bytes, suffix: str = ".webm") -> Path:
    """Convert one browser-recorded clip (MediaRecorder typically produces
    webm/opus) into a plain wav at the sample rate the rest of the pipeline
    expects, saved as sample_<index>.wav."""
    SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    tmp_in = SAMPLES_DIR / f"_incoming_{index:02d}{suffix}"
    tmp_in.write_bytes(raw_bytes)
    out_path = SAMPLES_DIR / f"sample_{index:02d}.wav"
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(tmp_in), "-ac", "1", "-ar", str(SAMPLE_RATE), str(out_path)],
            check=True, capture_output=True,
        )
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or b"").decode(errors="replace")[-500:]
        raise RuntimeError(f"Couldn't process that recording. {detail}") from e
    finally:
        tmp_in.unlink(missing_ok=True)
    return out_path


def delete_sample(index: int) -> None:
    (SAMPLES_DIR / f"sample_{index:02d}.wav").unlink(missing_ok=True)


def clear_reference() -> None:
    """Clears the spoken recordings (re-record). Songs you added stay; if
    there are any, the reference is rebuilt from them alone."""
    import shutil
    shutil.rmtree(SAMPLES_DIR, ignore_errors=True)
    REFERENCE_WAV.unlink(missing_ok=True)
    if list_songs():
        stitch_reference()


# --------------------------------------------------------------------------
# Songs: your singing, isolated from the music, as extra voice material
# --------------------------------------------------------------------------

def _song_paths(song_id: str) -> tuple[Path, Path]:
    safe = "".join(c for c in song_id if c.isalnum() or c in "-_")
    return SONGS_DIR / f"song_{safe}.wav", SONGS_DIR / f"song_{safe}.json"


def list_songs() -> list[dict]:
    import json
    if not SONGS_DIR.exists():
        return []
    out = []
    for meta in sorted(SONGS_DIR.glob("song_*.json")):
        wav = meta.with_suffix(".wav")
        if not wav.exists():
            continue
        try:
            info = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            info = {}
        info["id"] = meta.stem[len("song_"):]
        info["path"] = str(wav)
        out.append(info)
    out.sort(key=lambda d: d.get("added_at", 0))
    return out


def song_wav(song_id: str) -> Path | None:
    wav, _ = _song_paths(song_id)
    return wav if wav.exists() else None


def delete_song(song_id: str) -> None:
    wav, meta = _song_paths(song_id)
    wav.unlink(missing_ok=True)
    meta.unlink(missing_ok=True)
    if list_samples() or list_songs():
        stitch_reference()
    else:
        REFERENCE_WAV.unlink(missing_ok=True)


# Demucs is slow on a laptop CPU (minutes per minute of audio), and only
# ~a minute of clean singing is kept anyway, so long videos are sampled:
# a few windows spread across the whole thing instead of separating it all.
SONG_WINDOW_SECONDS = 45.0
SONG_WINDOWS = 4


def extract_song_windows(source_path: str, out_wav: str) -> float:
    """Audio for Demucs: the whole track when it's short, otherwise
    SONG_WINDOWS slices of SONG_WINDOW_SECONDS spread evenly through it.
    Returns the seconds of audio written."""
    try:
        total = probe_duration(str(source_path))
    except Exception:  # noqa: BLE001 -- unknown length: just take it all
        total = 0.0
    budget = SONG_WINDOW_SECONDS * SONG_WINDOWS
    if not total or total <= budget * 1.3:
        subprocess.run(["ffmpeg", "-y", "-i", str(source_path), "-vn", "-ar", "44100", "-ac", "2", out_wav],
                       check=True, capture_output=True)
        return total
    # windows centred at 1/(n+1), 2/(n+1), ... of the way through, so intros
    # and outros (often just music or talking) are skipped
    parts, labels = [], []
    for i in range(SONG_WINDOWS):
        centre = total * (i + 1) / (SONG_WINDOWS + 1)
        start = max(0.0, centre - SONG_WINDOW_SECONDS / 2)
        parts.append(f"[0:a]atrim=start={start:.2f}:duration={SONG_WINDOW_SECONDS:.2f},asetpts=PTS-STARTPTS[w{i}]")
        labels.append(f"[w{i}]")
    graph = ";".join(parts) + ";" + "".join(labels) + f"concat=n={SONG_WINDOWS}:v=0:a=1[out]"
    subprocess.run(["ffmpeg", "-y", "-i", str(source_path), "-filter_complex", graph, "-map", "[out]",
                    "-ar", "44100", "-ac", "2", out_wav], check=True, capture_output=True)
    return budget


def add_song(source_path: str, name: str, song_id: str, work_dir: str, log=print,
             on_progress=None) -> dict:
    """Video/audio where you sing -> your isolated voice. Steps: pull the
    audio out, let Demucs remove the instruments, then clean the vocals up
    for cloning (drop the silent gaps between lines, cut rumble, even out
    the level, mono 24 kHz). Saves song_<id>.wav and rebuilds the
    reference clip."""
    import json
    import time
    import vocal_removal

    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    log("Pulling the audio out of the file...")
    mix = work / "song_mix.wav"
    try:
        extract_song_windows(source_path, str(mix))
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or b"").decode(errors="replace")[-400:]
        raise RuntimeError(f"Couldn't read audio from that file. {detail}") from e

    log("Removing the instruments (Demucs). This takes a minute or two...")
    vocals = vocal_removal.isolate_vocals(str(mix), str(work / "separated"), on_progress)

    log("Cleaning up your vocals (removing silences, evening out the level)...")
    SONGS_DIR.mkdir(parents=True, exist_ok=True)
    wav, meta = _song_paths(song_id)
    filt = ",".join([
        "highpass=f=70", "lowpass=f=11000",
        # drop every quiet stretch (instrumental breaks, pauses) longer
        # than 0.3s, keeping only the parts where you're singing
        "silenceremove=start_periods=1:start_threshold=-38dB:start_silence=0.1"
        ":stop_periods=-1:stop_duration=0.3:stop_threshold=-38dB:stop_silence=0.15",
        "dynaudnorm=f=250:g=15",
    ])
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-i", vocals, "-af", filt, "-t", str(SONG_KEEP_SECONDS),
             "-ac", "1", "-ar", str(SAMPLE_RATE), str(wav)],
            check=True, capture_output=True,
        )
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or b"").decode(errors="replace")[-400:]
        raise RuntimeError(f"Couldn't clean up the isolated vocals. {detail}") from e

    try:
        seconds = probe_duration(str(wav)) if wav.exists() else 0.0
    except Exception:  # noqa: BLE001 -- an empty result has no duration at all
        seconds = 0.0
    if seconds < MIN_SONG_VOICE_SECONDS:
        wav.unlink(missing_ok=True)
        raise RuntimeError(
            f"Only found {seconds:.1f}s of singing after removing the music -- "
            "need at least a few seconds of clear vocals. Try a different video."
        )
    info = {"name": name, "seconds": round(seconds, 1), "added_at": time.time()}
    meta.write_text(json.dumps(info), encoding="utf-8")
    log(f"Kept {seconds:.0f}s of your singing. Rebuilding your voice...")
    stitch_reference()
    info.update(id=song_id, path=str(wav))
    return info


def reference_parts() -> dict:
    """What the current reference clip is built from (for the status line)."""
    return {"spoken": len(list_samples()), "songs": len(list_songs())}


def stitch_reference(max_duration: float = REFERENCE_BUDGET) -> Path:
    """Concatenate your material into reference_voice.wav, up to roughly
    max_duration seconds: recorded spoken samples first (in order), then an
    equal slice of each song's isolated vocals. With both kinds, speech gets
    up to two thirds of the budget, since a speaking clone learns most from
    speech and the songs mostly add more of your timbre."""
    samples = list_samples()
    songs = list_songs()
    if not samples and not songs:
        raise RuntimeError("No voice samples recorded yet.")

    pieces: list[tuple[Path, float | None]] = []  # (path, seconds to take or None=all)
    total = 0.0
    speech_budget = max_duration * (2 / 3) if songs else max_duration
    for p in samples:
        pieces.append((p, None))
        total += probe_duration(str(p))
        if total >= speech_budget:
            break
    if songs:
        per_song = max(4.0, (max_duration - total) / len(songs))
        for song in songs:
            pieces.append((Path(song["path"]), per_song))
    chosen = []
    VOICE_DIR.mkdir(parents=True, exist_ok=True)
    trim_dir = VOICE_DIR / "_trim"
    trim_dir.mkdir(exist_ok=True)
    for i, (p, take) in enumerate(pieces):
        if take is None:
            chosen.append(p)
            continue
        dur = probe_duration(str(p))
        # take the slice from the middle of the song -- verses/choruses,
        # away from any intro/outro bleed
        start = max(0.0, (dur - take) / 2)
        out = trim_dir / f"piece_{i:02d}.wav"
        subprocess.run(
            ["ffmpeg", "-y", "-ss", f"{start:.2f}", "-t", f"{take:.2f}", "-i", str(p),
             "-ac", "1", "-ar", str(SAMPLE_RATE), str(out)],
            check=True, capture_output=True,
        )
        chosen.append(out)

    VOICE_DIR.mkdir(parents=True, exist_ok=True)
    list_file = VOICE_DIR / "_concat_list.txt"
    with open(list_file, "w", encoding="utf-8") as f:
        for p in chosen:
            escaped = str(p.resolve()).replace("'", "'\\''")
            f.write(f"file '{escaped}'\n")
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(list_file),
             "-ac", "1", "-ar", str(SAMPLE_RATE), str(REFERENCE_WAV)],
            check=True, capture_output=True,
        )
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or b"").decode(errors="replace")[-500:]
        raise RuntimeError(f"Couldn't build your reference voice clip. {detail}") from e
    finally:
        list_file.unlink(missing_ok=True)
        import shutil
        shutil.rmtree(VOICE_DIR / "_trim", ignore_errors=True)
    return REFERENCE_WAV


# --------------------------------------------------------------------------
# Saved voices: a finished voice gets a name and is kept next to the Piper
# voices (piper_voices/<id>_cloned.wav + .json), plus the XTTS "voice
# embedding" computed from it (<id>_cloned.pth) so it never has to be
# recomputed. Share the .wav with a friend's copy (or keep one per friend).
# --------------------------------------------------------------------------

SAVED_VOICES_DIR = BASE_DIR / "piper_voices"


def voice_slug(name: str) -> str:
    import re
    import unicodedata
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")
    return slug[:40] or "voice"


def _saved_paths(voice_id: str) -> tuple[Path, Path, Path]:
    base = SAVED_VOICES_DIR / f"{voice_slug(voice_id)}_cloned"
    return base.with_suffix(".wav"), base.with_suffix(".json"), base.with_suffix(".pth")


def list_saved_voices() -> list[dict]:
    import json
    if not SAVED_VOICES_DIR.exists():
        return []
    out = []
    for meta in SAVED_VOICES_DIR.glob("*_cloned.json"):
        vid = meta.stem[: -len("_cloned")]
        wav, _, pth = _saved_paths(vid)
        if not wav.exists():
            continue
        try:
            info = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            info = {}
        info.setdefault("name", vid)
        info["id"] = vid
        info["prepared"] = pth.exists()
        out.append(info)
    out.sort(key=lambda d: d["name"].lower())
    return out


def saved_voice_wav(voice_id: str) -> Path | None:
    wav = _saved_paths(voice_id)[0]
    return wav if wav.exists() else None


def save_voice(name: str) -> dict:
    """Saves the voice built so far (reference_voice.wav) under `name`.
    Saving again with the same name replaces that voice."""
    import json
    import shutil
    import time
    name = " ".join(name.split())[:60]
    if not name:
        raise RuntimeError("Give the voice a name first.")
    if not REFERENCE_WAV.exists():
        raise RuntimeError("Nothing to save yet -- record some passages or add a song first.")
    vid = voice_slug(name)
    wav, meta, pth = _saved_paths(vid)
    SAVED_VOICES_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy(REFERENCE_WAV, wav)
    pth.unlink(missing_ok=True)  # old embedding no longer matches
    info = {"name": name, "created": time.time(), **reference_parts(),
            "seconds": round(probe_duration(str(wav)), 1)}
    meta.write_text(json.dumps(info), encoding="utf-8")
    info.update(id=vid, prepared=False)
    return info


def delete_saved_voice(voice_id: str) -> None:
    for p in _saved_paths(voice_id):
        p.unlink(missing_ok=True)


def start_new_voice() -> None:
    """Clears the voice being built (recorded passages and songs), ready for
    someone else's. Saved voices are untouched."""
    import shutil
    shutil.rmtree(SAMPLES_DIR, ignore_errors=True)
    shutil.rmtree(SONGS_DIR, ignore_errors=True)
    REFERENCE_WAV.unlink(missing_ok=True)


def is_engine_installed() -> bool:
    import importlib.util
    return all(importlib.util.find_spec(m) is not None for m in ("torch", "TTS"))


def _voice_settings(xtts) -> dict:
    # the same reference-audio settings coqui-tts itself uses for XTTS
    cfg = xtts.config
    return {"gpt_cond_len": cfg.gpt_cond_len, "gpt_cond_chunk_len": cfg.gpt_cond_chunk_len,
            "max_ref_length": cfg.max_ref_len, "sound_norm_refs": cfg.sound_norm_refs}


def prepare_voice(voice_id: str) -> None:
    """Computes and stores a saved voice's embedding (<id>_cloned.pth), so
    dubbing with it skips that step every time. Loads the model if needed."""
    wav, _, pth = _saved_paths(voice_id)
    if not wav.exists():
        raise RuntimeError(f"No saved voice called '{voice_id}'.")
    if pth.exists():
        return
    xtts = _load_model().synthesizer.tts_model
    xtts.clone_voice(speaker_wav=[str(wav)], speaker_id=pth.stem, voice_dir=str(SAVED_VOICES_DIR),
                     **_voice_settings(xtts))


def warm_up(log=print) -> None:
    """Load the model ahead of time (it takes a while) and prepare any saved
    voice that has no stored embedding yet. The first time, it also
    measures whether the Apple GPU or the CPU is faster on this Mac."""
    try:
        benchmark_devices(log)
    except Exception as e:  # noqa: BLE001 -- just use the default device then
        print(f"[voice_clone] speed check skipped: {e}")
    _load_model()
    for v in list_saved_voices():
        if not v["prepared"]:
            try:
                prepare_voice(v["id"])
            except Exception:  # noqa: BLE001 -- falls back to the slow path at dub time
                pass


# --------------------------------------------------------------------------
# TTS backend -- matches redub.py's tts_fn(text, out_wav, voice) shape
# --------------------------------------------------------------------------

_MODEL = None
_MODEL_DEVICE = None
_MODEL_NAME = "tts_models/multilingual/multi-dataset/xtts_v2"
import threading as _threading
_MODEL_LOCK = _threading.Lock()   # warm-up and a dub can ask at the same time
_FORCE_CPU = [False]              # set after MPS fails once, for the rest of the run


# Which processor XTTS turned out to be fastest on, on this computer (see
# benchmark_devices). The Apple GPU (MPS) isn't automatically faster for
# XTTS: depending on the Mac and PyTorch version it can be several times
# slower than the CPU, so it's measured once instead of assumed.
DEVICE_PREF_FILE = VOICE_DIR / "fastest_device.json"
_BENCH_TEXT = ("This is a short test sentence, read once to see how quickly this computer "
               "can speak with a cloned voice.")


def _saved_device_pref() -> str | None:
    import json
    env = os.environ.get("DUBSTITUTE_XTTS_DEVICE")
    if env in ("cpu", "mps", "cuda"):
        return env
    try:
        return json.loads(DEVICE_PREF_FILE.read_text(encoding="utf-8")).get("device")
    except (OSError, ValueError, AttributeError):
        return None


def benchmark_devices(log=print) -> str | None:
    """Times one sentence on the Apple GPU and on the CPU and remembers the
    faster one. Only runs when there's a choice (MPS available) and it
    hasn't been measured yet. Leaves the winning model loaded. Returns the
    chosen device, or None if nothing was measured."""
    import json
    import tempfile
    import time
    global _MODEL, _MODEL_DEVICE
    if _saved_device_pref():
        return None
    os.environ.setdefault("COQUI_TOS_AGREED", "1")
    os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")
    import torch
    if not (getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available()):
        return None
    ref = next((saved_voice_wav(v["id"]) for v in list_saved_voices()), None) or \
        (REFERENCE_WAV if REFERENCE_WAV.exists() else None)
    if ref is None:
        return None
    from TTS.api import TTS
    results = {}
    keep_cpu = None
    with _MODEL_LOCK:
        _MODEL, _MODEL_DEVICE = None, None
        with tempfile.TemporaryDirectory() as td:
            for dev in ("mps", "cpu"):
                model = None
                try:
                    log(f"Measuring cloned-voice speed on {'the Apple GPU' if dev == 'mps' else 'the CPU'}...")
                    model = TTS(_MODEL_NAME).to(dev)
                    out = os.path.join(td, f"{dev}.wav")
                    model.tts_to_file(text="Warming up.", file_path=out, speaker_wav=str(ref), language="en")
                    t0 = time.time()
                    model.tts_to_file(text=_BENCH_TEXT, file_path=out, speaker_wav=str(ref), language="en")
                    elapsed = time.time() - t0
                    audio = probe_duration(out)
                    results[dev] = elapsed / max(audio, 0.1)  # seconds of work per second of speech
                except Exception as e:  # noqa: BLE001
                    log(f"  {dev} didn't work for XTTS: {e}")
                if dev == "mps":
                    del model
                    model = None
                    try:
                        torch.mps.empty_cache()
                    except Exception:  # noqa: BLE001
                        pass
                else:
                    keep_cpu = model
        if not results:
            return None
        best = min(results, key=results.get)
        VOICE_DIR.mkdir(parents=True, exist_ok=True)
        DEVICE_PREF_FILE.write_text(json.dumps({"device": best, "seconds_per_second": results}),
                                    encoding="utf-8")
        log("  " + ", ".join(f"{d}: {r:.1f}s of work per second of speech" for d, r in results.items())
            + f" -> using {best}")
        if best == "cpu" and keep_cpu is not None:
            _MODEL, _MODEL_DEVICE = keep_cpu, "cpu"
        return best


def _pick_device(torch) -> str:
    pref = _saved_device_pref()
    if pref == "cpu" or (pref == "cuda" and torch.cuda.is_available()):
        return pref
    if pref == "mps" and getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
        return "mps"
    # Apple Silicon Macs have no CUDA, but a standard `pip install torch`
    # does include MPS (Metal) support -- worth trying for real speedup,
    # with a CPU fallback if XTTS hits an op MPS doesn't implement.
    if getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
        return "mps"
    if torch.cuda.is_available():
        return "cuda"
    return "cpu"


def _load_model(device: str | None = None):
    global _MODEL, _MODEL_DEVICE

    # On first-ever use, coqui-tts downloads the XTTS v2 model and stops to
    # ask you to accept its non-commercial license (CPML) interactively --
    # it literally calls input() and waits. That's fine at a terminal, but
    # this runs inside a background thread started from the web server with
    # no terminal attached, so that input() call would just hang forever
    # with no visible prompt, looking like the app froze. Dubstitute is
    # personal-use-only already (see README), which is exactly what the
    # CPML covers, so this sets the one environment variable coqui-tts
    # itself checks to accept that agreement on your behalf and skip the
    # prompt: https://coqui.ai/cpml has the full text if you want to read
    # it yourself. This never touches anything commercial-use related.
    os.environ.setdefault("COQUI_TOS_AGREED", "1")
    # let the few operations the Apple GPU lacks run on the CPU instead of failing
    os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")

    import torch
    from TTS.api import TTS

    with _MODEL_LOCK:
        if device is None:
            if _MODEL is not None:
                return _MODEL
            device = "cpu" if _FORCE_CPU[0] else _pick_device(torch)
        if _MODEL is not None and _MODEL_DEVICE == device:
            return _MODEL

        model = TTS(_MODEL_NAME).to(device)
        _MODEL = model
        _MODEL_DEVICE = device
        return _MODEL


def _synthesize(text: str, out_wav: str, voice: str | None) -> None:
    model = _load_model()
    if voice:
        wav, _, pth = _saved_paths(voice)
        try:
            if not pth.exists():
                prepare_voice(voice)
            # stored embedding: no reference-audio processing per sentence
            model.tts_to_file(text=text, file_path=out_wav, speaker=pth.stem,
                              voice_dir=str(SAVED_VOICES_DIR), language="en")
            return
        except Exception as e:  # noqa: BLE001
            print(f"[voice_clone] stored voice failed ({e}); using the reference clip directly")
        ref = wav
    else:
        ref = REFERENCE_WAV
    model.tts_to_file(text=text, file_path=out_wav, speaker_wav=str(ref), language="en")


def tts_clone(text: str, out_wav: str, voice: str | None = None) -> None:
    """`voice` is a saved voice's id (see save_voice); None means the voice
    currently being built (reference_voice.wav)."""
    if voice and saved_voice_wav(voice) is None:
        voice = None  # deleted since it was picked: fall back to the current one
    if voice is None and not has_reference_voice():
        raise RuntimeError(
            "No cloned voice set up yet -- record your voice or add a song first "
            "(see 'Your cloned voice' in Voice & transcription settings)."
        )
    global _MODEL, _MODEL_DEVICE
    try:
        _synthesize(text, out_wav, voice)
    except Exception as e:
        if _MODEL_DEVICE not in (None, "cpu"):
            # MPS (or occasionally CUDA) can choke on a specific op XTTS
            # needs -- fall back to the slower but reliable CPU path for
            # the rest of this run rather than failing the whole dub.
            _MODEL, _MODEL_DEVICE = None, None
            try:
                _load_model(device="cpu")
                _FORCE_CPU[0] = True
                _synthesize(text, out_wav, voice)
                return
            except Exception as e2:
                raise RuntimeError(f"Cloned-voice synthesis failed: {e2}") from e2
        raise RuntimeError(f"Cloned-voice synthesis failed: {e}") from e
