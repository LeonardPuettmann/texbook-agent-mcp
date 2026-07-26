# Plan: textbook-agent-mcp

OCR an Italian textbook PDF with Mistral, structure its content with an LLM,
store it in a database, and expose it via a custom MCP server so external
chatbot agents (Mistral Vibe Work) can work with the textbook.

## Scope

This repo delivers **three things only**:

1. A **SQLite database** holding the textbook data
2. The **data pipeline** that fills it (Mistral OCR + Mistral Medium structuring)
3. A thin **MCP server** exposing the data

The chatbot that *uses* the data (teaching logic, grading decisions, etc.) is
**external and out of scope**. The database only stores data; it never grades,
never calls an LLM.

## Source material (discovered facts)

- `textbook.pdf`: "Italiano facile" (Diffusione Scolastica, 2009), 118 pages,
  CEFR level A2/B1, for non-native speakers learning Italian grammar
- Two-level structure: topic areas (*IL NOME*, *L'ARTICOLO*, *L'AGGETTIVO*,
  *IL VERBO*, ...) containing numbered *schede* (worksheets) with titled
  sub-sections
- Printed book page = PDF page + 2 (consistent offset across the book)
- The PDF has a clean embedded text layer on **all** pages (kept as a free
  cross-check via `pdftotext`), but multi-column layouts (TOC, tables) are
  jumbled in raw extraction — OCR + LLM structuring is still worthwhile
- **No answer key** exists in the book → `solutions` only stores agent/user
  submissions
- The book is marked *"pagina fotocopiabile"* → fine to process for personal use

## Stack

- Python 3.13 + `uv` (deps: `mistralai`, `pydantic`, `fastmcp`)
- SQLite via stdlib `sqlite3` (WAL mode) — no ORM, no DB server
- FastMCP for the MCP server (`stdio` locally, `streamable-http` when deployed)
- Mistral models: `mistral-ocr-latest` for OCR, `mistral-medium-latest` for
  structuring/cleanup (pin-able aliases)
- Docker only for deployment (no Docker needed for local dev)

### Why SQLite (decision)

- Dataset is tiny (~118 pages, a few hundred exercises, some thousand solutions)
- Single writer (pipeline once, then one chatbot) → no concurrency concerns
- One `.db` file = trivially portable "package" (scp or bake into an image)
- Trade-off: no Italian-stemmed FTS. Mitigated with FTS5 `trigram` tokenizer
  (substring/fuzzy matching), good enough for a 118-page corpus
- Documented Postgres upgrade path if the project ever outgrows SQLite

## Data flow

```
textbook.pdf
 └─▶ pipeline/01_ocr.py        mistral-ocr-latest, base64 upload,
     → data/ocr/pages/*.md      table_format=markdown, extract_header/footer
       (+ raw JSON, + pdftotext cross-check dump)
       └─▶ pipeline/02_structure.py   mistral-medium-latest, pydantic-validated JSON:
           → data/structured/         (a) TOC → units tree
                                       (b) per-page classification (kind, unit, book page)
                                       (c) exercise extraction per page
                                           (instruction, items, type, topics, CEFR)
             └─▶ pipeline/03_load.py  idempotent upserts → data/textbook.db
```

## Database schema (`db/migrations/0001_init.sql`)

- **`units`** — the TOC tree:
  `id, parent_id (self-FK), kind ('topic'|'scheda'), number, title,
   sort_order, book_page_start, book_page_end, pdf_page_start, pdf_page_end`
- **`pages`** — full page content:
  `id, pdf_page (UNIQUE), book_page, unit_id (FK), kind
   ('front_matter'|'toc'|'lesson'|'exercises'|'mixed'),
   markdown, plain_text, header, footer, meta (JSON)`
- **`exercises`** — exercises, separately from pages:
  `id, unit_id (FK), page_id (FK), label (printed number), instruction,
   content_md, content (JSON items, e.g. individual fill-in sentences),
   type ('fill_blank'|'multiple_choice'|'transform'|'classify'|'open'|...),
   topics (JSON array), cefr, meta (JSON)`
- **`solutions`** — pure record-keeping:
  `id, exercise_id (FK), submitted_by, answer_md, answer (JSON),
   is_correct (NULL-able), score (NULL-able), feedback (NULL-able),
   graded_by (NULL-able), created_at`
  Grading fields are set by the external chatbot, never by DB/pipeline.
