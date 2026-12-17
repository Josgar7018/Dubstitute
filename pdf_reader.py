#!/usr/bin/env python3
"""
pdf_reader.py -- Dubstitute's "read a PDF aloud" feature: pull the text out
of a PDF, split it into speakable chunks, and narrate it with any of the
same TTS voices the video dubber uses (Piper, OpenAI, ElevenLabs, or your
own cloned voice -- see redub.TTS_BACKENDS), producing one audio file.

Usage (command line):
    python3 pdf_reader.py my_doc.pdf -o my_doc.m4a
    python3 pdf_reader.py my_doc.pdf --tts clone --pages 3-7
    python3 pdf_reader.py my_doc.pdf --tts openai --voice nova

The web app (app.py) uses the same functions for its "Read a PDF" tab.

Text extraction uses the `pypdf` package (pure Python, small, installed by
setup.sh). Scanned PDFs that are just images of pages have no text layer to
extract -- those come back empty, and this says so instead of producing a
silent file (OCR isn't attempted).
"""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

from audio_assembly import probe_duration

# Max characters per TTS call, per backend. Smaller chunks mean smoother
# progress updates and a finer-grained "now reading" highlight in the UI,
# but more calls. XTTS (the cloned voice) gets noticeably worse -- and
# warns -- past ~250 characters per call for English, so it gets the
# smallest chunks; Piper/OpenAI/ElevenLabs handle longer passages fine.
CHUNK_CHARS = {"clone": 240}
DEFAULT_CHUNK_CHARS = 400

# Short silence between chunks so sentences/paragraphs don't run together.
GAP_SECONDS = 0.35

OUTPUT_SAMPLE_RATE = 24000


def is_available() -> bool:
    try:
        import pypdf  # noqa: F401
        return True
    except ImportError:
        return False


# --------------------------------------------------------------------------
# Extraction
# --------------------------------------------------------------------------

def page_count(pdf_path: str) -> int:
    from pypdf import PdfReader
    return len(PdfReader(pdf_path).pages)


def extract_pages(pdf_path: str, skip_clutter: bool = True) -> list[str]:
    """Return the cleaned-up text of every page, in order (one string per
    page, possibly empty for image-only pages). Headings get their own
    paragraph; with skip_clutter, textbook labels, photo credits, figure
    captions and table fragments are dropped (see structure_lines)."""
    from pypdf import PdfReader

    reader = PdfReader(pdf_path)
    if reader.is_encrypted:
        try:
            reader.decrypt("")  # many "protected" PDFs just have an empty user password
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(
                "This PDF is password-protected -- unlock it (e.g. Preview > "
                "Export as PDF) and try again."
            ) from e
    pages = []
    for page in reader.pages:
        try:
            raw = page.extract_text() or ""
        except Exception:  # noqa: BLE001 -- one malformed page shouldn't sink the whole document
            raw = ""
        pages.append(clean_text(structure_lines(strip_print_artifacts(raw), skip_clutter)))
    return pages


# Lines a browser adds when a web page is "printed" to PDF (e.g. an online
# textbook's reading mode): the date/time + page title header, "Page 2 of
# 30" + URL footer, bare page counters, and lone URLs. Read aloud on every
# single page, they get old fast.
_PRINT_ARTIFACT_LINES = [
    re.compile(r"^\d{1,2}/\d{1,2}/\d{2,4},\s*\d{1,2}:\d{2}\s*[AP]M.*$", re.I),
    re.compile(r"^Page \d+ of \d+(?!\d).*$"),
    re.compile(r"^Page \d+$"),
    re.compile(r"^\d+ of \d+$"),
    re.compile(r"^(https?://|about:)\S*$"),
]


def strip_print_artifacts(raw: str) -> str:
    raw = unicodedata.normalize("NFKC", raw)  # "ﬁ" ligatures -> "fi", odd spaces -> spaces
    keep = []
    for line in raw.splitlines():
        stripped = line.strip()
        if any(p.match(stripped) for p in _PRINT_ARTIFACT_LINES):
            continue
        keep.append(line)
    return "\n".join(keep)


# --------------------------------------------------------------------------
# Headings + textbook clutter
# --------------------------------------------------------------------------

_SMALL_WORDS = {"a", "an", "and", "as", "at", "but", "by", "for", "from", "in", "into", "of",
                "on", "or", "the", "to", "vs", "versus", "with", "&"}

