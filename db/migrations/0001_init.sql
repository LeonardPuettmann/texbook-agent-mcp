-- textbook-agent-mcp: initial SQLite schema
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------------------
-- units: the TOC tree (topic areas like "IL NOME" contain numbered schede)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS units (
  id              INTEGER PRIMARY KEY,
  slug            TEXT NOT NULL UNIQUE,        -- 's3' for scheda 3, 't:il nome' for topics
  parent_id       INTEGER REFERENCES units(id) ON DELETE SET NULL,
  kind            TEXT NOT NULL CHECK (kind IN ('topic', 'scheda')),
  number          INTEGER,                     -- scheda number (NULL for topics)
  title           TEXT NOT NULL,
  sort_order      INTEGER NOT NULL DEFAULT 0,
  book_page_start INTEGER,
  book_page_end   INTEGER,
  pdf_page_start  INTEGER,
  pdf_page_end    INTEGER
);

-- ---------------------------------------------------------------------------
-- pages: full content of every PDF page
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS pages (
  id         INTEGER PRIMARY KEY,
  pdf_page   INTEGER NOT NULL UNIQUE,
  book_page  INTEGER,
  unit_id    INTEGER REFERENCES units(id) ON DELETE SET NULL,
  kind       TEXT NOT NULL DEFAULT 'lesson'
             CHECK (kind IN ('front_matter', 'toc', 'lesson', 'exercises', 'mixed')),
  markdown   TEXT NOT NULL DEFAULT '',   -- OCR markdown (structure preserved)
  plain_text TEXT NOT NULL DEFAULT '',   -- pdftotext cross-check / FTS
  header     TEXT NOT NULL DEFAULT '',
  footer     TEXT NOT NULL DEFAULT '',
  meta       TEXT NOT NULL DEFAULT '{}'  -- JSON
);

-- ---------------------------------------------------------------------------
-- exercises: every exercise, separately from pages
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS exercises (
  id          INTEGER PRIMARY KEY,
  unit_id     INTEGER NOT NULL REFERENCES units(id) ON DELETE CASCADE,
  page_id     INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
  label       TEXT NOT NULL,             -- printed number ('7'), synthetic if unnumbered
  instruction TEXT NOT NULL DEFAULT '',
  content_md  TEXT NOT NULL DEFAULT '',
  content     TEXT NOT NULL DEFAULT '{}',-- JSON: {items: [...]} structured sub-parts
  type        TEXT NOT NULL DEFAULT 'other',
  topics      TEXT NOT NULL DEFAULT '[]',-- JSON array, e.g. ["nomi", "genere"]
  cefr        TEXT NOT NULL DEFAULT 'A2-B1',
  meta        TEXT NOT NULL DEFAULT '{}',
  UNIQUE (unit_id, label)
);
CREATE INDEX IF NOT EXISTS idx_exercises_page ON exercises(page_id);

-- ---------------------------------------------------------------------------
-- solutions: pure record-keeping. Grading fields are written by the external
-- chatbot, never by the pipeline or the MCP server.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS solutions (
  id           INTEGER PRIMARY KEY,
  exercise_id  INTEGER NOT NULL REFERENCES exercises(id) ON DELETE CASCADE,
  submitted_by TEXT NOT NULL DEFAULT 'unknown',
  answer_md    TEXT,
  answer       TEXT,                     -- JSON
  is_correct   INTEGER,                  -- NULL = ungraded, 0/1
  score        REAL,
  feedback     TEXT,
  graded_by    TEXT,
  created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX IF NOT EXISTS idx_solutions_exercise ON solutions(exercise_id, created_at);

-- ---------------------------------------------------------------------------
-- exercise_progress: derived view over solutions
-- ---------------------------------------------------------------------------
CREATE VIEW IF NOT EXISTS exercise_progress AS
SELECT
  e.id        AS exercise_id,
  e.unit_id   AS unit_id,
  e.label     AS label,
  e.type      AS type,
  COUNT(s.id) AS attempts,
  MAX(s.created_at) AS last_attempt_at,
  (SELECT s2.is_correct FROM solutions s2
    WHERE s2.exercise_id = e.id AND s2.is_correct IS NOT NULL
    ORDER BY s2.created_at DESC LIMIT 1) AS last_is_correct,
  (SELECT MAX(s3.score) FROM solutions s3
    WHERE s3.exercise_id = e.id) AS best_score,
  CASE
    WHEN COUNT(s.id) = 0 THEN 'not_started'
    WHEN COALESCE((SELECT s4.is_correct FROM solutions s4
                    WHERE s4.exercise_id = e.id AND s4.is_correct IS NOT NULL
                    ORDER BY s4.created_at DESC LIMIT 1), 0) = 1 THEN 'completed'
    ELSE 'in_progress'
  END AS status
FROM exercises e
LEFT JOIN solutions s ON s.exercise_id = e.id
GROUP BY e.id;

-- ---------------------------------------------------------------------------
-- Full-text search (FTS5, trigram tokenizer -> substring matching works
-- without Italian stemming). External-content tables synced by triggers.
-- ---------------------------------------------------------------------------
CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts
  USING fts5(plain_text, markdown,
             content='pages', content_rowid='id', tokenize='trigram');

CREATE TRIGGER IF NOT EXISTS pages_ai AFTER INSERT ON pages BEGIN
  INSERT INTO pages_fts(rowid, plain_text, markdown)
  VALUES (new.id, new.plain_text, new.markdown);
END;
CREATE TRIGGER IF NOT EXISTS pages_ad AFTER DELETE ON pages BEGIN
  INSERT INTO pages_fts(pages_fts, rowid, plain_text, markdown)
  VALUES ('delete', old.id, old.plain_text, old.markdown);
END;
CREATE TRIGGER IF NOT EXISTS pages_au AFTER UPDATE ON pages BEGIN
  INSERT INTO pages_fts(pages_fts, rowid, plain_text, markdown)
  VALUES ('delete', old.id, old.plain_text, old.markdown);
  INSERT INTO pages_fts(rowid, plain_text, markdown)
  VALUES (new.id, new.plain_text, new.markdown);
END;

CREATE VIRTUAL TABLE IF NOT EXISTS exercises_fts
  USING fts5(instruction, content_md,
             content='exercises', content_rowid='id', tokenize='trigram');

CREATE TRIGGER IF NOT EXISTS exercises_ai AFTER INSERT ON exercises BEGIN
  INSERT INTO exercises_fts(rowid, instruction, content_md)
  VALUES (new.id, new.instruction, new.content_md);
END;
CREATE TRIGGER IF NOT EXISTS exercises_ad AFTER DELETE ON exercises BEGIN
  INSERT INTO exercises_fts(exercises_fts, rowid, instruction, content_md)
  VALUES ('delete', old.id, old.instruction, old.content_md);
END;
CREATE TRIGGER IF NOT EXISTS exercises_au AFTER UPDATE ON exercises BEGIN
  INSERT INTO exercises_fts(exercises_fts, rowid, instruction, content_md)
  VALUES ('delete', old.id, old.instruction, old.content_md);
  INSERT INTO exercises_fts(rowid, instruction, content_md)
  VALUES (new.id, new.instruction, new.content_md);
END;
