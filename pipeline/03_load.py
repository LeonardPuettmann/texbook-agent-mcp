"""Step 3: load the structured artifacts into the SQLite database.

- Applies db/migrations/*.sql (idempotent)
- Upserts units (by slug), pages (by pdf_page), exercises (by unit+label)
  -> re-running preserves ids, so existing solutions are never lost
- Rebuilds the FTS indexes
- Prints a load summary

Label policy (book numbering is not perfectly consistent):
- empty label           -> synthetic "x<pdf_page>-<k>"
- duplicate within unit -> first keeps "3", later ones become "3b", "3c", ...

Usage: python pipeline/03_load.py [--db PATH] [--prune]
"""
from __future__ import annotations

import argparse
import glob
import json
import sqlite3
from pathlib import Path

from common import (BOOK_PAGE_OFFSET, EXER_DIR, MIGRATIONS, ROOT, STRUCT_DIR,
                    page_markdown, page_plain, read_ocr_raw)

DEFAULT_DB = ROOT / "data" / "textbook.db"


def apply_migrations(con: sqlite3.Connection) -> None:
    con.execute(
        """CREATE TABLE IF NOT EXISTS _schema_migrations (
             name TEXT PRIMARY KEY,
             applied_at TEXT NOT NULL DEFAULT
               (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')))""")
    applied = {r[0] for r in con.execute("SELECT name FROM _schema_migrations")}
    for sql in sorted(MIGRATIONS.glob("*.sql")):
        if sql.name in applied:
            continue
        con.executescript(sql.read_text())
        con.execute("INSERT INTO _schema_migrations (name) VALUES (?)",
                    (sql.name,))
        print(f"[db] applied {sql.name}")


def slugify_topic(title: str) -> str:
    return "t:" + " ".join(title.lower().split())


def load_sections(con: sqlite3.Connection, units: dict,
                  unit_ids: dict[str, int]) -> dict[int, list[dict]]:
    """Upsert sections (third TOC level). Returns unit_id -> [section dicts
    with id], sorted by book_page."""
    by_unit: dict[int, list[dict]] = {}
    for topic in units["units"]:
        for child in topic["children"]:
            uid = unit_ids[f"s{child['number']}"]
            secs = []
            for i, sec in enumerate(child.get("sections", [])):
                con.execute(
                    """INSERT INTO sections (unit_id, title, kind, book_page,
                                            sort_order)
                       VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT(unit_id, title) DO UPDATE SET
                         kind=excluded.kind, book_page=excluded.book_page,
                         sort_order=excluded.sort_order""",
                    (uid, sec["title"], sec.get("kind", "grammar"),
                     sec.get("book_page"), i))
                sid = con.execute(
                    "SELECT id FROM sections WHERE unit_id=? AND title=?",
                    (uid, sec["title"])).fetchone()[0]
                secs.append({"id": sid, "title": sec["title"],
                             "book_page": sec.get("book_page")})
            secs.sort(key=lambda s: (s["book_page"] is None, s["book_page"]))
            by_unit[uid] = secs
    return by_unit


def _section_for_book_page(secs: list[dict],
                           book_page: int | None) -> int | None:
    """Latest section whose start page is <= book_page (else None)."""
    if book_page is None:
        return None
    found = None
    for s in secs:
        if s["book_page"] is not None and s["book_page"] <= book_page:
            found = s["id"]
    return found


def _norm_title(t: str) -> str:
    return " ".join(t.casefold().split()).rstrip("?.")


def load_retag() -> dict[tuple[int, int], dict]:
    path = STRUCT_DIR / "topics.json"
    if not path.exists():
        return {}
    data = json.loads(path.read_text())
    return {(a["pdf_page"], a["pos"]): a for a in data["assignments"]}


def load_units(con: sqlite3.Connection, units: dict) -> dict[str, int]:
    """Upsert topics + schede. Returns slug -> id."""
    ids: dict[str, int] = {}
    sort = 0
    for topic in units["units"]:
        sort += 1
        tslug = slugify_topic(topic["title"])
        con.execute(
            """INSERT INTO units (slug, parent_id, kind, number, title, sort_order)
               VALUES (?, NULL, 'topic', NULL, ?, ?)
               ON CONFLICT(slug) DO UPDATE SET title=excluded.title,
                     sort_order=excluded.sort_order, parent_id=NULL""",
            (tslug, topic["title"], sort))
        tid = con.execute("SELECT id FROM units WHERE slug=?", (tslug,)).fetchone()[0]
        ids[tslug] = tid
        for child in topic["children"]:
            sort += 1
            cslug = f"s{child['number']}"
            con.execute(
                """INSERT INTO units (slug, parent_id, kind, number, title, sort_order)
                   VALUES (?, ?, 'scheda', ?, ?, ?)
                   ON CONFLICT(slug) DO UPDATE SET parent_id=excluded.parent_id,
                         title=excluded.title, number=excluded.number,
                         sort_order=excluded.sort_order""",
                (cslug, tid, child["number"], child["title"], sort))
            ids[cslug] = con.execute("SELECT id FROM units WHERE slug=?",
                                     (cslug,)).fetchone()[0]
    return ids


