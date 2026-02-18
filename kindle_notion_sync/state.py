"""SQLite-backed state for de-duplicating highlights and clippings checkpoints."""

import hashlib
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .parser import ParsedHighlight


@dataclass
class ClippingsCheckpoint:
    """Per-file checkpoint for incremental sync."""
    clippings_path: str
    last_size: int
    last_mtime: float
    last_offset: int
    pending_buffer: str


def normalize_for_hash(
    title: str,
    author: Optional[str],
    highlight_text: str,
    location: Optional[str],
) -> str:
    """
    Normalize content for hashing: collapse spaces, normalize newlines, strip.
    """
    def norm(s: str) -> str:
        s = s.strip()
        s = re.sub(r"\s+", " ", s)
        s = re.sub(r"\n+", "\n", s)
        return s.strip()

    parts = [
        norm(title),
        norm(author or ""),
        norm(highlight_text),
        norm(location or ""),
    ]
    return "|".join(parts)


def match_key(highlight: ParsedHighlight) -> str:
    """Stable key for rescue matching: same book+author+location."""
    def norm(s: str) -> str:
        s = s.strip()
        s = re.sub(r"\s+", " ", s)
        return s.strip()
    return "|".join([
        norm(highlight.book_title),
        norm(highlight.author or ""),
        norm(highlight.location or ""),
    ])


def content_hash(highlight: ParsedHighlight) -> str:
    """SHA256 hash of normalized title + author + highlight_text + location.
    For missing highlights we use a stable placeholder so the same slot deduplicates."""
    if highlight.is_missing:
        raw = normalize_for_hash(
            highlight.book_title,
            highlight.author,
            "[MISSING]",  # stable so same book+location = same hash
            highlight.location,
        )
    else:
        raw = normalize_for_hash(
            highlight.book_title,
            highlight.author,
            highlight.highlight_text,
            highlight.location,
        )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def get_state_db_path(cwd: Optional[Path] = None) -> Path:
    """Path to sync_state.sqlite (current working directory by default)."""
    base = cwd or Path.cwd()
    return base / "sync_state.sqlite"


def init_db(conn: sqlite3.Connection) -> None:
    """Create highlights and missing_highlights tables if not exist."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS seen_highlights (
            content_hash TEXT PRIMARY KEY,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS missing_highlights (
            content_hash TEXT PRIMARY KEY,
            match_key TEXT NOT NULL,
            raw_text TEXT NOT NULL,
            notion_page_id TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_missing_highlights_match_key ON missing_highlights (match_key)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS clippings_checkpoints (
            clippings_path TEXT PRIMARY KEY,
            last_size INTEGER NOT NULL,
            last_mtime REAL NOT NULL,
            last_offset INTEGER NOT NULL,
            pending_buffer TEXT NOT NULL
        )
        """
    )
    conn.commit()


def get_checkpoint(
    conn: sqlite3.Connection,
    clippings_path: str,
) -> Optional[ClippingsCheckpoint]:
    """Return stored checkpoint for this clippings file, or None."""
    init_db(conn)
    cur = conn.execute(
        """
        SELECT clippings_path, last_size, last_mtime, last_offset, pending_buffer
        FROM clippings_checkpoints WHERE clippings_path = ?
        """,
        (clippings_path,),
    )
    row = cur.fetchone()
    if not row:
        return None
    return ClippingsCheckpoint(
        clippings_path=row[0],
        last_size=row[1],
        last_mtime=row[2],
        last_offset=row[3],
        pending_buffer=row[4] or "",
    )


def save_checkpoint(
    conn: sqlite3.Connection,
    clippings_path: str,
    last_size: int,
    last_mtime: float,
    last_offset: int,
    pending_buffer: str,
) -> None:
    """Store or update checkpoint after a successful sync."""
    init_db(conn)
    conn.execute(
        """
        INSERT OR REPLACE INTO clippings_checkpoints
        (clippings_path, last_size, last_mtime, last_offset, pending_buffer)
        VALUES (?, ?, ?, ?, ?)
        """,
        (clippings_path, last_size, last_mtime, last_offset, pending_buffer),
    )
    conn.commit()


def reset_checkpoint(conn: sqlite3.Connection, clippings_path: str) -> None:
    """Remove checkpoint so next run does a full parse."""
    conn.execute("DELETE FROM clippings_checkpoints WHERE clippings_path = ?", (clippings_path,))
    conn.commit()


def is_duplicate(conn: sqlite3.Connection, content_hash_str: str) -> bool:
    """Return True if this hash has already been synced."""
    cur = conn.execute(
        "SELECT 1 FROM seen_highlights WHERE content_hash = ?",
        (content_hash_str,),
    )
    return cur.fetchone() is not None


def mark_synced(conn: sqlite3.Connection, content_hash_str: str) -> None:
    """Record that this highlight was synced."""
    from datetime import datetime
    conn.execute(
        "INSERT OR IGNORE INTO seen_highlights (content_hash, created_at) VALUES (?, ?)",
        (content_hash_str, datetime.utcnow().isoformat()),
    )
    conn.commit()


def filter_new_highlights(
    conn: sqlite3.Connection,
    highlights: list[ParsedHighlight],
) -> list[ParsedHighlight]:
    """Return only highlights whose content hash is not in the DB."""
    init_db(conn)
    new_list: list[ParsedHighlight] = []
    for h in highlights:
        h_hash = content_hash(h)
        if not is_duplicate(conn, h_hash):
            new_list.append(h)
    return new_list


def record_synced(conn: sqlite3.Connection, highlight: ParsedHighlight) -> None:
    """Mark a highlight as synced after successful Notion create."""
    mark_synced(conn, content_hash(highlight))


def get_missing_page_for_rescue(
    conn: sqlite3.Connection,
    match_key_str: str,
) -> Optional[tuple[str, str]]:
    """
    If there is a missing highlight row with this match_key, return (notion_page_id, content_hash).
    Used to update that page to Rescued when we see the real highlight.
    """
    cur = conn.execute(
        "SELECT notion_page_id, content_hash FROM missing_highlights WHERE match_key = ?",
        (match_key_str,),
    )
    row = cur.fetchone()
    return (row[0], row[1]) if row else None


def record_missing_synced(
    conn: sqlite3.Connection,
    highlight: ParsedHighlight,
    notion_page_id: str,
) -> None:
    """Store a synced missing highlight so future rescue can update the Notion page."""
    from datetime import datetime
    h_hash = content_hash(highlight)
    mk = match_key(highlight)
    conn.execute(
        """
        INSERT OR REPLACE INTO missing_highlights
        (content_hash, match_key, raw_text, notion_page_id, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (h_hash, mk, highlight.highlight_text, notion_page_id, datetime.utcnow().isoformat()),
    )
    conn.execute(
        "INSERT OR IGNORE INTO seen_highlights (content_hash, created_at) VALUES (?, ?)",
        (h_hash, datetime.utcnow().isoformat()),
    )
    conn.commit()


def remove_missing_after_rescue(conn: sqlite3.Connection, notion_page_id: str) -> None:
    """Remove missing_highlights row after we've updated the page to Rescued."""
    conn.execute("DELETE FROM missing_highlights WHERE notion_page_id = ?", (notion_page_id,))
    conn.commit()
