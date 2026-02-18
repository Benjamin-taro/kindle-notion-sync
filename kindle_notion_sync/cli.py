"""CLI for Kindle → Notion sync."""

import argparse
import logging
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Optional

from . import __version__
from .notion_client import create_page, update_page
from .parser import (
    ParsedHighlight,
    decode_appended_bytes,
    parse_clippings_file,
    parse_clippings_incremental,
)
from .state import (
    filter_new_highlights,
    get_checkpoint,
    get_state_db_path,
    get_missing_page_for_rescue,
    init_db,
    match_key,
    record_missing_synced,
    record_synced,
    remove_missing_after_rescue,
    save_checkpoint,
    reset_checkpoint,
)

DEFAULT_CLIPPINGS_PATH = Path("/Volumes/Kindle/documents/My Clippings.txt")
PROGRESS_LOG_INTERVAL_ITEMS = 25
PROGRESS_LOG_INTERVAL_SEC = 1.0


def _load_highlights_incremental(
    clippings_path: Path,
    conn: sqlite3.Connection,
    log: logging.Logger,
) -> tuple[list["ParsedHighlight"], Optional[tuple[int, float, int, str]]]:
    """
    Load highlights: full parse or incremental.
    Returns (highlights, checkpoint_data). checkpoint_data is (size, mtime, offset, pending_buffer)
    to save after sync; None means do not update (e.g. no changes → exit without syncing).
    """
    path_str = str(clippings_path.resolve())
    try:
        stat_result = clippings_path.stat()
    except OSError:
        raise
    current_size = stat_result.st_size
    current_mtime = stat_result.st_mtime
    checkpoint = get_checkpoint(conn, path_str)

    # No changes since last run
    if checkpoint and checkpoint.last_size == current_size and checkpoint.last_mtime == current_mtime:
        log.info("No changes detected. Exiting.")
        return ([], None)

    # Full parse: file shrank or same size (rewrite/touch)
    if checkpoint and current_size <= checkpoint.last_size:
        log.info("Clippings file size unchanged or shrunk; performing full parse (checkpoint reset).")
        reset_checkpoint(conn, path_str)
        highlights = parse_clippings_file(path_str)
        return (highlights, (current_size, current_mtime, current_size, ""))

    # Incremental: file grew
    if checkpoint and current_size > checkpoint.last_size:
        with open(clippings_path, "rb") as f:
            f.seek(checkpoint.last_offset)
            appended = f.read()
        if not appended:
            log.info("No new bytes; exiting.")
            return ([], None)
        text = decode_appended_bytes(appended)
        full_text = checkpoint.pending_buffer + text
        highlights, pending_buffer = parse_clippings_incremental(full_text)
        new_offset = current_size - len(pending_buffer.encode("utf-8"))
        log.info("Incremental parse: %d new highlight(s) from appended content.", len(highlights))
        return (highlights, (current_size, current_mtime, new_offset, pending_buffer))

    # First run or no checkpoint: full parse
    highlights = parse_clippings_file(path_str)
    log.info("Full parse: %d highlight(s) from %s", len(highlights), clippings_path)
    return (highlights, (current_size, current_mtime, current_size, ""))


def _progress_log(
    log: logging.Logger,
    done: int,
    total: int,
    created: int,
    rescued: int,
    ok_count: int,
    missing_count: int,
    start_time: float,
    last_log_time: float,
    last_log_done: int,
) -> tuple[float, int]:
    """Log progress every 25 items or 1s. Returns (new last_log_time, new last_log_done)."""
    if total == 0:
        return last_log_time, last_log_done
    now = time.monotonic()
    elapsed = now - start_time
    rate = done / elapsed if elapsed > 0 else 0.0
    eta = (total - done) / rate if rate > 0 else 0
    pct = 100.0 * done / total
    should_log = (
        done - last_log_done >= PROGRESS_LOG_INTERVAL_ITEMS
        or (now - last_log_time) >= PROGRESS_LOG_INTERVAL_SEC
        or done == total
    )
    if should_log:
        log.info(
            "Progress: %d/%d (%.1f%%) | created=%d rescued=%d ok=%d missing=%d | rate=%.2f/s | eta=%.0fs",
            done, total, pct, created, rescued, ok_count, missing_count, rate, eta,
        )
        return now, done
    return last_log_time, last_log_done


