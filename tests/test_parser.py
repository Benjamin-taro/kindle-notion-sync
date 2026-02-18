"""Pytest tests for the My Clippings.txt parser."""

import pytest
from datetime import datetime

from kindle_notion_sync.parser import (
    CLIPPING_LIMIT_MESSAGES,
    ParsedHighlight,
    decode_appended_bytes,
    is_clipping_limit_message,
    parse_clippings,
    parse_clippings_incremental,
    _extract_location_and_date,
    _parse_date_flexible,
)


class TestParseClippings:
    """Test parse_clippings with full blocks."""

    def test_single_block_with_author_and_location(self) -> None:
        content = """The Book Title (Author Name)
- Your Highlight on Location 1234-1236 | Added on Sunday, February 18, 2026
This is the highlight text.
Maybe multiple lines.
=========="""
        result = parse_clippings(content)
        assert len(result) == 1
        h = result[0]
        assert h.book_title == "The Book Title"
        assert h.author == "Author Name"
        assert "1234" in (h.location or "")
        assert h.highlight_text == "This is the highlight text.\nMaybe multiple lines."
        assert h.added_at is not None
        assert h.added_at.year == 2026
        assert h.added_at.month == 2
        assert h.added_at.day == 18

    def test_block_without_author(self) -> None:
        content = """Just a Title
- Your Highlight on Location 42 | Added on Monday, January 1, 2024
Single line highlight.
=========="""
        result = parse_clippings(content)
        assert len(result) == 1
        h = result[0]
        assert h.book_title == "Just a Title"
        assert h.author is None
        assert h.location == "42"
        assert h.highlight_text == "Single line highlight."

    def test_multiple_blocks(self) -> None:
        content = """First Book (Author A)
- Your Highlight on Location 1-2 | Added on Tuesday, March 15, 2025
First highlight.
==========
Second Book (Author B)
- Your Highlight on Location 99 | Added on Wednesday, April 20, 2025
Second highlight.
=========="""
        result = parse_clippings(content)
        assert len(result) == 2
        assert result[0].book_title == "First Book"
        assert result[0].highlight_text == "First highlight."
        assert result[1].book_title == "Second Book"
        assert result[1].highlight_text == "Second highlight."

    def test_preserves_line_breaks_in_highlight(self) -> None:
        content = """Book (Author)
- Your Highlight on Location 10 | Added on Thursday, May 1, 2025
Line one.
Line two.
Line three.
=========="""
        result = parse_clippings(content)
        assert len(result) == 1
        assert result[0].highlight_text == "Line one.\nLine two.\nLine three."

    def test_empty_blocks_ignored(self) -> None:
        content = """==========
Book (Author)
- Your Highlight on Location 1 | Added on Friday, June 1, 2025
Text.
=========="""
        result = parse_clippings(content)
        assert len(result) == 1
        assert result[0].book_title == "Book"

    def test_missing_date_graceful(self) -> None:
        content = """Some Book (Writer)
- Your Highlight on Location 555
The content here.
=========="""
        result = parse_clippings(content)
        assert len(result) == 1
        assert result[0].added_at is None
        assert result[0].location == "555"
        assert result[0].highlight_text == "The content here."

    def test_clipping_limit_detected_as_missing(self) -> None:
        content = """Some Book (Author Name)
- Your Highlight on Location 100-102 | Added on Sunday, February 18, 2026
<このアイテムのクリップの上限に達しました>
=========="""
        result = parse_clippings(content)
        assert len(result) == 1
        h = result[0]
        assert h.book_title == "Some Book"
        assert h.author == "Author Name"
        assert h.is_missing is True
        assert h.highlight_text == "<このアイテムのクリップの上限に達しました>"

    def test_english_clipping_limit_detected(self) -> None:
        content = """Another Book (Writer)
- Your Highlight on Location 50 | Added on Monday, January 1, 2024
<You have reached the clipping limit for this item>
=========="""
        result = parse_clippings(content)
        assert len(result) == 1
        assert result[0].is_missing is True
        assert result[0].highlight_text == "<You have reached the clipping limit for this item>"


class TestClippingLimitMessage:
    """Test clipping-limit message detection."""

    def test_known_messages(self) -> None:
        assert is_clipping_limit_message("<このアイテムのクリップの上限に達しました>") is True
        assert is_clipping_limit_message("  <このアイテムのクリップの上限に達しました>  ") is True
        assert is_clipping_limit_message("<You have reached the clipping limit for this item>") is True

    def test_normal_text_not_missing(self) -> None:
        assert is_clipping_limit_message("Normal highlight text.") is False
        assert is_clipping_limit_message("") is False

    def test_constants_non_empty(self) -> None:
        assert len(CLIPPING_LIMIT_MESSAGES) >= 2


