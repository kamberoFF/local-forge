from verification.measure_citations import score_citations


def test_citation_evaluation_distinguishes_the_wrong_occurrence_on_the_right_page():
    expected = {"document_id": "fixture", "page_number": 2, "start": 36, "end": 52}
    first = {
        "chunk_id": "same-page-chunk",
        "document_id": "fixture",
        "page_number": 2,
        "start_offset": 0,
        "end_offset": 54,
        "highlight_start_offset": 4,
        "highlight_end_offset": 20,
    }
    exact = {
        **first,
        "highlight_start_offset": 36,
        "highlight_end_offset": 52,
    }
    fallback = {
        key: value for key, value in first.items() if not key.startswith("highlight_")
    }

    assert score_citations(expected, [first]) == {
        "streamed_citation_hits": 1,
        "highlight_coverage_hits": 0,
        "exact_highlight_hits": 0,
        "full_chunk_fallbacks": 0,
        "wrong_line_highlights": 1,
    }
    assert score_citations(expected, [exact, exact]) == {
        "streamed_citation_hits": 1,
        "highlight_coverage_hits": 1,
        "exact_highlight_hits": 1,
        "full_chunk_fallbacks": 0,
        "wrong_line_highlights": 0,
    }
    assert score_citations(expected, [fallback]) == {
        "streamed_citation_hits": 1,
        "highlight_coverage_hits": 1,
        "exact_highlight_hits": 0,
        "full_chunk_fallbacks": 1,
        "wrong_line_highlights": 0,
    }