def setup_logging(verbose: bool) -> None:
    """Configure logging level and format."""
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def parse_args() -> argparse.Namespace:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description="Sync Kindle highlights from My Clippings.txt to a Notion database.",
    )
    parser.add_argument(
        "--clippings-path",
        type=Path,
        default=DEFAULT_CLIPPINGS_PATH,
        help=f"Path to My Clippings.txt (default: {DEFAULT_CLIPPINGS_PATH})",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print actions without sending to Notion",
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Detailed logs",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser.parse_args()


def main() -> int:
    """Entry point. Returns exit code (0 on success)."""
    args = parse_args()
    setup_logging(args.verbose)
    log = logging.getLogger(__name__)

    clippings_path = args.clippings_path.resolve()

    if not clippings_path.exists():
        log.error(
            "Kindle clippings file not found: %s. "
            "Connect your Kindle and ensure the volume is mounted, or pass --clippings-path.",
            clippings_path,
        )
        return 1

    if not clippings_path.is_file():
        log.error("Clippings path is not a file: %s", clippings_path)
        return 1

    state_path = get_state_db_path()
    conn = sqlite3.connect(str(state_path))
    try:
        init_db(conn)
        try:
            highlights, checkpoint_data = _load_highlights_incremental(clippings_path, conn, log)
        except OSError as e:
            log.error("Failed to read clippings file: %s", e)
            return 1
        path_str = str(clippings_path.resolve())

        # No changes → exit without syncing
        if checkpoint_data is None and not highlights:
            return 0

        normal_highlights = [h for h in highlights if not h.is_missing]
        missing_highlights = [h for h in highlights if h.is_missing]
        new_normal = filter_new_highlights(conn, normal_highlights)
        new_missing = filter_new_highlights(conn, missing_highlights)

        rescue_list: list[tuple[ParsedHighlight, str]] = []
        to_create_normal: list[ParsedHighlight] = []
        for h in new_normal:
            row = get_missing_page_for_rescue(conn, match_key(h))
            if row:
                rescue_list.append((h, row[0]))
            else:
                to_create_normal.append(h)
    finally:
        conn.close()

    for h in new_missing:
        log.info("Missing highlight detected: %s", h.book_title)

    total_new = len(to_create_normal) + len(new_missing) + len(rescue_list)
    log.info(
        "After de-duplication: %d new to create (%d normal, %d missing), %d to rescue",
        total_new,
        len(to_create_normal),
        len(new_missing),
        len(rescue_list),
    )

    if total_new == 0:
        log.info("Nothing to sync.")
        if checkpoint_data is not None:
            conn = sqlite3.connect(str(state_path))
            try:
                size, mtime, offset, pending = checkpoint_data
                save_checkpoint(conn, path_str, size, mtime, offset, pending)
            finally:
                conn.close()
        return 0

    if args.dry_run:
        for h in to_create_normal + new_missing:
            log.info(
                "Would create: %s — %s",
                h.book_title,
                (h.highlight_text[:50] + "…") if len(h.highlight_text) > 50 else h.highlight_text,
            )
        for h, _ in rescue_list:
            log.info("Would rescue: %s", h.book_title)
        if checkpoint_data is not None:
            conn = sqlite3.connect(str(state_path))
            try:
                size, mtime, offset, pending = checkpoint_data
                save_checkpoint(conn, path_str, size, mtime, offset, pending)
            finally:
                conn.close()
        return 0

    token = os.environ.get("NOTION_TOKEN")
    database_id = os.environ.get("NOTION_DATABASE_ID")
    if not token or not database_id:
        log.error(
            "Notion credentials missing. Set NOTION_TOKEN and NOTION_DATABASE_ID (see .env.example)."
        )
        return 1

    total_ops = total_new
    done = 0
    created = 0
    rescued = 0
    ok_count = 0
    missing_count = 0
    failure = 0
    start_time = time.monotonic()
    last_log_time = start_time
    last_log_done = 0
    created_missing_with_ids: list[tuple[ParsedHighlight, Optional[str]]] = []
    created_normal_list: list[ParsedHighlight] = []

    # 1) Rescue
    for h, page_id in rescue_list:
        props = {
            "Status": {"select": {"name": "Rescued"}},
            "Highlight": {"rich_text": [{"type": "text", "text": {"content": h.highlight_text[:2000]}}]},
        }
        if update_page(token, page_id, props, dry_run=False):
            rescued += 1
            conn = sqlite3.connect(str(state_path))
            try:
                remove_missing_after_rescue(conn, page_id)
                record_synced(conn, h)
            finally:
                conn.close()
        else:
            failure += 1
        done += 1
        last_log_time, last_log_done = _progress_log(
            log, done, total_ops, created, rescued, ok_count, missing_count,
            start_time, last_log_time, last_log_done,
        )

    # 2) Create missing pages
    for h in new_missing:
        result = create_page(token, database_id, h, dry_run=False)
        if result is not None:
            created_missing_with_ids.append((h, result.get("id") if isinstance(result, dict) else None))
            created += 1
            missing_count += 1
        else:
            failure += 1
        done += 1
        last_log_time, last_log_done = _progress_log(
            log, done, total_ops, created, rescued, ok_count, missing_count,
            start_time, last_log_time, last_log_done,
        )

    conn = sqlite3.connect(str(state_path))
    try:
        for h, page_id in created_missing_with_ids:
            if page_id:
                record_missing_synced(conn, h, page_id)
    finally:
        conn.close()

    # 3) Create normal pages
    for h in to_create_normal:
        result = create_page(token, database_id, h, dry_run=False)
        if result is not None:
            created_normal_list.append(h)
            created += 1
            ok_count += 1
        else:
            failure += 1
        done += 1
        last_log_time, last_log_done = _progress_log(
            log, done, total_ops, created, rescued, ok_count, missing_count,
            start_time, last_log_time, last_log_done,
        )

    conn = sqlite3.connect(str(state_path))
    try:
        for h in created_normal_list:
            record_synced(conn, h)
    finally:
        conn.close()

    if checkpoint_data is not None:
        conn = sqlite3.connect(str(state_path))
        try:
            size, mtime, offset, pending = checkpoint_data
            save_checkpoint(conn, path_str, size, mtime, offset, pending)
        finally:
            conn.close()

    if failure > 0:
        log.warning(
            "Sync completed with errors: %d rescued, %d created (%d normal, %d missing), %d failed",
            rescued, created, ok_count, missing_count, failure,
        )
    else:
        log.info(
            "Synced: %d rescued, %d created (%d normal, %d missing).",
            rescued, created, ok_count, missing_count,
        )

    return 0 if failure == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