# Labels/boilerplate an online textbook sprinkles through the text, which
# just interrupt the flow when read aloud. Only removed with skip_clutter.
_CLUTTER_LINES = [
    re.compile(r"^(To Questions|Exit Assignment|Study Alert|KEY TERMS|LOOKING Back|"
               r"RECAP\s*/\s*EVALUATE\s*/?\s*(RETHINK)?|RECAP|EVALUATE|RETHINK|"
               r"LEARNING OUTCOMES?|QUESTIONS TO CONSIDER|▶\s*Answer|Answer)$", re.I),
    re.compile(r"©|All Rights Reserved|Privacy Center|Terms of Use", re.I),
    # photo credits, e.g. "JohnnyGreig/E+/Getty Images", "g-stockstudio/Shutterstock"
    re.compile(r"(Getty Images|Shutterstock|Newscom|AP Images|fotostock|iStock|Alamy|"
               r"Science Source|Corbis|/Images|Images/)", re.I),
    re.compile(r"^Source:", re.I),
    # short credit-like lines with a slash between names: "Brett Coomer/Pool Houston"
    re.compile(r"^(?=(?:\S+\s*){1,5}$).*[A-Za-z]/[A-Z]"),
]
_LO_PREFIX = re.compile(r"^LO\s*\d+-\d+\s*")
_FIGURE_START = re.compile(r"^(FIGURE|Figure|TABLE|Table)\s+\d+\b")


def _words(line: str) -> list[str]:
    return re.findall(r"[^\W_][\w'’\-]*", line)


def looks_like_heading(line: str) -> bool:
    """A short line with every significant word capitalized (or in ALL
    CAPS) and no sentence punctuation at the end -- a section heading like
    "Defining Abnormality" or "MEDICAL PERSPECTIVE"."""
    s = line.strip().rstrip(".")
    if not s or len(s) > 75 or s.endswith((",", ";", ":", "?", "!", "-", "—")):
        return False
    # citations "(Smith, 2019)", list items "1. Amok", credits "A/B",
    # several short sentences "Crazy. Nuts. Mental.", table rows "Sibling 50 9"
    if re.search(r"[()\[\];/]|\b(19|20)\d\d\b|\.\s|^\d+[.)]", s):
        return False
    words = _words(s)
    if sum(w.isdigit() for w in words) > 1:
        return False
    if not words or len(words) > 10:
        return False
    if not any(c.isalpha() for c in s):
        return False
    for i, w in enumerate(words):
        if i > 0 and w.lower() in _SMALL_WORDS:
            continue
        if not (w[0].isupper() or w[0].isdigit()):
            return False
    return True


def _speakable_heading(line: str) -> str:
    """ALL-CAPS headings -> Title Case (some voices spell out capitals),
    leaving acronyms/codes like "DSM-5-TR" alone; end with a period so the
    voice pauses after it."""
    s = line.strip().rstrip(".")
    letters = [c for c in s if c.isalpha()]
    if letters and all(c.isupper() for c in letters) and len(letters) > 4:
        out = []
        for i, w in enumerate(s.split(" ")):
            if any(ch.isdigit() for ch in w) or len(w) <= 3 and w.isalpha() and w not in ("THE", "AND", "FOR", "OF", "IN", "TO", "A", "AN", "ON", "OR", "AT", "BY"):
                out.append(w)
            elif i > 0 and w.lower() in _SMALL_WORDS:
                out.append(w.lower())
            else:
                out.append(w.capitalize())
        s = " ".join(out)
    return s + "."


