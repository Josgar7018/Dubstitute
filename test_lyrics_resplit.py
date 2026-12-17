from lyrics_resplit import resplit_text_to_segments


def make_segments(*spans):
    return [{"start": s, "end": e, "text": f"placeholder {i}", "confidence": 20.0}
            for i, (s, e) in enumerate(spans)]


def test_even_segments_get_roughly_even_word_shares():
    # Four equal-length segments, a lyrics block with a clean multiple of
    # 4 words -- should split into four equal four-word chunks in order.
    segments = make_segments((0.0, 2.0), (2.0, 4.0), (4.0, 6.0), (6.0, 8.0))
    lyrics = "one two three four five six seven eight nine ten eleven twelve" \
             " thirteen fourteen fifteen sixteen"
    new_segments, fallback = resplit_text_to_segments(segments, lyrics)

    assert fallback == 0
    assert len(new_segments) == 4
    assert new_segments[0]["text"] == "one two three four"
    assert new_segments[1]["text"] == "five six seven eight"
    assert new_segments[2]["text"] == "nine ten eleven twelve"
    assert new_segments[3]["text"] == "thirteen fourteen fifteen sixteen"
    # timestamps are untouched
    for orig, new in zip(segments, new_segments):
        assert new["start"] == orig["start"]
        assert new["end"] == orig["end"]
    # human-provided text is no longer "flagged" for review
    assert all(s["confidence"] == 100.0 for s in new_segments)
    print("even split across equal-duration segments OK:", [s["text"] for s in new_segments])


def test_longer_segments_get_proportionally_more_words():
    # One long segment (8s) and one short one (2s) -- the long one should
    # get roughly 4x the words of the short one.
    segments = make_segments((0.0, 8.0), (8.0, 10.0))
    lyrics = " ".join(f"word{i}" for i in range(1, 11))  # 10 words total
    new_segments, fallback = resplit_text_to_segments(segments, lyrics)

    assert fallback == 0
    long_words = new_segments[0]["text"].split()
    short_words = new_segments[1]["text"].split()
    assert len(long_words) + len(short_words) == 10
    assert len(long_words) == 8, new_segments  # 8s / 10s * 10 words = 8
    assert len(short_words) == 2, new_segments
    # order preserved: the long (first, earlier) segment gets the earlier words
    assert long_words[0] == "word1"
    assert short_words[-1] == "word10"
    print("proportional-by-duration split OK:", long_words, "|", short_words)


def test_all_words_used_exactly_once_in_order():
    segments = make_segments((0.0, 1.3), (1.3, 2.9), (2.9, 3.1), (3.1, 9.0), (9.0, 9.5))
    words = [f"w{i}" for i in range(37)]
    lyrics = " ".join(words)
    new_segments, fallback = resplit_text_to_segments(segments, lyrics)

    reconstructed = " ".join(s["text"] for s in new_segments if s["text"]).split()
    # every word appears exactly once, and in original order
    assert reconstructed == words, (reconstructed, words)
    print(f"all {len(words)} words used exactly once, in order, across "
          f"{len(segments)} segments ({fallback} fell back to original text) OK")


def test_very_short_segment_falls_back_to_original_text_not_blank():
    # A segment so short relative to the overall pace that it can't land
    # even one word -- should keep its original (placeholder) text instead
    # of ending up blank, and get counted in fallback_count.
    segments = make_segments((0.0, 9.9), (9.9, 9.91), (9.91, 10.0))
    lyrics = " ".join(f"word{i}" for i in range(1, 21))  # 20 words, heavily front-loaded
    new_segments, fallback = resplit_text_to_segments(segments, lyrics)

    assert fallback >= 1, "expected at least one segment too short to land a word"
    for seg in new_segments:
        assert seg["text"].strip() != "", "a fallback segment ended up blank instead of keeping original text"
    print(f"very-short segment falls back to original text instead of going "
          f"blank OK ({fallback} fallback(s))")


def test_empty_lyrics_text_raises():
    segments = make_segments((0.0, 2.0))
    try:
        resplit_text_to_segments(segments, "   ")
        raise AssertionError("expected ValueError for empty lyrics text")
    except ValueError as e:
        assert "lyrics" in str(e).lower()
        print("empty lyrics text raises a clear ValueError OK")


def test_no_segments_raises():
    try:
        resplit_text_to_segments([], "some words here")
        raise AssertionError("expected ValueError for empty segments list")
    except ValueError as e:
        assert "segments" in str(e).lower()
        print("empty segments list raises a clear ValueError OK")


def test_original_segments_list_not_mutated():
    segments = make_segments((0.0, 2.0), (2.0, 4.0))
    original_snapshot = [dict(s) for s in segments]
    resplit_text_to_segments(segments, "brand new words here now")
    assert segments == original_snapshot, "input segments list was mutated"
    print("original segments list left untouched (new list/dicts returned) OK")


if __name__ == "__main__":
    test_even_segments_get_roughly_even_word_shares()
    test_longer_segments_get_proportionally_more_words()
    test_all_words_used_exactly_once_in_order()
    test_very_short_segment_falls_back_to_original_text_not_blank()
    test_empty_lyrics_text_raises()
    test_no_segments_raises()
    test_original_segments_list_not_mutated()
    print("\nALL LYRICS RESPLIT TESTS PASSED")
