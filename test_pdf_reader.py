"""
Tests for the "Read a PDF aloud" feature: pdf_reader.py's text extraction,
cleanup and chunking, the narration pipeline (with a fake TTS voice, like
the other tests -- no Piper/OpenAI needed), and app.py's PDF endpoints
driven over real HTTP.

Run from the dubstitute folder with the venv active:
    python3 test_pdf_reader.py

Needs ffmpeg on PATH and the `pypdf` package (installed by setup.sh).
Building the sample PDF uses `reportlab` if it's installed, otherwise a
tiny hand-written PDF.
"""
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import requests

import app as appmod
import pdf_reader
import redub

SR = 22050

# Keep test jobs (and the PDF library file) out of the real web_jobs folder,
# so running the tests never adds entries to your actual PDF library.
_TEST_JOBS_DIR = Path(tempfile.mkdtemp(prefix="dubstitute_test_jobs_"))
appmod.JOBS_DIR = _TEST_JOBS_DIR
appmod.PDF_LIBRARY = _TEST_JOBS_DIR / "pdf_library.json"


def fake_tts(text, out_wav, voice=None):
    duration = max(0.3, len(text) * 0.01)
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi",
         "-i", f"sine=frequency=300:duration={duration}:sample_rate={SR}", out_wav],
        capture_output=True, check=True,
    )


PAGE_TEXTS = [
    ["Chapter one. The quick brown fox jumps over the lazy dog.",
     "This sentence is hyphen-",
     "ated across two lines and should be rejoined."],
    ["Page two has more words. It talks about networking and DNS."],
    ["Page three is the last page. Goodbye!"],
]