def structure_lines(raw: str, skip_clutter: bool = True) -> str:
    """Line-level pass before paragraphs are joined: put headings on their
    own paragraph (so they become chapter markers and get a pause), and,
    with skip_clutter, drop textbook labels, photo credits, figure/table
    captions, and the fragments of tables/figure labels (runs of very short
    lines)."""
    lines = [l.strip() for l in raw.split("\n")]
    out: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if not line:
            out.append("")
            i += 1
            continue
        if skip_clutter:
            if any(p.search(line) for p in _CLUTTER_LINES):
                i += 1
                continue
            if _FIGURE_START.match(line):
                # caption: skip until the line that ends its first sentence
                j = i
                while j < n and j - i < 6 and not lines[j].rstrip().endswith((".", "?", "!")):
                    j += 1
                i = j + 1
                continue
            # table/figure fragments: 3+ consecutive tiny lines
            j = i
            while j < n and lines[j] and len(_words(lines[j])) <= 3 and not lines[j].endswith((".", "?", "!")):
                j += 1
            if j - i >= 3:
                i = j
                continue
            line = _LO_PREFIX.sub("", line)
            if not line:
                i += 1
                continue
        if looks_like_heading(line):
            # join a heading wrapped onto two lines ("Normal Versus Abnormal:
            # Making" / "the Distinction") -- next line short, no end punctuation
            heading = line
            while i + 1 < n and lines[i + 1] and len(lines[i + 1]) < 50 and \
                    not (skip_clutter and any(p.search(lines[i + 1]) for p in _CLUTTER_LINES)) and \
                    not lines[i + 1].endswith((".", "?", "!", ",")) and \
                    (looks_like_heading(lines[i + 1]) or heading.endswith((":", "-")) or lines[i + 1][0].islower()) \
                    and len(_words(heading + " " + lines[i + 1])) <= 12:
                heading = heading.rstrip("-") + ("" if heading.endswith("-") else " ") + lines[i + 1]
                i += 1
            out.extend(["", _speakable_heading(heading), ""])
        else:
            out.append(line)
        i += 1
    return "\n".join(out)


def is_heading_chunk(chunk: str) -> bool:
    return looks_like_heading(chunk)


def build_chapters(timeline: list[dict], total_duration: float,
                   fallback_every: float = 300.0) -> list[dict]:
    """Chapters for the audio file: one per heading passage. If the text
    had no headings, one every ~5 minutes ("Part 1", "Part 2", ...)."""
    chapters = [{"start": seg["start"], "title": seg["text"].rstrip(".")}
                for seg in timeline if seg.get("heading")]
    if not chapters or chapters[0]["start"] > 1.0:
        if chapters:
            chapters.insert(0, {"start": 0.0, "title": "Introduction"})
    if not chapters:
        t, k = 0.0, 1
        while t < total_duration:
            chapters.append({"start": t, "title": f"Part {k}"})
            t += fallback_every
            k += 1
    # merge chapters that start almost together (back-to-back headings)
    merged = []
    for c in chapters:
        if merged and c["start"] - merged[-1]["start"] < 2.0:
            merged[-1]["title"] += " — " + c["title"]
        else:
            merged.append(dict(c))
    for a, b in zip(merged, merged[1:] + [None]):
        a["end"] = b["start"] if b else total_duration
    return [c for c in merged if c["end"] > c["start"]]


def write_chapters(audio_path: str, chapters: list[dict], title: str | None = None) -> None:
    """Embed chapter markers (and a title) into an .m4a in place -- Apple
    Podcasts/Books, VLC and most audiobook players show them as sections
    you can skip between."""
    def esc(v: str) -> str:
        return re.sub(r"([=;#\\\n])", r"\\\1", v)
    meta = [";FFMETADATA1"]
    if title:
        meta.append(f"title={esc(title)}")
    for c in chapters:
        meta += ["[CHAPTER]", "TIMEBASE=1/1000",
                 f"START={int(c['start'] * 1000)}", f"END={int(c['end'] * 1000)}",
                 f"title={esc(c['title'][:120])}"]
    src = Path(audio_path)
    meta_file = src.with_suffix(".chapters.txt")
    tmp = src.with_name(src.stem + ".tmp" + src.suffix)
    meta_file.write_text("\n".join(meta) + "\n", encoding="utf-8")
    try:
        r = subprocess.run(["ffmpeg", "-y", "-i", str(src), "-i", str(meta_file),
                            "-map", "0:a", "-map_metadata", "1", "-map_chapters", "1",
                            "-c", "copy", "-movflags", "+faststart", str(tmp)],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(r.stderr.strip().splitlines()[-1] if r.stderr.strip() else "ffmpeg failed")
        tmp.replace(src)
    finally:
        meta_file.unlink(missing_ok=True)
        tmp.unlink(missing_ok=True)


def atempo_filter(factor: float) -> str:
    """ffmpeg filter for a pitch-preserving speed change (any 0.25x-4x),
    chaining atempo steps so it works on older ffmpeg builds too."""
    steps = []
    f = factor
    while f > 2.0 + 1e-9:
        steps.append(2.0)
        f /= 2.0
    while f < 0.5 - 1e-9:
        steps.append(0.5)
        f /= 0.5
    steps.append(f)
    return ",".join(f"atempo={x:.6g}" for x in steps)


def render_at_speed(src: str, dest: str, factor: float, timeline: list[dict],
                    title: str | None = None) -> None:
    """Make a copy of a finished reading at another speed (pitch kept),
    with the chapter markers moved to match. The original file is never
    changed, so any speed can be tried and downloaded again later."""
    tmp = Path(dest).with_name(Path(dest).stem + ".part" + Path(dest).suffix)
    r = subprocess.run(["ffmpeg", "-y", "-i", src, "-map", "0:a", "-af", atempo_filter(factor),
                        "-c:a", "aac", "-b:a", "96k", str(tmp)], capture_output=True, text=True)
    if r.returncode != 0:
        tmp.unlink(missing_ok=True)
        tail = (r.stderr or "").strip().splitlines()[-1:] or ["ffmpeg failed"]
        raise RuntimeError(f"Couldn't make the {factor:g}x copy: {tail[0]}")
    try:
        total = probe_duration(str(tmp))
        chapters = build_chapters(timeline, total * factor)
        for c in chapters:
            c["start"] = c["start"] / factor
            c["end"] = min(total, c["end"] / factor)
        write_chapters(str(tmp), [c for c in chapters if c["end"] > c["start"]], title=title)
    except Exception:  # noqa: BLE001 -- chapters are a nice-to-have
        pass
    tmp.replace(dest)


def clean_text(raw: str) -> str:
    """Turn PDF-extracted text (hard line breaks at every visual line,
    words hyphenated across lines, stray whitespace) into flowing
    paragraphs that read naturally aloud."""
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("­", "")              # soft hyphens
    text = re.sub(r"[ \t\f\v]", " ", text)     # odd whitespace -> space
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)    # re-join words hyphenated across lines
    text = re.sub(r"[ ]*\n[ ]*", "\n", text)
    # A blank line (or more) is a paragraph break; a single newline is just
    # the PDF's visual line wrap, so join it with a space.
    paragraphs = re.split(r"\n{2,}", text)
    paragraphs = [re.sub(r"\n", " ", p) for p in paragraphs]
    paragraphs = [re.sub(r" {2,}", " ", p).strip() for p in paragraphs]
    return "\n\n".join(p for p in paragraphs if p)


