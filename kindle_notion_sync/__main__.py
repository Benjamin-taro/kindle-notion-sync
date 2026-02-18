"""Allow running as python -m kindle_notion_sync."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
