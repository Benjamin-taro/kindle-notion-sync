#!/usr/bin/env bash
# Wrapper for launchd: load .env and run sync. Use from com.kindle.notion.sync.plist.
set -e
cd "$(dirname "$0")"
source .venv/bin/activate
set -a
source .env
set +a
exec python -m kindle_notion_sync