def parse_page_range(spec: str | None, total: int) -> tuple[int, int]:
    """'3-7' -> (3, 7), '5' -> (5, 5), None/'' -> (1, total). 1-based,
    inclusive, clamped to the document."""
    if not spec or not spec.strip():
        return 1, total
    m = re.fullmatch(r"\s*(\d+)\s*(?:-\s*(\d+)\s*)?", spec)
    if not m:
        raise ValueError(f"Couldn't understand page range '{spec}' -- use e.g. 3-7 or 5.")
    first = int(m.group(1))
    last = int(m.group(2)) if m.group(2) else first
    first, last = max(1, first), min(total, last)
    if first > last:
        raise ValueError(f"Page range '{spec}' is outside this PDF's 1-{total} pages.")
    return first, last


# --------------------------------------------------------------------------
# Chunking
# --------------------------------------------------------------------------

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?…])[\"')\]]*\s+")


def split_into_chunks(text: str, max_chars: int = DEFAULT_CHUNK_CHARS) -> list[str]:
    """Split text into chunks of at most ~max_chars, breaking at sentence
    boundaries where possible (never mid-word), and never merging across
    paragraphs so each chunk is a natural thing to read in one breath."""
    chunks: list[str] = []
    for para in re.split(r"\n{2,}", text):
        para = para.strip()
        if not para:
            continue
        current = ""
        for sentence in _SENTENCE_SPLIT.split(para):
            sentence = sentence.strip()
            if not sentence:
                continue
            # A single very long "sentence" (tables, run-on lists): break it
            # at word boundaries.
            pieces = [sentence] if len(sentence) <= max_chars else _wrap_words(sentence, max_chars)
            for piece in pieces:
                if not current:
                    current = piece
                elif len(current) + 1 + len(piece) <= max_chars:
                    current += " " + piece
                else:
                    chunks.append(current)
                    current = piece
        if current:
            chunks.append(current)
    # Drop chunks with no words in them (lone page numbers, bullets, rules).
    return [c for c in chunks if re.search(r"[^\W\d_]", c)]


def _wrap_words(text: str, max_chars: int) -> list[str]:
    out, current = [], ""
    for word in text.split():
        if current and len(current) + 1 + len(word) > max_chars:
            out.append(current)
            current = word
        else:
            current = f"{current} {word}" if current else word
    if current:
        out.append(current)
    return out


