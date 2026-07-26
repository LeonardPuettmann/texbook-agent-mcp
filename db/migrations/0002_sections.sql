-- sections: the third TOC level (index entries inside a scheda, e.g.
-- "Come passare dal maschile al femminile ... 12"). Gives every page and
-- exercise a precise "what is this about" anchor.
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS sections (
  id         INTEGER PRIMARY KEY,
  unit_id    INTEGER NOT NULL REFERENCES units(id) ON DELETE CASCADE,
  title      TEXT NOT NULL,
  kind       TEXT NOT NULL DEFAULT 'grammar'
             CHECK (kind IN ('grammar', 'vocabulary')),
  book_page  INTEGER,                      -- start page from the printed index
  sort_order INTEGER NOT NULL DEFAULT 0,
  UNIQUE (unit_id, title)
);

ALTER TABLE pages ADD COLUMN section_id INTEGER REFERENCES sections(id) ON DELETE SET NULL;
ALTER TABLE exercises ADD COLUMN section_id INTEGER REFERENCES sections(id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS idx_sections_unit ON sections(unit_id, sort_order);

-- ---------------------------------------------------------------------------
-- unit_progress: per-scheda rollup with a checkmark (is_complete = 1 when
-- every exercise of the unit is completed)
-- ---------------------------------------------------------------------------
CREATE VIEW IF NOT EXISTS unit_progress AS
SELECT
  u.id       AS unit_id,
  u.kind     AS kind,
  u.number   AS number,
  u.title    AS title,
  u.parent_id AS parent_id,
  COUNT(p.exercise_id) AS exercises,
  SUM(CASE WHEN p.status = 'completed'   THEN 1 ELSE 0 END) AS completed,
  SUM(CASE WHEN p.status = 'in_progress' THEN 1 ELSE 0 END) AS in_progress,
  SUM(CASE WHEN p.status = 'not_started' THEN 1 ELSE 0 END) AS not_started,
  SUM(p.attempts)                       AS attempts,
  MAX(p.last_attempt_at)                AS last_activity,
  CASE WHEN COUNT(p.exercise_id) > 0
            AND SUM(CASE WHEN p.status = 'completed' THEN 1 ELSE 0 END)
                = COUNT(p.exercise_id)
       THEN 1 ELSE 0 END                AS is_complete
FROM units u
JOIN exercise_progress p ON p.unit_id = u.id
GROUP BY u.id;