def load_pages(con: sqlite3.Connection, pages: dict[int, dict],
               unit_ids: dict[str, int],
               sections_by_unit: dict[int, list[dict]]) -> dict[int, int]:
    """Returns pdf_page -> page row id."""
    raw_doc = read_ocr_raw()
    raw = {p["index"] + 1: p for p in raw_doc["pages"]}
    ocr_model = raw_doc.get("model")
    row_ids: dict[int, int] = {}
    for pdf_page in sorted(pages):
        info = pages[pdf_page]
        r = raw.get(pdf_page, {})
        book_page = info.get("book_page") or pdf_page + BOOK_PAGE_OFFSET
        unit_id = unit_ids.get(f"s{info.get('scheda_number')}")
        section_id = (_section_for_book_page(
            sections_by_unit.get(unit_id, []), book_page)
            if unit_id else None)
        meta = {"ocr_model": ocr_model}
        con.execute(
            """INSERT INTO pages (pdf_page, book_page, unit_id, kind,
                                  markdown, plain_text, header, footer, meta,
                                  section_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(pdf_page) DO UPDATE SET
                 book_page=excluded.book_page, unit_id=excluded.unit_id,
                 kind=excluded.kind, markdown=excluded.markdown,
                 plain_text=excluded.plain_text, header=excluded.header,
                 footer=excluded.footer, meta=excluded.meta,
                 section_id=excluded.section_id""",
            (pdf_page, book_page, unit_id, info["kind"],
             page_markdown(pdf_page), page_plain(pdf_page),
             r.get("header") or "", r.get("footer") or "", json.dumps(meta),
             section_id))
        row_ids[pdf_page] = con.execute(
            "SELECT id FROM pages WHERE pdf_page=?", (pdf_page,)).fetchone()[0]
    return row_ids


def update_unit_ranges(con: sqlite3.Connection) -> None:
    con.execute(
        """UPDATE units SET
             pdf_page_start = q.pmin, pdf_page_end = q.pmax,
             book_page_start = q.bmin, book_page_end = q.bmax
           FROM (SELECT unit_id, MIN(pdf_page) pmin, MAX(pdf_page) pmax,
                        MIN(book_page) bmin, MAX(book_page) bmax
                 FROM pages WHERE unit_id IS NOT NULL GROUP BY unit_id) q
           WHERE units.id = q.unit_id""")
    con.execute(
        """UPDATE units SET
             pdf_page_start = (SELECT MIN(pdf_page_start) FROM units c WHERE c.parent_id = units.id),
             pdf_page_end   = (SELECT MAX(pdf_page_end)   FROM units c WHERE c.parent_id = units.id),
             book_page_start= (SELECT MIN(book_page_start)FROM units c WHERE c.parent_id = units.id),
             book_page_end  = (SELECT MAX(book_page_end)  FROM units c WHERE c.parent_id = units.id)
           WHERE kind = 'topic'
             AND EXISTS (SELECT 1 FROM units c WHERE c.parent_id = units.id
                         AND c.pdf_page_start IS NOT NULL)""")