def chunk_size_for(tts_backend: str) -> int:
    return CHUNK_CHARS.get(tts_backend, DEFAULT_CHUNK_CHARS)


# --------------------------------------------------------------------------
# Narration
# --------------------------------------------------------------------------

def _fmt_duration(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    if seconds < 60:
        return f"{seconds}s"
    minutes, secs = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {secs:02d}s" if secs else f"{minutes}m"
    hours, mins = divmod(minutes, 60)
    return f"{hours}h {mins:02d}m"


def narrate_text(text: str, output: str, tts_backend: str, voice: str | None,
                 on_progress=None, speed: float = 1.0,
                 keep_workdir: bool = False, on_chunks=None,
                 on_chunk=None, cache_dir: str | None = None) -> list[dict]:
    """Synthesize `text` with the chosen TTS backend into one audio file at
    `output` (.m4a/.mp3/.wav -- ffmpeg picks the codec from the extension).

    Returns the list of chunks with their start/end times in the output
    audio ([{"start", "end", "text"}, ...]) so a player can show which
    passage is being read.

    `on_progress` gets the same style of status lines redub.run() emits
    ("Step N/M: ..." and "  x/y segments done (~eta remaining)"), so the
    web app's existing progress parsing works unchanged.

    Live-listening hooks (optional): `on_chunks(list_of_texts)` once the
    text is split, then `on_chunk(index, wav_path, duration)` as each
    passage finishes (wav at normal speed, in a temp folder deleted when
    this returns -- copy it to keep it).

    `cache_dir` (optional): keep each finished passage there, and reuse the
    ones already in it, so a reading interrupted by a restart picks up at
    the passage where it stopped instead of starting over. The caller
    deletes it once the reading is done.
    """
    from redub import TTS_BACKENDS  # imported here so this module stays importable on its own

    def emit(msg: str) -> None:
        print(msg)
        if on_progress:
            on_progress(msg)

    if tts_backend not in TTS_BACKENDS:
        raise ValueError(f"Unknown TTS backend '{tts_backend}'.")
    chunks = split_into_chunks(text, chunk_size_for(tts_backend))
    if not chunks:
        raise RuntimeError(
            "There's no readable text to narrate. If this is a scanned PDF "
            "(pictures of pages rather than real text), it has no text layer "
            "to read -- run it through OCR first (e.g. open it in Preview and "
            "use Live Text, or an online OCR tool) and try again."
        )

    total_steps = 3
    tts_fn = TTS_BACKENDS[tts_backend]
    if on_chunks:
        on_chunks(list(chunks))
    workdir = Path(tempfile.mkdtemp(prefix="pdfread_"))
    try:
        emit(f"Step 1/{total_steps}: preparing {len(chunks)} passages "
             f"({len(text.split())} words)...")
        gap_wav = workdir / "gap.wav"
        subprocess.run(
            ["ffmpeg", "-y", "-f", "lavfi", "-i",
             f"anullsrc=r={OUTPUT_SAMPLE_RATE}:cl=mono", "-t", str(GAP_SECONDS), str(gap_wav)],
            check=True, capture_output=True,
        )

        emit(f"Step 2/{total_steps}: synthesizing speech for {len(chunks)} segments "
             f"with '{tts_backend}'...")
        clip_paths: list[Path] = []
        timeline: list[dict] = []
        cursor = 0.0
        synth_start = time.monotonic()
        report_every = max(1, len(chunks) // 30)
        clip_dir = Path(cache_dir) if cache_dir else workdir
        clip_dir.mkdir(parents=True, exist_ok=True)
        reused = 0
        told_reused = False
        for i, chunk in enumerate(chunks):
            raw = workdir / f"{i:05d}_raw.wav"
            norm = clip_dir / f"{i:05d}.wav"
            key_file = clip_dir / f"{i:05d}.key"
            key = hashlib.sha1(f"{tts_backend}\n{voice}\n{chunk}".encode("utf-8")).hexdigest()
            dur = None
            if cache_dir and norm.exists() and key_file.exists():
                try:
                    if key_file.read_text().strip() == key:
                        dur = probe_duration(str(norm))
                        reused += 1
                except Exception:  # noqa: BLE001 -- damaged leftover: just make it again
                    dur = None
            if dur is None:
                key_file.unlink(missing_ok=True)
                tts_fn(chunk, str(raw), voice)
                # Normalize every clip to one sample rate/channel layout so they
                # can be concatenated losslessly regardless of which backend
                # (each has its own native rate) produced them.
                tmp_norm = clip_dir / f"{i:05d}.tmp.wav"
                subprocess.run(
                    ["ffmpeg", "-y", "-i", str(raw), "-ar", str(OUTPUT_SAMPLE_RATE),
                     "-ac", "1", "-c:a", "pcm_s16le", str(tmp_norm)],
                    check=True, capture_output=True,
                )
                tmp_norm.replace(norm)
                raw.unlink(missing_ok=True)
                if cache_dir:
                    key_file.write_text(key)
                dur = probe_duration(str(norm))
            if reused and not told_reused and (i + 1 == len(chunks) or i + 1 > reused):
                told_reused = True
                emit(f"Picked up where it stopped: {reused} passage(s) were already read.")
            timeline.append({"start": round(cursor, 3), "end": round(cursor + dur, 3), "text": chunk,
                             "heading": is_heading_chunk(chunk)})
            cursor += dur + GAP_SECONDS
            clip_paths.append(norm)
            if on_chunk:
                try:
                    on_chunk(i, str(norm), dur)
                except Exception:  # noqa: BLE001 -- live listening only, never break the reading
                    pass

            done = i + 1
            if done % report_every == 0 or done == len(chunks) or done == 1:
                remaining = len(chunks) - done
                eta = ""
                if remaining and done - reused > 1:
                    per = (time.monotonic() - synth_start) / (done - reused)
                    eta = f" (~{_fmt_duration(per * remaining)} remaining)"
                emit(f"  {done}/{len(chunks)} segments done{eta}")

        emit(f"Step 3/{total_steps}: joining everything into one audio file...")
        list_file = workdir / "concat.txt"
        with open(list_file, "w") as f:
            for j, clip in enumerate(clip_paths):
                f.write(f"file '{clip.as_posix()}'\n")
                if j != len(clip_paths) - 1:
                    f.write(f"file '{gap_wav.as_posix()}'\n")
        cmd = ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(list_file)]
        if abs(speed - 1.0) > 1e-3:
            cmd += ["-af", f"atempo={max(0.5, min(2.0, speed))}"]
        out_ext = Path(output).suffix.lower()
        if out_ext in (".m4a", ".mp4", ".aac"):
            cmd += ["-c:a", "aac", "-b:a", "96k"]
        elif out_ext == ".mp3":
            cmd += ["-c:a", "libmp3lame", "-b:a", "96k"]
        cmd.append(str(output))
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            tail = "\n".join((result.stderr or "").strip().splitlines()[-5:])
            raise RuntimeError(f"Couldn't join the narration into one file. ffmpeg said: {tail}")
        if abs(speed - 1.0) > 1e-3:
            factor = max(0.5, min(2.0, speed))
            for seg in timeline:
                seg["start"] = round(seg["start"] / factor, 3)
                seg["end"] = round(seg["end"] / factor, 3)
        emit(f"Done -- {_fmt_duration(probe_duration(str(output)))} of audio written.")
        return timeline
    finally:
        if keep_workdir:
            emit(f"(intermediate files kept in {workdir})")
        else:
            shutil.rmtree(workdir, ignore_errors=True)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main() -> None:
    from redub import TTS_BACKENDS

    ap = argparse.ArgumentParser(description="Read a PDF aloud with a TTS voice.")
    ap.add_argument("pdf", help="path to the PDF")
    ap.add_argument("-o", "--output", default=None,
                    help="output audio file (.m4a, .mp3 or .wav; default: <pdf name>.m4a)")
    ap.add_argument("--tts", choices=sorted(TTS_BACKENDS), default="piper",
                    help="TTS backend (default: piper, free & offline)")
    ap.add_argument("--voice", default=None, help="voice id for the chosen backend")
    ap.add_argument("--pages", default=None, help="page range to read, e.g. 3-7 (default: all)")
    ap.add_argument("--keep-workdir", action="store_true")
    args = ap.parse_args()

    if not is_available():
        sys.exit("The 'pypdf' package isn't installed -- run ./setup.sh (or `pip install pypdf`).")
    pages = extract_pages(args.pdf)
    first, last = parse_page_range(args.pages, len(pages))
    text = "\n\n".join(p for p in pages[first - 1:last] if p)
    output = args.output or str(Path(args.pdf).with_suffix(".m4a"))
    narrate_text(text, output, args.tts, args.voice, keep_workdir=args.keep_workdir)


if __name__ == "__main__":
    main()