class TestParseClippingsIncremental:
    """Test incremental parsing and partial block handling."""

    def test_appended_content_two_blocks(self) -> None:
        """Only appended content: two complete blocks."""
        content = """First (Author)
- Your Highlight on Location 1 | Added on Monday, January 1, 2024
First text.
==========
Second (Author)
- Your Highlight on Location 2 | Added on Tuesday, January 2, 2024
Second text.
=========="""
        highlights, pending = parse_clippings_incremental(content)
        assert len(highlights) == 2
        assert highlights[0].book_title == "First"
        assert highlights[0].highlight_text == "First text."
        assert highlights[1].book_title == "Second"
        assert highlights[1].highlight_text == "Second text."
        assert pending == ""

    def test_partial_trailing_block_kept_as_pending(self) -> None:
        """Trailing incomplete block is returned as pending_buffer."""
        content = """Complete Book (Author)
- Your Highlight on Location 10 | Added on Monday, January 1, 2024
Complete highlight.
==========
Incomplete Book (Author)
- Your Highlight on Location 20"""
        highlights, pending = parse_clippings_incremental(content)
        assert len(highlights) == 1
        assert highlights[0].book_title == "Complete Book"
        assert highlights[0].highlight_text == "Complete highlight."
        assert "Incomplete Book" in pending
        assert "Location 20" in pending
        assert "==========" not in pending

    def test_partial_block_prepended_next_run(self) -> None:
        """Simulate two runs: first ends with partial; second prepends and gets full block."""
        run1 = """Complete (A)
- Your Highlight on Location 1 | Added on Monday, January 1, 2024
Text one.
==========
Partial (B)
- Your Highlight on Location 2"""
        h1, pending1 = parse_clippings_incremental(run1)
        assert len(h1) == 1
        assert h1[0].book_title == "Complete"
        # Next "run": we only get the new bytes (rest of the block)
        run2_new_bytes = """ | Added on Tuesday, January 2, 2024
Text two.
=========="""
        full_run2 = pending1 + run2_new_bytes
        h2, pending2 = parse_clippings_incremental(full_run2)
        assert len(h2) == 1
        assert h2[0].book_title == "Partial"
        assert h2[0].highlight_text == "Text two."
        assert h2[0].location == "2"
        assert pending2 == ""

    def test_empty_content_returns_empty_and_empty_pending(self) -> None:
        highlights, pending = parse_clippings_incremental("")
        assert highlights == []
        assert pending == ""

    def test_only_pending_no_complete_blocks(self) -> None:
        content = """One Line
- No separator yet"""
        highlights, pending = parse_clippings_incremental(content)
        assert len(highlights) == 0
        assert "One Line" in pending
        assert "No separator" in pending


class TestDecodeAppendedBytes:
    """Test decode_appended_bytes."""

    def test_utf8_decodes(self) -> None:
        data = "Hello 世界".encode("utf-8")
        assert decode_appended_bytes(data) == "Hello 世界"

    def test_cp932_fallback(self) -> None:
        # UTF-8 invalid sequence; cp932 might decode differently
        data = b"\x82\xa0"  # あ in cp932
        result = decode_appended_bytes(data)
        assert isinstance(result, str)
        assert len(result) >= 1


class TestExtractLocationAndDate:
    """Test metadata line parsing."""

    def test_english_location_and_date(self) -> None:
        meta = "- Your Highlight on Location 1234-1236 | Added on Sunday, February 18, 2026"
        loc, dt = _extract_location_and_date(meta)
        assert loc == "1234-1236"
        assert dt is not None
        assert dt.year == 2026 and dt.month == 2 and dt.day == 18

    def test_location_only(self) -> None:
        meta = "- Your Highlight on Location 42"
        loc, dt = _extract_location_and_date(meta)
        assert loc == "42"
        # date may or may not be parsed

    def test_single_location_number(self) -> None:
        meta = "- Your Highlight on Location 9999 | Added on Monday, January 1, 2024"
        loc, dt = _extract_location_and_date(meta)
        assert loc == "9999"
        assert dt is not None


class TestParseDateFlexible:
    """Test flexible date parsing for locales."""

    def test_iso_date(self) -> None:
        assert _parse_date_flexible("2026-02-18") == datetime(2026, 2, 18, 0, 0)

    def test_us_format(self) -> None:
        assert _parse_date_flexible("February 18, 2026") == datetime(2026, 2, 18, 0, 0)

    def test_invalid_returns_none(self) -> None:
        assert _parse_date_flexible("not a date") is None
        assert _parse_date_flexible("") is None