def load_exercises(con: sqlite3.Connection, pages: dict[int, dict],
                   unit_ids: dict[str, int], page_ids: dict[int, int],
                   sections_by_unit: dict[int, list[dict]],
                   retag: dict[tuple[int, int], dict],
                   prune: bool = False) -> tuple[int, list[str]]:
    """Upsert all exercises. Returns (count, warnings).

    Final labels are computed deterministically from the artifacts alone
    (per unit, in pdf_page order), so re-running is idempotent.
    Section/topics come from the retag pass (matched by pdf_page+pos),
    with the page-range section as fallback.
    """
    warnings: list[str] = []
    loaded_keys: set[tuple[int, str]] = set()
    count = 0

    per_unit: dict[int, list[tuple[int, int, dict]]] = {}
    for path in sorted(glob.glob(str(EXER_DIR / "page-*.json"))):
        data = json.loads(Path(path).read_text())
        pdf_page = data["pdf_page"]
        if pdf_page not in page_ids:
            continue
        unit_id = unit_ids.get(f"s{data.get('scheda_number')}")
        if unit_id is None:
            if data["exercises"]:
                warnings.append(f"page {pdf_page}: no unit, "
                                f"skipped {len(data['exercises'])} exercises")
            continue
        per_unit.setdefault(unit_id, []).extend(
            (pdf_page, pos, e) for pos, e in enumerate(data["exercises"]))

    for unit_id, items in per_unit.items():
        secs = sections_by_unit.get(unit_id, [])
        sec_by_title = {_norm_title(s["title"]): s["id"] for s in secs}
        used: set[str] = set()
        unnumbered: dict[int, int] = {}
        for pdf_page, pos, e in items:
            label = (e.get("label") or "").strip()
            if not label:
                unnumbered[pdf_page] = unnumbered.get(pdf_page, 0) + 1
                label = f"x{pdf_page}-{unnumbered[pdf_page]}"
            if label in used:
                base, k = label, 0
                while label in used:
                    k += 1
                    label = f"{base}{chr(ord('a') + k - 1)}"
                warnings.append(f"unit {unit_id}: label '{base}' "
                                f"duplicated -> '{label}'")
            used.add(label)
            loaded_keys.add((unit_id, label))

            book_page = pages[pdf_page].get("book_page") \
                or pdf_page + BOOK_PAGE_OFFSET
            tag = retag.get((pdf_page, pos))
            if tag:
                # explicit retag record: honor its section decision
                # (a null section means "no index section fits")
                section_id = None
                if tag.get("section"):
                    section_id = sec_by_title.get(_norm_title(tag["section"]))
                    if section_id is None:
                        warnings.append(
                            f"unit {unit_id} p{pdf_page}: retag section "
                            f"'{tag['section']}' not found in index")
                topics = tag.get("topics") or e.get("topics", [])
            else:
                # no retag record: fall back to the page-range section
                section_id = _section_for_book_page(secs, book_page)
                topics = e.get("topics", [])

            con.execute(
                """INSERT INTO exercises
                     (unit_id, page_id, label, instruction, content_md,
                      content, type, topics, cefr, meta, section_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '{}', ?)
                   ON CONFLICT(unit_id, label) DO UPDATE SET
                     page_id=excluded.page_id, instruction=excluded.instruction,
                     content_md=excluded.content_md, content=excluded.content,
                     type=excluded.type, topics=excluded.topics,
                     cefr=excluded.cefr, section_id=excluded.section_id""",
                (unit_id, page_ids[pdf_page], label,
                 e.get("instruction", ""), e.get("content_md", ""),
                 json.dumps({"items": e.get("items", [])}, ensure_ascii=False),
                 e.get("type", "other"),
                 json.dumps(topics, ensure_ascii=False),
                 e.get("cefr", "A2-B1"), section_id))
            count += 1

    if prune:
        orphans = con.execute(
            "SELECT id, unit_id, label FROM exercises").fetchall()
        for oid, uid, label in orphans:
            if (uid, label) in loaded_keys:
                continue
            n_sol = con.execute(
                "SELECT COUNT(*) FROM solutions WHERE exercise_id=?",
                (oid,)).fetchone()[0]
            if n_sol:
                warnings.append(f"kept orphaned exercise {uid}/{label}: "
                                f"has {n_sol} solutions")
            else:
                con.execute("DELETE FROM exercises WHERE id=?", (oid,))
                warnings.append(f"pruned orphaned exercise {uid}/{label}")
    return count, warnings


def rebuild_fts(con: sqlite3.Connection) -> None:
    con.execute("INSERT INTO pages_fts(pages_fts) VALUES('rebuild')")
    con.execute("INSERT INTO exercises_fts(exercises_fts) VALUES('rebuild')")


def summary(con: sqlite3.Connection) -> None:
    print("\n===== LOAD SUMMARY =====")
    for table in ["units", "sections", "pages", "exercises", "solutions"]:
        n = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        print(f"  {table:<12} {n}")
    print("\n  exercises per scheda:")
    for title, n in con.execute(
            """SELECT u.title || ' (' || u.number || ')', COUNT(e.id)
               FROM units u JOIN exercises e ON e.unit_id = u.id
               GROUP BY u.id ORDER BY u.number"""):
        print(f"    {title:<35} {n}")
    fts = con.execute(
        "SELECT COUNT(*) FROM exercises_fts").fetchone()[0]
    print(f"\n  FTS rows (exercises): {fts}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--prune", action="store_true",
                    help="delete exercises that vanished from artifacts "
                         "(only if they have no solutions)")
    args = ap.parse_args()

    units = json.loads((STRUCT_DIR / "units.json").read_text())
    pages = {p["pdf_page"]: p
             for p in json.loads((STRUCT_DIR / "pages.json").read_text())["pages"]}

    Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(args.db)
    con.execute("PRAGMA foreign_keys = ON")
    with con:
        apply_migrations(con)
        unit_ids = load_units(con, units)
        sections_by_unit = load_sections(con, units, unit_ids)
        page_ids = load_pages(con, pages, unit_ids, sections_by_unit)
        update_unit_ranges(con)
        retag = load_retag()
        n, warnings = load_exercises(con, pages, unit_ids, page_ids,
                                     sections_by_unit, retag,
                                     prune=args.prune)
        rebuild_fts(con)
    for w in warnings:
        print(f"[warn] {w}")
    print(f"[load] upserted {n} exercises")
    summary(con)
    con.close()


if __name__ == "__main__":
    main()
