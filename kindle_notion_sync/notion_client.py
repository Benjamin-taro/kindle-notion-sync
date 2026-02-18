"""Notion API client with rate limiting and retries."""

import logging
import time
from datetime import datetime
from typing import Any, Optional

import requests

from .parser import ParsedHighlight

logger = logging.getLogger(__name__)

NOTION_API_BASE = "https://api.notion.com/v1"
RATE_LIMIT_INTERVAL = 1.0 / 3.0  # ~3 requests per second
MAX_RETRIES = 5
INITIAL_BACKOFF = 1.0

MISSING_HIGHLIGHT_PLACEHOLDER = "[MISSING HIGHLIGHT - CLIPPING LIMIT REACHED]"


def _notion_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Notion-Version": "2022-06-28",
    }


def _rich_text_block(text: str) -> dict[str, Any]:
    """Single rich text content block."""
    if not text:
        return {"rich_text": []}
    return {
        "rich_text": [
            {"type": "text", "text": {"content": text[:2000]}}
        ]
    }


def _format_date(dt: datetime) -> str:
    """ISO date only for Notion date property."""
    return dt.strftime("%Y-%m-%d")


def build_page_properties(
    database_id: str,
    highlight: ParsedHighlight,
) -> dict[str, Any]:
    """Build the properties payload for creating a page in the database."""
    highlight_display = (
        MISSING_HIGHLIGHT_PLACEHOLDER
        if getattr(highlight, "is_missing", False)
        else highlight.highlight_text
    )
    status = "Missing" if getattr(highlight, "is_missing", False) else "OK"
    props: dict[str, Any] = {
        "Title": {"title": [{"type": "text", "text": {"content": highlight.book_title[:2000]}}]},
        "Author": _rich_text_block((highlight.author or "")[:2000]),
        "Highlight": _rich_text_block(highlight_display[:2000]),
        "Location": _rich_text_block((highlight.location or "")[:2000]),
        "Source": {"select": {"name": "Kindle"}},
        "Status": {"select": {"name": status}},
    }
    if highlight.added_at:
        props["AddedAt"] = {"date": {"start": _format_date(highlight.added_at)}}
    else:
        props["AddedAt"] = {"date": {"start": _format_date(datetime.utcnow())}}
    return props


def create_page(
    token: str,
    database_id: str,
    highlight: ParsedHighlight,
    dry_run: bool = False,
) -> Optional[dict[str, Any]]:
    """
    Create one Notion page for the highlight. Returns the API response or None on failure.
    """
    if dry_run:
        logger.info("Dry run: would create page for %r", highlight.book_title)
        return {"id": "dry-run"}

    url = f"{NOTION_API_BASE}/pages"
    payload: dict[str, Any] = {
        "parent": {"database_id": database_id},
        "properties": build_page_properties(database_id, highlight),
    }

    last_error: Optional[Exception] = None
    backoff = INITIAL_BACKOFF

    for attempt in range(MAX_RETRIES):
        try:
            time.sleep(RATE_LIMIT_INTERVAL)
            resp = requests.post(
                url,
                json=payload,
                headers=_notion_headers(token),
                timeout=30,
            )

            if resp.status_code == 429:
                retry_after = resp.headers.get("Retry-After")
                wait = float(retry_after) if retry_after else backoff
                logger.warning("Rate limited; waiting %.1fs", wait)
                time.sleep(wait)
                backoff *= 2
                continue

            if 500 <= resp.status_code < 600:
                logger.warning("Server error %s; retry in %.1fs", resp.status_code, backoff)
                time.sleep(backoff)
                backoff *= 2
                continue

            resp.raise_for_status()
            return resp.json()

        except requests.RequestException as e:
            last_error = e
            logger.warning("Request failed (attempt %d): %s", attempt + 1, e)
            time.sleep(backoff)
            backoff *= 2

    logger.error("Failed to create page after %d attempts: %s", MAX_RETRIES, last_error)
    return None


def update_page(
    token: str,
    page_id: str,
    properties: dict[str, Any],
    dry_run: bool = False,
) -> bool:
    """
    Update a Notion page's properties (e.g. for rescue: Status=Rescued, Highlight=new text).
    Returns True on success.
    """
    if dry_run:
        logger.info("Dry run: would update page %s", page_id)
        return True
    url = f"{NOTION_API_BASE}/pages/{page_id}"
    payload = {"properties": properties}
    last_error: Optional[Exception] = None
    backoff = INITIAL_BACKOFF
    for attempt in range(MAX_RETRIES):
        try:
            time.sleep(RATE_LIMIT_INTERVAL)
            resp = requests.patch(
                url,
                json=payload,
                headers=_notion_headers(token),
                timeout=30,
            )
            if resp.status_code == 429:
                retry_after = resp.headers.get("Retry-After")
                wait = float(retry_after) if retry_after else backoff
                logger.warning("Rate limited; waiting %.1fs", wait)
                time.sleep(wait)
                backoff *= 2
                continue
            if 500 <= resp.status_code < 600:
                logger.warning("Server error %s; retry in %.1fs", resp.status_code, backoff)
                time.sleep(backoff)
                backoff *= 2
                continue
            resp.raise_for_status()
            return True
        except requests.RequestException as e:
            last_error = e
            logger.warning("Update failed (attempt %d): %s", attempt + 1, e)
            time.sleep(backoff)
            backoff *= 2
    logger.error("Failed to update page after %d attempts: %s", MAX_RETRIES, last_error)
    return False


def create_pages(
    token: str,
    database_id: str,
    highlights: list[ParsedHighlight],
    dry_run: bool = False,
) -> list[tuple[ParsedHighlight, Optional[str]]]:
    """
    Create a Notion page for each highlight. Returns list of (highlight, page_id)
    for successfully created pages (page_id is None on dry run).
    """
    created: list[tuple[ParsedHighlight, Optional[str]]] = []
    for h in highlights:
        result = create_page(token, database_id, h, dry_run=dry_run)
        if result is not None:
            page_id = result.get("id") if isinstance(result, dict) else None
            created.append((h, page_id))
    return created
