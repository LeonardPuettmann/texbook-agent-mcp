# textbook-agent-mcp

OCR an Italian textbook PDF with Mistral, structure it with an LLM, store it
in SQLite, and expose it via MCP so external chatbot agents (e.g. Mistral
Vibe Work) can work through the book with you.

Source book: **"Italiano facile"** (Diffusione Scolastica, 2009), 118 pages,
CEFR A2–B1 — grammar for non-native speakers.

```
data/texbook/textbook.pdf   (gitignored)
 └─▶ 01_ocr.py        mistral-ocr-latest  → data/ocr/            (+ pdftotext cross-check)
       └─▶ 02_structure.py  mistral-medium → data/structured/    (units tree, page classes, exercises)
             └─▶ 03_load.py               → data/textbook.db    (SQLite, FTS5)
                   └─▶ mcp_server/  FastMCP (stdio | streamable-http + bearer)  → your chatbot
```

## Requirements

- Python ≥ 3.11, [uv](https://docs.astral.sh/uv/), `poppler-utils`
  (`pdftotext`/`pdfinfo`) — Docker only needed for deployment
- A Mistral API key

## Quickstart (local)

```bash
uv sync
cp .env.example .env          # put your MISTRAL_API_KEY in .env

uv run python pipeline/01_ocr.py                    # OCR the PDF (~$0.12)
uv run python pipeline/02_structure.py toc          # -> units tree
uv run python pipeline/02_structure.py classify     # -> per-page metadata
uv run python pipeline/02_structure.py extract      # -> exercises (pilot: --scheda 1)
uv run python pipeline/03_load.py                   # -> data/textbook.db
```

Every step is **idempotent** (cached artifacts; `--force` to redo). Re-running
`03_load.py` preserves exercise ids, so recorded solutions survive reloads.

### Sanity check

```bash
uv run python scripts/smoke_test.py   # exercises every tool, both transports
```

## Database

SQLite at `data/textbook.db` (WAL mode). Tables:

| table | content |
|---|---|
| `units` | TOC tree: topic areas → numbered schede, with book/PDF page ranges |
| `pages` | all 118 pages: OCR markdown, plain text, header/footer, kind |
| `exercises` | 150 exercises: label, instruction, markdown + structured items, type, topics, CEFR |
| `solutions` | submitted answers; grading fields (`is_correct`, `score`, `feedback`, `graded_by`) are written **by the chatbot**, never by this repo |
| `exercise_progress` | view: attempts, last result, status per exercise |
| `pages_fts` / `exercises_fts` | FTS5 (trigram) full-text index |

## MCP server

```bash
# stdio (local agents)
uv run python mcp_server/server.py

# streamable-http on :8000 with bearer auth (server agents)
MCP_TRANSPORT=streamable-http MCP_API_KEY=<token> uv run python mcp_server/server.py
```

Tools: `get_toc` · `get_page` · `list_exercises` (scheda/topic/type/status
filters) · `get_exercise` (incl. solution history) · `search` (Italian FTS) ·
`submit_solution` (record answer ± grading) · `get_progress` (per scheda +
total)

Local client config (stdio), e.g. `opencode.json` / Claude Desktop:

```json
{
  "mcpServers": {
    "textbook": {
      "command": "uv",
      "args": ["run", "python", "mcp_server/server.py"],
      "cwd": "/path/to/textbook-agent-mcp"
    }
  }
}
```

## Deploy to Hetzner ("one package")

Prereq: a domain with an **A record → VM IP** (Caddy needs it for HTTPS).

```bash
# on the VM
git clone <repo> && cd textbook-agent-mcp
scp data/textbook.db vm:.../textbook-agent-mcp/deploy/textbook.db   # ship the db
cp deploy/.env.example deploy/.env      # set DOMAIN + MCP_API_KEY (openssl rand -hex 32)
docker compose -f deploy/docker-compose.yml up -d --build
```

That's it: one compose file, two services (`app` = MCP server,
`caddy` = automatic Let's Encrypt HTTPS). The db is a bind-mounted file —
update content later by `scp`-ing a new `textbook.db` and restarting `app`.
The PDF, pipeline and OCR artifacts never leave your machine.

### Register the connector in Mistral (Vibe Work)

In Mistral Studio → Connectors (or via API), with the static-header auth:

```python
await client.beta.connectors.create_async(
    name="textbook",
    server="https://<your-domain>/mcp",
    visibility="private",
    headers={"Authorization": "Bearer <MCP_API_KEY>"},
)
```

Validate with the Studio **Connectors Debugger**, then use the connector in
Vibe Work conversations.

## Data notes & limitations

- **Exercise labels** mirror the printed numbers. The book's numbering has
  quirks (a few duplicates/unnumbered); the loader resolves them
  deterministically: duplicates become `3`, `3a`, `3b`, unnumbered ones
  `x<page>-<n>`. See loader warnings.
- Printed book page = PDF page + 2 (verified against OCR footers on ~100
  pages). Vocabulary boards (*LA SCUOLA*, …) are attached to their scheda.
- The book has **no answer key** — `solutions` only stores what agents/users
  submit.
- Pipeline artifacts in `data/structured/` are human-inspectable JSON; fix
  anything by editing them and re-running `03_load.py`.
- FTS uses trigram matching (no Italian stemming): queries need ≥ 3 chars.
- Total pipeline cost: **< $1** (OCR ≈ $0.12 + structuring tokens).

### If it ever outgrows SQLite

Schema is small and standard SQL; migrate with a short script or `pgloader`.
The only SQLite-isms: FTS5 trigram (→ Postgres `pg_trgm` or `tsvector
'italian'`) and JSON-as-TEXT columns (→ `JSONB`).