- **`exercise_progress`** — SQL view over `solutions`:
  attempts, latest result, best score, derived status per exercise
- **FTS**: FTS5 virtual tables (`trigram` tokenizer) over `pages` and
  `exercises`, kept in sync via triggers

## MCP server (`mcp_server/server.py`, FastMCP)

Tools:

| Tool | Purpose |
|---|---|
| `get_toc` | Units tree with page ranges + progress counts |
| `get_page` | Full page content by pdf_page or book_page |
| `list_exercises` | Filter by unit / topic / type / progress status |
| `get_exercise` | Full exercise content incl. solution history |
| `search` | FTS5 full-text search over pages + exercises |
| `submit_solution` | Pure insert; optional grading fields |
| `get_progress` | Rollup per unit or whole book |

Config via env: `DB_PATH`, `MCP_TRANSPORT` (`stdio` | `streamable-http`),
`MCP_API_KEY` (static bearer check when HTTP), `PORT`.

## Repo layout

```
├── .env / .env.example        # MISTRAL_API_KEY (+ DB_PATH, MCP_* for deploy)
├── textbook.pdf
├── PLAN.md                    # this file
├── pyproject.toml             # uv: mistralai, pydantic, fastmcp
├── db/migrations/0001_init.sql
├── pipeline/{01_ocr,02_structure,03_load}.py + prompts.py
├── data/{ocr,pdftotext,structured}/ + textbook.db   # gitignored
├── mcp_server/server.py
├── Dockerfile + .dockerignore
├── deploy/{docker-compose.yml,Caddyfile}   # the "one package" for Hetzner
└── README.md / AGENTS.md / .gitignore       (+ git init)
```

## Deployment: the "one package" for Hetzner

- **Build-time stays local**: pipeline, PDF, and OCR artifacts never go to the
  VM (`.dockerignore`); only `data/textbook.db` is shipped/mounted
- **Package = repo** with `deploy/docker-compose.yml` containing **2 services**:
  1. `app` — image built from `Dockerfile`: MCP server (streamable-http) +
     static bearer-token check; `textbook.db` as bind-mounted file
     (persists across rebuilds; content updates = scp a new db file)
  2. `caddy` — automatic Let's Encrypt HTTPS, reverse-proxies to `app`
     (requires a domain with an A record pointing at the VM)
- **Deploy = 4 steps**:
  1. `git clone` on the VM
  2. fill `.env` (domain, token)
  3. `docker compose -f deploy/docker-compose.yml up -d`
  4. Register a Mistral Connector (Vibe Work): `server=https://<domain>/mcp`,
     `headers={"Authorization": "Bearer <token>"}`; validate with the
     Connectors Debugger in Mistral Studio
- Why HTTPS: Mistral's cloud calls the MCP server server-to-server; connector
  auth is via static `headers` sent with every request, so the token must not
  travel over plain HTTP

## Milestones

1. **Scaffold** — uv project, git init, migration SQL, `.env.example`,
   README/AGENTS
2. **OCR run** — 118 pages (≈ $0.12); spot-check 3 pages against pdftotext
3. **TOC structuring** — verify extracted units tree against the printed index
4. **Exercise extraction** — pilot on scheda 1, eyeball JSON, then full run
   (pydantic validation + retry on invalid output)
5. **DB load** — sanity checks: row counts, FTS works, TOC queryable
6. **MCP server** — smoke-test every tool via a FastMCP client script
   (both stdio and streamable-http transports)
7. **Deploy assets + docs** — Dockerfile, compose, Caddyfile; README covering
   local run, Hetzner deploy, and Mistral Connector registration

## Cost estimate

- OCR: 118 pages ≈ $0.12
- Structuring: ~300–500k tokens through mistral-medium ≈ < $0.50
- **Total < $1**

## Risks / notes

- Model aliases `mistral-ocr-latest` / `mistral-medium-latest` may drift;
  pin versions later if reproducibility matters
- Printed page numbers are extracted via OCR/LLM; the +2 offset is the fallback
- Exercises spanning page breaks may need manual touch-up of the JSON artifacts
  before loading (artifacts are human-inspectable by design)
- If multi-user or heavy concurrent writes ever become a need: migrate SQLite →
  Postgres (documented upgrade path, small script suffices at this scale)
