# Database schema

SQLite (`data/textbook.db`, WAL mode). Migrations live in `db/migrations/`
and are applied by `pipeline/03_load.py` (tracked in `_schema_migrations`).

## Entity diagram

```
units (topics) ──┐
                 │ parent_id        ┌─────────────┐
                 ▼                  │  sections   │  the printed index entries
units (schede) ────────────────────►│  (93 rows)  │  ("L'imperfetto", p.54)
   │  │  │                          └─────────────┘
   │  │  └──────────────────────────────┬────────┘
   │  │ section_id                      │ section_id
   ▼  ▼                                 ▼
pages (118)                     exercises (150)
   │                                 │
   │ page_id                         │ exercise_id
   └────────────────┐                ▼
                    │            solutions
                    ▼            (append-only,
   exercise_progress (view)        attempts + grading)
   unit_progress (view)
```

## Tables

### `units` — TOC levels 1–2 (topic areas and schede)
| column | notes |
|---|---|
| `slug` | natural key: `s6` = scheda 6, `t:il nome` = topic |
| `parent_id` | scheda → its topic |
| `kind` | `topic` \| `scheda` |
| `number` | printed scheda number (topics: NULL) |
| `book_page_start/end`, `pdf_page_start/end` | computed from pages |

### `sections` — TOC level 3 (the printed index entries)
| column | notes |
|---|---|
| `unit_id` | the scheda it belongs to |
| `title` | as printed, e.g. `Come passare dal maschile al femminile` |
| `kind` | `grammar` \| `vocabulary` (📖 boards like *La famiglia*) |
| `book_page` | start page from the index |

This is the anchor for "what is this page/exercise about": pages and
exercises carry `section_id`. Exercises whose content fits no section
(e.g. cross-cutting vocabulary reviews) have `section_id = NULL`.

### `pages` — all 118 PDF pages
| column | notes |
|---|---|
| `pdf_page` | 1–118, natural key |
| `book_page` | printed number = `pdf_page + 2` (footer-verified) |
| `kind` | `front_matter` \| `toc` \| `lesson` \| `exercises` \| `mixed` |
| `markdown` | Mistral OCR output (structure preserved) |
| `plain_text` | embedded text layer (cross-check) |
| `header` / `footer` | running header (topic or "SCHEDA n"), footer |
| `unit_id`, `section_id` | where this page belongs |

### `exercises` — all 150 exercises
| column | notes |
|---|---|
| `label` | printed number; duplicates → `3`, `3a`, `3b`; unnumbered → `x<pdf_page>-<n>`. Unique per unit. |
| `instruction` | the task text |
| `content_md` | full content as markdown (without the instruction) |
| `content` | JSON: `{"items": [...]}` — the sub-parts (sentences to complete, …) |
| `type` | `fill_blank` \| `multiple_choice` \| `transform` \| `classify` \| `match` \| `order` \| `answer_questions` \| `complete_table` \| `translate` \| `open` \| `other` |
| `topics` | JSON array of **precise** tags, oriented on the printed index, e.g. `["passato prossimo", "scelta dell'ausiliare"]` |
| `cefr` | estimated level, default `A2-B1` |
| `unit_id`, `page_id`, `section_id` | placement |

### `solutions` — append-only attempts (written via MCP `submit_solution`)
| column | notes |
|---|---|
| `answer_md` / `answer` | free text / JSON payload |
| `submitted_by` | agent/user label |
| `is_correct`, `score`, `feedback`, `graded_by` | **grading fields, written by the external chatbot** — NULL = ungraded. This repo never computes them. |
| `created_at` | UTC timestamp |

## Views (the checkmark system)

### `exercise_progress` — per exercise
`attempts`, `last_attempt_at`, `last_is_correct`, `best_score`, and
`status`: `not_started` (no solutions) | `in_progress` (solutions exist,
latest graded one not correct) | `completed` ✔ (latest graded solution is
correct).

### `unit_progress` — per scheda
Counts by status + `attempts` + `last_activity` + **`is_complete` ✔**
(= 1 when every exercise of the scheda is `completed`).
Topic-level completion = all its schede complete (compute client-side or
via `get_progress`).

## Full-text search

`pages_fts`, `exercises_fts`: FTS5 external-content tables, `trigram`
tokenizer (substring matching, no Italian stemming). Synced by triggers,
rebuilt by the loader. Queries need ≥ 3 chars (the MCP `search` tool falls
back to `LIKE` for shorter ones).

## Book structure (from the printed index)

| topic | schede | sections |
|---|---|---|
| IL NOME | 1 IL SIGNIFICATO E LA FORMA (pp. 9–16) · 2 LA STRUTTURA (17–22) | 5 + 4 |
| L'ARTICOLO | 3 (pp. 23–29) | 7 |
| L'AGGETTIVO | 4 L'AGGETTIVO QUALIFICATIVO (30–36) · 5 I GRADI DELL'AGGETTIVO (37–44) | 4 + 5 |
| IL VERBO | 6 LA STRUTTURA E L'INDICATIVO (45–58) · 7 GLI ALTRI MODI DEL VERBO (59–70) | 16 + 15 |
| L'AVVERBIO | 8 (pp. 71–79) | 7 |
| IL PRONOME | 9 (pp. 80–90) | 8 |
| AGGETTIVI E PRONOMI | 10 (pp. 91–102) | 8 |
| LE CONGIUNZIONI | 11 (pp. 103–109) | 5 |
| LE PREPOSIZIONI | 12 (pp. 110–120) | 9 |

93 sections total. Front matter: pp. 1–9 (teacher introduction + index).
