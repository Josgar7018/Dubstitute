from captions import parse_captions, dedupe_rolling_captions, clamp_overlaps, parse_caption_file, Segment

SAMPLE_VTT = """WEBVTT
Kind: captions
Language: en

00:00:00.080 --> 00:00:02.500 align:start position:0%
so today we are going to <00:00:00.500><c> talk</c><00:00:01.000><c> about</c>
kubernetes<00:00:02.000><c> networking</c>

00:00:02.500 --> 00:00:04.960 align:start position:0%
so today we are going to talk about
kubernetes networking and how it works

00:00:04.960 --> 00:00:07.200 align:start position:0%
and how it works with pods and services

00:00:08.000 --> 00:00:10.000 align:start position:0%
let's get started
"""

SAMPLE_SRT = """1
00:00:01,000 --> 00:00:03,200
Hello and welcome to this video.

2
00:00:03,500 --> 00:00:06,000
Today we will cover Docker basics.
"""


def test_vtt_basic_parse():
    segs = parse_captions(SAMPLE_VTT)
    assert len(segs) == 4, segs
    assert segs[0].start == 0.08
    assert segs[0].end == 2.5
    assert "talk" in segs[0].text
    assert "<c>" not in segs[0].text
    assert "00:00" not in segs[0].text  # inline timing tags stripped
    print("VTT parse OK:", segs)


def test_rolling_dedupe():
    segs = parse_captions(SAMPLE_VTT)
    merged = dedupe_rolling_captions(segs)
    # The first two cues are a rolling pair (2nd contains 1st) -> merge to one
    assert len(merged) == 3, merged
    assert merged[0].start == 0.08
    assert merged[0].end == 4.96
    assert merged[0].text.startswith("so today we are going to talk about")
    print("Rolling dedupe OK:", merged)


def test_srt_parse():
    segs = parse_captions(SAMPLE_SRT)
    assert len(segs) == 2
    assert segs[0].start == 1.0
    assert segs[0].end == 3.2
    assert segs[1].text == "Today we will cover Docker basics."
    print("SRT parse OK:", segs)


def test_clamp_overlaps_trims_overlapping_cues():
    # Real (especially auto-generated) YouTube captions often have
    # consecutive cues whose windows genuinely overlap by a beat -- not a
    # rolling/growing duplicate (different text entirely), just imprecise
    # timing. Left alone, both segments' TTS audio would play at once.
    segs = [
        Segment(0.0, 3.0, "first sentence here"),
        Segment(2.5, 5.0, "second sentence, different words"),
        Segment(4.8, 7.0, "third one"),
    ]
    fixed = clamp_overlaps(segs)
    assert len(fixed) == 3, fixed
    assert fixed[0].end == 2.5, fixed  # trimmed to the next cue's start
    assert fixed[1].end == 4.8, fixed
    assert fixed[2].end == 7.0, fixed  # last one untouched, nothing after it
    # no two consecutive segments overlap anymore
    for a, b in zip(fixed, fixed[1:]):
        assert a.end <= b.start, (a, b)
    print("clamp_overlaps trims overlapping cues without touching timing "
          "that was already fine OK:", fixed)


def test_clamp_overlaps_drops_fully_swallowed_cue():
    # A cue that starts at or after the next one -- fully swallowed, e.g.
    # duplicate/near-simultaneous timestamps -- should be dropped rather
    # than kept with ~zero duration (which would still queue TTS work for
    # audio nobody would ever hear).
    segs = [
        Segment(0.0, 5.0, "long one"),
        Segment(1.0, 1.02, "swallowed sliver"),
        Segment(5.0, 8.0, "after"),
    ]
    fixed = clamp_overlaps(segs)
    assert len(fixed) == 2, fixed
    assert [s.text for s in fixed] == ["long one", "after"]
    print("clamp_overlaps drops cues fully swallowed by overlap trimming OK")


def test_full_file_roundtrip(tmp_path="/tmp/sample.vtt"):
    with open(tmp_path, "w") as f:
        f.write(SAMPLE_VTT)
    segs = parse_caption_file(tmp_path)
    assert len(segs) == 3
    total_span = segs[-1].end - segs[0].start
    assert total_span > 9
    print("File roundtrip OK:", segs)


if __name__ == "__main__":
    test_vtt_basic_parse()
    test_rolling_dedupe()
    test_srt_parse()
    test_clamp_overlaps_trims_overlapping_cues()
    test_clamp_overlaps_drops_fully_swallowed_cue()
    test_full_file_roundtrip()
    print("\nALL CAPTION PARSER TESTS PASSED")
