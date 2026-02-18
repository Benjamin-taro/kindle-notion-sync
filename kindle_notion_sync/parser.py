"""Parse Kindle 'My Clippings.txt' into structured highlights."""

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

# Common date patterns across locales (day name, month name, day, year)
# e.g. "Added on Sunday, February 18, 2026" or "Añadido el domingo, 18 de febrero de 2026"
_DATE_PATTERNS = [
    # English: "Added on Sunday, February 18, 2026" or "Added on Sunday, February 18, 2026 3:45 PM"
    re.compile(
        r"[-–—]\s*Your Highlight on Location (\d+(?:-\d+)?)\s*\|\s*Added on\s+"
        r"(\w+),\s+(\w+)\s+(\d+),\s+(\d{4})(?:\s+(\d{1,2}):(\d{2})\s*(AM|PM)?)?",
        re.IGNORECASE,
    ),
    # Shorter: "Added on February 18, 2026" (no day name)
    re.compile(
        r"[-–—]\s*Your Highlight on Location (\d+(?:-\d+)?)\s*\|\s*Added on\s+"
        r"(\w+)\s+(\d+),\s+(\d{4})",
        re.IGNORECASE,
    ),
    # Location first, then date: "Location 1234-1236 | Added on Sunday, February 18, 2026"
    re.compile(
        r"[-–—]\s*Your Highlight on Location (\d+(?:-\d+)?)\s*\|\s*Added on\s+"
        r"([^|]+)",
        re.IGNORECASE,
    ),
    # Generic "Added on <date string>"
    re.compile(
        r"Added on\s+([^\n|]+)",
        re.IGNORECASE,
    ),
]

# Fallback: any "Location N" or "Location N-N"
_LOCATION_ONLY = re.compile(
    r"[-–—]\s*Your Highlight on Location (\d+(?:-\d+)?)",
    re.IGNORECASE,
)

# First line is "Book Title (Author Name)" - author optional
_TITLE_AUTHOR = re.compile(r"^(.+?)\s*\(([^)]+)\)\s*$")

# Kindle "clipping limit reached" warning messages (exact match after strip)
# Used to detect missing highlights that should be flagged in Notion.
CLIPPING_LIMIT_MESSAGES = frozenset({
    "<このアイテムのクリップの上限に達しました>",  # Japanese
    "<You have reached the clipping limit for this item>",  # English
    "<Has alcanzado el límite de recortes de este elemento>",  # Spanish
    "<Vous avez atteint la limite de surlignage pour cet élément>",  # French
    "<Sie haben das Markierungslimit für diesen Eintrag erreicht>",  # German
    "<Hai raggiunto il limite di evidenziazione per questo elemento>",  # Italian
    "<Este item atingiu o limite de recortes>",  # Portuguese
    "<此项目的剪贴数量已达上限>",  # Chinese (simplified)
    "<이 항목의 클리핑 상한에 도달했습니다>",  # Korean
})