def _minimal_pdf(pages: list[list[str]]) -> bytes:
    """A small but valid PDF with one Helvetica text line per entry."""
    objs = []
    kids = []
    font_id = 3
    next_id = 4
    page_objs = []
    for lines in pages:
        stream = "BT /F1 12 Tf 72 720 Td 14 TL " + " ".join(
            "(" + l.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ") Tj T*"
            for l in lines) + " ET"
        content_id, page_id = next_id, next_id + 1
        next_id += 2
        page_objs.append((content_id, f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream"))
        page_objs.append((page_id, f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                                   f"/Contents {content_id} 0 R /Resources << /Font << /F1 {font_id} 0 R >> >> >>"))
        kids.append(page_id)
    objs.append((1, "<< /Type /Catalog /Pages 2 0 R >>"))
    objs.append((2, f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>"))
    objs.append((3, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"))
    objs.extend(page_objs)
    objs.sort()
    out = b"%PDF-1.4\n"
    offsets = {}
    for oid, body in objs:
        offsets[oid] = len(out)
        out += f"{oid} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for oid, _ in objs:
        out += f"{offsets[oid]:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def make_sample_pdf(path: str) -> None:
    Path(path).write_bytes(_minimal_pdf(PAGE_TEXTS))


def test_clean_text_rejoins_lines_and_hyphens():
    raw = "This is a line that\nwraps onto the next.\nA hyphen-\nated word.\n\nNew paragraph   here."
    out = pdf_reader.clean_text(raw)
    assert out == ("This is a line that wraps onto the next. A hyphenated word."
                   "\n\nNew paragraph here."), out
    print("clean_text OK")


def test_strip_print_artifacts():
    raw = ("12/6/26, 7:14\u202fPMModule 37: Normal Versus Abnormal\n"
           "Page 2 of 30about:srcdoc\n"
           "The ﬁrst real line.\n"
           "Page 468\n"
           "72 of 301\n"
           "https://example.com/x\n"
           "See Page 12 for more.")
    out = pdf_reader.strip_print_artifacts(raw)
    assert out == "The first real line.\nSee Page 12 for more.", repr(out)
    print("strip_print_artifacts OK")


def test_narrate_text_speed_is_baked_in():
    redub.TTS_BACKENDS["test"] = fake_tts
    tmp = Path(tempfile.mkdtemp())
    try:
        text = "First sentence here. Second one too.\n\nA new paragraph with words."
        normal = pdf_reader.narrate_text(text, str(tmp / "a.m4a"), "test", None)
        fast = pdf_reader.narrate_text(text, str(tmp / "b.m4a"), "test", None, speed=1.5)
        d_normal = pdf_reader.probe_duration(str(tmp / "a.m4a"))
        d_fast = pdf_reader.probe_duration(str(tmp / "b.m4a"))
        assert abs(d_fast - d_normal / 1.5) < 0.15, (d_normal, d_fast)
        assert abs(fast[1]["start"] - normal[1]["start"] / 1.5) < 0.01
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("narrate_text speed OK")


def test_structure_lines_headings_and_clutter():
    raw = "\n".join([
        "Module 37",
        "Normal Versus Abnormal: Making",
        "the Distinction",
        "LEARNING OUTCOMES",
        "LO 37-1  How can we distinguish normal from abnormal",
        "behavior?",
        "MEDICAL PERSPECTIVE",
        "When viewing abnormal behavior from a medical perspective,",
        "we assume it has a physiological cause (Smith, 2019).",
        "Study Alert",
        "Remember the definitions of abnormality.",
        "(Summers, 2000)",
        "Brett Coomer/Pool Houston",
        "Chronicle/AP Images",
        "Person becomes",
        "housebound",
        "because any",
        "place other than",
        "FIGURE 1 The impact of the coronavirus",
        "on stress levels in adults.",
        "Source: Beck & Emery, 2005.",
        "Back to the text.",
        "© 2026 McGraw Hill. All Rights Reserved.Privacy CenterTerms of Use",
    ])
    out = pdf_reader.clean_text(pdf_reader.structure_lines(raw, skip_clutter=True))
    paras = out.split("\n\n")
    assert paras[0] == "Module 37 Normal Versus Abnormal: Making the Distinction.", paras
    assert "How can we distinguish normal from abnormal behavior?" in out
    assert "Medical Perspective." in paras, paras
    for gone in ("LEARNING OUTCOMES", "Study Alert", "Coomer", "AP Images", "housebound",
                 "FIGURE 1", "coronavirus", "Source:", "McGraw", "LO 37-1"):
        assert gone not in out, (gone, out)
    assert "Remember the definitions of abnormality." in out
    assert out.endswith("Back to the text."), out
    # citations aren't mistaken for headings
    assert not pdf_reader.looks_like_heading("(Summers, 2000)")
    assert not pdf_reader.looks_like_heading("Crazy. Nuts. Mental.")
    # without skip_clutter the labels stay
    kept = pdf_reader.clean_text(pdf_reader.structure_lines(raw, skip_clutter=False))
    assert "Study Alert" in kept and "housebound" in kept
    print("structure_lines OK")


def test_build_chapters():
    tl = [{"start": 0.0, "end": 2, "text": "Module 37.", "heading": True},
          {"start": 2.3, "end": 9, "text": "Intro text.", "heading": False},
          {"start": 9.3, "end": 10, "text": "Defining Abnormality.", "heading": True},
          {"start": 10.3, "end": 20, "text": "Body.", "heading": False}]
    ch = pdf_reader.build_chapters(tl, 20.0)
    assert [c["title"] for c in ch] == ["Module 37", "Defining Abnormality"], ch
    assert ch[0]["end"] == 9.3 and ch[1]["end"] == 20.0
    none = pdf_reader.build_chapters([{"start": 0, "end": 700, "text": "x", "heading": False}], 700.0)
    assert [c["title"] for c in none] == ["Part 1", "Part 2", "Part 3"], none
    print("build_chapters OK")


def test_split_into_chunks_respects_limit_and_sentences():
    text = ("One. Two two. Three three three. " * 40).strip() + "\n\nSecond paragraph."
    chunks = pdf_reader.split_into_chunks(text, max_chars=100)
    assert all(len(c) <= 100 for c in chunks), [len(c) for c in chunks]
    assert all(c.endswith(".") for c in chunks), chunks
    assert chunks[-1] == "Second paragraph."
    # nothing lost
    assert " ".join(chunks).split() == text.split()
    # a single huge word-run with no punctuation still gets wrapped
    long = "word " * 300
    chunks = pdf_reader.split_into_chunks(long, max_chars=50)
    assert all(len(c) <= 50 for c in chunks)
    # lone page numbers / bullets are dropped
    assert pdf_reader.split_into_chunks("12\n\n•\n\nReal text.") == ["Real text."]
    print("split_into_chunks OK")


def test_parse_page_range():
    assert pdf_reader.parse_page_range(None, 10) == (1, 10)
    assert pdf_reader.parse_page_range("3-7", 10) == (3, 7)
    assert pdf_reader.parse_page_range("5", 10) == (5, 5)
    assert pdf_reader.parse_page_range("8-99", 10) == (8, 10)
    for bad in ("abc", "20-30"):
        try:
            pdf_reader.parse_page_range(bad, 10)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {bad!r}")
    print("parse_page_range OK")


def test_extract_pages():
    tmp = Path(tempfile.mkdtemp())
    try:
        pdf = tmp / "doc.pdf"
        make_sample_pdf(str(pdf))
        pages = pdf_reader.extract_pages(str(pdf))
        assert len(pages) == 3, pages
        assert "quick brown fox" in pages[0]
        assert "hyphenated" in pages[0], pages[0]
        assert "networking" in pages[1]
        assert pages[2].endswith("Goodbye!")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("extract_pages OK")


def test_narrate_text_produces_audio_and_timeline():
    redub.TTS_BACKENDS["test"] = fake_tts
    tmp = Path(tempfile.mkdtemp())
    try:
        out = tmp / "out.m4a"
        text = "First sentence here. Second one too.\n\nA new paragraph with words."
        msgs = []
        timeline = pdf_reader.narrate_text(text, str(out), "test", None, on_progress=msgs.append)
        assert out.exists() and out.stat().st_size > 0
        assert len(timeline) == 2, timeline
        assert timeline[0]["start"] == 0
        assert timeline[1]["start"] > timeline[0]["end"]  # gap between passages
        dur = pdf_reader.probe_duration(str(out))
        assert abs(dur - (timeline[-1]["end"])) < 0.3, (dur, timeline)
        assert any(m.startswith("Step 2/3") for m in msgs), msgs
        assert any("2/2 segments done" in m for m in msgs), msgs
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("narrate_text OK")


def test_narrate_text_rejects_empty():
    redub.TTS_BACKENDS["test"] = fake_tts
    try:
        pdf_reader.narrate_text("  \n\n 3 \n", "/tmp/never.m4a", "test", None)
    except RuntimeError as e:
        assert "no readable text" in str(e)
    else:
        raise AssertionError("expected RuntimeError")
    print("narrate_text empty OK")


def _start_server():
    server = appmod.find_server(0)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def test_app_pdf_flow_end_to_end():
    redub.TTS_BACKENDS["test"] = fake_tts
    server, base = _start_server()
    tmp = Path(tempfile.mkdtemp())
    try:
        pdf = tmp / "doc.pdf"
        make_sample_pdf(str(pdf))

        assert requests.get(f"{base}/api/config").json()["pdf_reading_available"] is True

        job_id = requests.post(f"{base}/api/jobs").json()["job_id"]
        r = requests.put(f"{base}/api/jobs/{job_id}/pdf", data=pdf.read_bytes(),
                         headers={"X-Filename": "My%20Notes%20%E2%80%93%20ch1.pdf"})
        assert r.json()["ok"] is True

        data = requests.post(f"{base}/api/jobs/{job_id}/pdf-extract").json()
        assert data["ok"] and data["page_count"] == 3, data
        text = "\n\n".join(data["pages"][:2])

        r = requests.post(f"{base}/api/jobs/{job_id}/pdf-read",
                          json={"text": text, "tts": "test", "label": "Test voice"})
        assert r.json()["ok"] is True

        deadline = time.time() + 60
        while time.time() < deadline:
            st = requests.get(f"{base}/api/jobs/{job_id}/status").json()
            if st["state"] in ("done", "error"):
                break
            time.sleep(0.2)
        assert st["state"] == "done", st
        assert st["pdf_timeline"] and "quick brown fox" in st["pdf_timeline"][0]["text"]
        assert st["progress"]["total"] == 3
        # listen-while-reading: every passage was made playable as it finished
        pv = st["preview"]
        assert pv["kind"] == "pdf" and pv["ready"] == pv["total"] == len(st["pdf_timeline"]), pv
        assert len(pv["durations"]) == pv["total"] and pv["texts"][0] == st["pdf_timeline"][0]["text"]
        clip = requests.get(f"{base}/api/jobs/{job_id}/preview/clip/0")
        assert clip.status_code == 200 and clip.content[:4] == b"RIFF"
        assert requests.get(f"{base}/api/jobs/{job_id}/preview/clip/{pv['total']}").status_code == 404

        full = requests.get(f"{base}/api/jobs/{job_id}/audio")
        assert full.status_code == 200 and full.headers["Content-Type"] == "audio/mp4"
        assert full.headers["Accept-Ranges"] == "bytes"
        size = len(full.content)

        part = requests.get(f"{base}/api/jobs/{job_id}/audio", headers={"Range": "bytes=10-19"})
        assert part.status_code == 206 and part.content == full.content[10:20]
        assert part.headers["Content-Range"] == f"bytes 10-19/{size}"
        tail = requests.get(f"{base}/api/jobs/{job_id}/audio", headers={"Range": "bytes=-5"})
        assert tail.status_code == 206 and tail.content == full.content[-5:]
        bad = requests.get(f"{base}/api/jobs/{job_id}/audio", headers={"Range": f"bytes={size + 5}-"})
        assert bad.status_code == 416

        # chapter markers were embedded
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_chapters", "-of", "json", "-"],
                               input=full.content, capture_output=True)
        import json as _json
        assert _json.loads(probe.stdout)["chapters"], probe.stdout[:300]
        # saved to the library, and restorable after a restart
        lib = requests.get(f"{base}/api/pdf-library").json()["items"]
        assert any(e["job_id"] == job_id and e["read_with"] == "Test voice" for e in lib), lib
        saved = appmod.JOBS.pop(job_id)
        appmod.restore_pdf_library()
        assert appmod.JOBS[job_id]["audio_path"] == saved["audio_path"]
        assert appmod.JOBS[job_id]["pdf_path"] == saved["pdf_path"]
        m4b = requests.get(f"{base}/api/jobs/{job_id}/audio?download=1&ext=m4b")
        assert m4b.headers["Content-Disposition"].endswith('.m4b"')

        dl = requests.get(f"{base}/api/jobs/{job_id}/audio?download=1")
        assert 'filename="My Notes  ch1.m4a"' in dl.headers["Content-Disposition"], dl.headers

        # re-reading the same job (e.g. a different voice/speed) works too,
        # and live passages are sped up to match the chosen reading speed
        r = requests.post(f"{base}/api/jobs/{job_id}/pdf-read",
                          json={"text": "Just this.", "tts": "test", "speed": 1.5})
        assert r.json()["ok"] is True
        deadline = time.time() + 30
        while time.time() < deadline:
            st = requests.get(f"{base}/api/jobs/{job_id}/status").json()
            if st["state"] in ("done", "error"):
                break
            time.sleep(0.2)
        assert st["state"] == "done" and len(st["pdf_timeline"]) == 1, st
        seg = st["pdf_timeline"][0]
        assert abs(st["preview"]["durations"][0] - (seg["end"] - seg["start"])) < 0.1, st["preview"]
    finally:
        server.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
    print("app PDF flow OK")


def test_app_pdf_errors():
    server, base = _start_server()
    try:
        job_id = requests.post(f"{base}/api/jobs").json()["job_id"]
        r = requests.post(f"{base}/api/jobs/{job_id}/pdf-extract")
        assert r.status_code == 400
        r = requests.put(f"{base}/api/jobs/{job_id}/pdf", data=b"not a pdf at all",
                         headers={"X-Filename": "x.pdf"})
        r = requests.post(f"{base}/api/jobs/{job_id}/pdf-extract")
        assert r.status_code == 400 and "Couldn't read" in r.json()["error"], r.text
        r = requests.post(f"{base}/api/jobs/{job_id}/pdf-read", json={"text": "  "})
        assert r.status_code == 400
        assert requests.get(f"{base}/api/jobs/{job_id}/audio").status_code == 404
    finally:
        server.shutdown()
    print("app PDF error handling OK")


def test_index_has_pdf_tab():
    server, base = _start_server()
    try:
        html = requests.get(f"{base}/").text
        assert 'id="modePdfBtn"' in html and 'id="view-pdf"' in html
    finally:
        server.shutdown()
    print("index PDF tab OK")


if __name__ == "__main__":
    test_clean_text_rejoins_lines_and_hyphens()
    test_strip_print_artifacts()
    test_structure_lines_headings_and_clutter()
    test_build_chapters()
    test_split_into_chunks_respects_limit_and_sentences()
    test_parse_page_range()
    test_extract_pages()
    test_narrate_text_produces_audio_and_timeline()
    test_narrate_text_rejects_empty()
    test_narrate_text_speed_is_baked_in()
    test_app_pdf_flow_end_to_end()
    test_app_pdf_errors()
    test_index_has_pdf_tab()
    print("\nALL PDF READER TESTS PASSED")
