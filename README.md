# Kindle → Notion Sync

A macOS Python 3.11 CLI that syncs highlights from a connected Kindle’s **My Clippings.txt** into a Notion database.

## Notion database schema

Create a database in Notion with these properties (names must match exactly):

| Property   | Type       | Description           |
|-----------|------------|-----------------------|
| **Title** | title      | Book title            |
| **Author**| rich_text  | Author name (optional)|
| **Highlight** | rich_text | Highlight text        |
| **Location** | rich_text | Location info (optional) |
| **AddedAt**  | date      | Highlight date        |
| **Source**   | select    | Must be `"Kindle"`    |
| **Status**   | select    | `OK`, `Missing`, or `Rescued` |

Create a Select property **Source** with one option: **Kindle**.  
Create a Select property **Status** with three options: **OK**, **Missing**, **Rescued**.

---

## 1. Create a Notion integration

1. Open [Notion Integrations](https://www.notion.so/my-integrations).
2. Click **+ New integration**.
3. Name it (e.g. “Kindle Sync”), pick the workspace, and click **Submit**.
4. Copy the **Internal Integration Secret** (starts with `secret_`). This is your `NOTION_TOKEN`.

---

## 2. Share the database with the integration

1. Open the Notion page that contains your **database** (full-page database or inline).
2. Click **•••** (top right) → **Connections** or **Add connections**.
3. Select the integration you created (e.g. “Kindle Sync”).
4. Confirm. The database is now accessible to the integration.

---

## 3. Get the database ID

1. Open the database in Notion (as a full page).
2. Copy the URL. It looks like:
   - `https://www.notion.so/workspace/xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx?v=...`
   - or `https://www.notion.so/xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx?v=...`
3. The **database ID** is the 32-character hex string (with or without hyphens).  
   Example: `a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4`  
   You can use it with or without hyphens; the API accepts both.

---

## 4. Run locally

### Requirements

- Python 3.11+
- Kindle mounted at `/Volumes/Kindle` (or use `--clippings-path`)

### Setup

```bash
cd kindle-notion-sync
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Edit `.env` and set:

- `NOTION_TOKEN` — your integration secret
- `NOTION_DATABASE_ID` — the database ID from step 3

Load env when running (e.g.):

```bash
set -a && source .env && set +a
python -m kindle_notion_sync
```

Or export them in your shell:

```bash
export NOTION_TOKEN="secret_..."
export NOTION_DATABASE_ID="your-database-id"
python -m kindle_notion_sync
```

### Usage

- **Default clippings file:**  
  `/Volumes/Kindle/documents/My Clippings.txt`

- **Override path:**  
  `python -m kindle_notion_sync --clippings-path /path/to/My\ Clippings.txt`

- **Dry run (no Notion writes):**  
  `python -m kindle_notion_sync --dry-run`

- **Verbose logging:**  
  `python -m kindle_notion_sync --verbose`

Exit code is **0** on success, non-zero on error (e.g. Kindle not found or missing env).

---

## 5. Automated sync (launchd, every 10 minutes)

A launchd plist is provided so the sync runs every 10 minutes and logs to a file.

1. Create the venv and `.env` in the project directory (see “Run locally” above).
2. Make the wrapper script executable:
   ```bash
   chmod +x /Users/iseyuki/kindle-notion-sync/run_sync.sh
   ```
3. Copy the plist and, if your project path differs, edit the `ProgramArguments` and `WorkingDirectory` paths inside:
   ```bash
   cp com.kindle.notion.sync.plist ~/Library/LaunchAgents/
   # Edit ~/Library/LaunchAgents/com.kindle.notion.sync.plist if needed
   ```
4. Load and start:
   ```bash
   launchctl load ~/Library/LaunchAgents/com.kindle.notion.sync.plist
   ```

Log file: `~/Library/Logs/kindle_notion_sync.log`

---

## Behaviour

- **Parsing:** Reads **My Clippings.txt**, splits by `==========`, and parses title, author, highlight text, location, and date (locale-friendly).
- **Incremental sync:** A per-file checkpoint is stored in SQLite (`clippings_checkpoints`: path, `last_size`, `last_mtime`, `last_offset`, `pending_buffer`). If size and mtime match, the tool logs "No changes detected. Exiting." and exits. If the file grew, only the appended bytes are read (from `last_offset`), decoded (UTF-8, fallback cp932), prepended with any previous `pending_buffer`, and parsed; a trailing incomplete block is saved as `pending_buffer` for the next run. If the file shrank or was rewritten, the checkpoint is reset and the full file is parsed. After a successful sync the checkpoint is updated so future runs are near-instant when nothing changed.
- **Missing highlights:** If a clipping’s text is the Kindle “clipping limit reached” message (e.g. `<このアイテムのクリップの上限に達しました>` or localized variants), the sync still creates a Notion page with **Status** = **Missing**, **Highlight** = `[MISSING HIGHLIGHT - CLIPPING LIMIT REACHED]`, and stores the original raw text in SQLite. On a later run, if the same book/author/location appears with real highlight text, that page is updated to **Status** = **Rescued** and the new highlight text is set.
- **De-duplication:** Uses a local SQLite DB (`sync_state.sqlite`) and only sends highlights that haven’t been synced before. Missing entries are deduplicated by book+author+location.
- **Notion:** Creates one page per new highlight with the schema above; rate-limited and with retries on 429/5xx. Progress is logged every 25 items or every second (counts, rate, ETA).

---

## Tests

```bash
pip install -e ".[dev]"   # or: pip install -r requirements.txt
pytest tests/ -v
```