# Month names English (and common abbreviations)
_MONTHS_EN = {
    "january": 1, "jan": 1,
    "february": 2, "feb": 2,
    "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "may": 5,
    "june": 6, "jun": 6,
    "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}


def _normalize_whitespace(s: str) -> str:
    """Collapse multiple spaces and normalize newlines to \\n."""
    return " ".join(s.split())


def _parse_date_flexible(date_str: str) -> Optional[datetime]:
    """Try to parse a date string from various locales."""
    date_str = date_str.strip()
    if not date_str:
        return None
    # Try ISO-like
    for fmt in (
        "%Y-%m-%d",
        "%Y-%m-%d %H:%M:%S",
        "%d.%m.%Y",
        "%d/%m/%Y",
        "%m/%d/%Y",
        "%B %d, %Y",   # February 18, 2026
        "%b %d, %Y",   # Feb 18, 2026
        "%d %B %Y",    # 18 February 2026
        "%A, %B %d, %Y",  # Sunday, February 18, 2026
    ):
        try:
            return datetime.strptime(date_str, fmt)
        except ValueError:
            continue
    # Manual: "MonthName DD, YYYY" or "Weekday, MonthName DD, YYYY"
    parts = re.split(r"[\s,]+", date_str)
    if len(parts) >= 3:
        month_str = None
        day_val = None
        year_val = None
        for p in parts:
            p_lower = p.lower()
            if p_lower in _MONTHS_EN:
                month_str = p_lower
            if p.isdigit():
                if len(p) == 4 and int(p) > 1900:
                    year_val = int(p)
                elif 1 <= int(p) <= 31:
                    day_val = int(p)
        if month_str and day_val is not None and year_val is not None:
            try:
                return datetime(year_val, _MONTHS_EN[month_str], day_val)
            except ValueError:
                pass
    return None


def is_clipping_limit_message(text: str) -> bool:
    """True if the trimmed text is a known Kindle clipping-limit warning."""
    return text.strip() in CLIPPING_LIMIT_MESSAGES


@dataclass
class ParsedHighlight:
    """A single highlight parsed from My Clippings.txt."""

    book_title: str
    author: Optional[str]
    highlight_text: str
    location: Optional[str]
    added_at: Optional[datetime]
    is_missing: bool = False  # True when highlight_text is the clipping-limit warning

    def __post_init__(self) -> None:
        self.book_title = self.book_title.strip()
        self.highlight_text = self.highlight_text.strip()
        if self.author is not None:
            self.author = self.author.strip() or None
        if self.location is not None:
            self.location = self.location.strip() or None
        if is_clipping_limit_message(self.highlight_text):
            self.is_missing = True


def _extract_location_and_date(meta_line: str) -> tuple[Optional[str], Optional[datetime]]:
    """Extract location and added_at from the metadata line."""
    location: Optional[str] = None
    added_at: Optional[datetime] = None

    # Try structured patterns first
    for pat in _DATE_PATTERNS:
        m = pat.search(meta_line)
        if m:
            groups = m.groups()
            if len(groups) >= 1 and groups[0].isdigit():
                location = groups[0]
            if len(groups) >= 5:
                # Full date: (day_name), month, day, year [, hour, min, ampm]
                try:
                    month_name = groups[2].lower()
                    month = _MONTHS_EN.get(month_name)
                    if month is not None:
                        day = int(groups[3])
                        year = int(groups[4])
                        hour = int(groups[5]) if len(groups) > 5 and groups[5] else 0
                        minute = int(groups[6]) if len(groups) > 6 and groups[6] else 0
                        if len(groups) > 7 and groups[7]:
                            if str(groups[7]).upper() == "PM" and hour < 12:
                                hour += 12
                            elif str(groups[7]).upper() == "AM" and hour == 12:
                                hour = 0
                        added_at = datetime(year, month, day, hour, minute)
                except (ValueError, IndexError):
                    pass
            if added_at is None and len(groups) >= 2:
                # Last group might be date string
                date_str = groups[-1].strip()
                added_at = _parse_date_flexible(date_str)
            break

    if location is None:
        loc_m = _LOCATION_ONLY.search(meta_line)
        if loc_m:
            location = loc_m.group(1)

    if added_at is None:
        # Try "Added on ..." at end of line
        added_on = re.search(r"Added on\s+(.+?)(?:\s*$|\s*\||\s*Location)", meta_line, re.IGNORECASE | re.DOTALL)
        if added_on:
            added_at = _parse_date_flexible(added_on.group(1).strip())

    return location, added_at


def parse_clippings_incremental(content: str) -> tuple[list[ParsedHighlight], str]:
    """
    Parse content that may end with a partial block. Blocks are separated by "==========".

    Returns (list of complete highlights, pending_buffer for the trailing incomplete block).
    Next run should prepend pending_buffer to newly read bytes before parsing again.
    """
    parts = content.split("==========")
    if not parts:
        return [], ""
    # All but the last segment are complete blocks; last segment may be partial
    complete_blocks_str = "==========".join(parts[:-1])
    pending_buffer = parts[-1] if parts else ""
    if not complete_blocks_str.strip():
        return [], pending_buffer
    highlights = parse_clippings(complete_blocks_str)
    return highlights, pending_buffer


def parse_clippings(content: str) -> list[ParsedHighlight]:
    """
    Parse full My Clippings.txt content into a list of ParsedHighlight.

    Blocks are separated by "==========".
    """
    blocks = [b.strip() for b in content.split("==========") if b.strip()]
    results: list[ParsedHighlight] = []

    for block in blocks:
        lines = block.split("\n")
        if len(lines) < 2:
            continue

        # First line: "Book Title (Author Name)" or "Book Title"
        first_line = lines[0].strip()
        title_match = _TITLE_AUTHOR.match(first_line)
        if title_match:
            book_title = title_match.group(1).strip()
            author: Optional[str] = title_match.group(2).strip() or None
        else:
            book_title = first_line
            author = None

        # Second line: metadata with location and date
        meta_line = lines[1].strip()
        location, added_at = _extract_location_and_date(meta_line)

        # Rest is highlight text (preserve line breaks)
        highlight_text = "\n".join(lines[2:]).strip() if len(lines) > 2 else ""

        # Skip empty highlights
        if not highlight_text and not book_title:
            continue

        results.append(
            ParsedHighlight(
                book_title=book_title or "Unknown",
                author=author,
                highlight_text=highlight_text,
                location=location,
                added_at=added_at,
            )
        )

    return results


def parse_clippings_file(path: str) -> list[ParsedHighlight]:
    """Read a My Clippings.txt file from path and return parsed highlights."""
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        content = f.read()
    return parse_clippings(content)


def decode_appended_bytes(data: bytes) -> str:
    """Decode appended bytes: try utf-8, fallback cp932."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return data.decode("cp932")
        except (UnicodeDecodeError, LookupError):
            return data.decode("utf-8", errors="replace")
