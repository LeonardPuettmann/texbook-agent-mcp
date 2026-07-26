# AGENTS.md

## What this repo is

Pipeline + SQLite db + MCP server that exposes the content of an Italian
textbook ("Italiano facile", A2–B1) to external chatbot agents. The chatbot
itself (teaching/grading logic) lives elsewhere — **this repo only stores
and serves data**. Never add LLM calls to the MCP server or the loader.

## Layout

- `pipeline/` — data pipeline (run with `uv run python pipeline/XX.py`)
  - `01_ocr.py` — Mistral OCR → `data/ocr/`; pdftotext dump → `data/pdftotext/`
  - `02_structure.py` — mistral-medium passes: `toc` (units + sections) /
    `classify` / `extract` / `retag` (precise topics + section assignment)
    (subcommands, `--force` to redo, `extract|retag --scheda N` for a pilot)
  - `03_load.py` — artifacts → SQLite (`--prune` removes orphaned exercises
    that have no solutions)
  - `common.py` — paths/env/Mistral client/`chat_json`; `models.py` — pydantic;
    `prompts.py` — all LLM prompts
- `mcp_server/server.py` — FastMCP server (all MCP tools live here)
- `db/migrations/*.sql` — the schema (applied by the loader, tracked in
  `_schema_migrations`); `db/SCHEMA.md` — the human-readable reference
- `scripts/smoke_test.py` — end-to-end test of every tool, both transports
- `scripts/quality_report.py` — read-only audit of the extracted exercises
- `deploy/` — the Hetzner package (compose: `app` + `caddy`)
- `data/` — gitignored: `texbook/textbook.pdf` (the source PDF), pipeline
  artifacts, `textbook.db`

## Commands

```bash
uv sync
uv run python pipeline/01_ocr.py
uv run python pipeline/02_structure.py toc|classify|extract|retag [--force]
uv run python pipeline/03_load.py
uv run python scripts/smoke_test.py        # always run after server changes
uv run python scripts/quality_report.py    # audit extracted exercises
uv run python mcp_server/server.py         # stdio MCP server
```

## Conventions & invariants

- **Idempotency everywhere.** OCR/classification/extraction cache artifacts;
  the loader upserts by natural keys (unit slug, `pdf_page`, `(unit_id,
  label)`) so re-runs preserve exercise ids → solutions survive reloads.
  Keep it that way.
- Artifact JSON in `data/structured/` is the human-editable source of truth;
  fix data there and re-run the loader — don't patch the db by hand.
  (Retag matches exercises by `(pdf_page, pos)` = position on the page.)
- Exercise label policy: printed number; duplicates get `3`, `3a`, `3b`;
  unnumbered get `x<pdf_page>-<n>` (deterministic, see `03_load.py`).
  `extract` auto-recovers a missing label when a page has exactly one
  unlabeled exercise and one unused standalone numeral in the text layer.
- `book_page = pdf_page + 2` for this book (footer-verified).
- The db only records solutions; grading fields (`is_correct`, `score`,
  `feedback`, `graded_by`) are written by the external chatbot via
  `submit_solution` — the server must not compute them.
- FTS5 uses the trigram tokenizer → queries need ≥ 3 chars (server falls
  back to LIKE for shorter ones).
- Schema changes: new file in `db/migrations/` (NNNN_name.sql), applied by
  `03_load.py`; keep `CREATE ... IF NOT EXISTS` so existing dbs upgrade
  cleanly. Bump-check: `uv run python pipeline/03_load.py` on the real db.
- Models are env-configurable: `MISTRAL_OCR_MODEL`, `MISTRAL_MEDIUM_MODEL`
  (defaults: `-latest` aliases).
- Never commit `.env` or `data/` (both gitignored). `deploy/` must stay free
  of secrets too — only `.env.example` with placeholders.

## Testing

`uv run python scripts/smoke_test.py` covers all 7 tools over stdio plus the
HTTP transport with bearer auth (spawns a subprocess on port 8137). It
inserts and then deletes one test solution. Run it after any change to
`mcp_server/` or `db/`.
