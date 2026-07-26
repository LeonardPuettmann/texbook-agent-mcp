"""MCP server exposing the textbook database.

Tools: get_toc, get_page, list_exercises, get_exercise, search,
       submit_solution, get_progress.

Transports (env MCP_TRANSPORT):
  stdio           local use (default)
  streamable-http network use; requires MCP_API_KEY bearer token if set

Env: DB_PATH (default <repo>/data/textbook.db), PORT (default 8000),
     MCP_API_KEY (static bearer token for HTTP), MCP_TRANSPORT.
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Literal

from fastmcp import FastMCP

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get("DB_PATH", ROOT / "data" / "textbook.db"))
TRANSPORT = os.environ.get("MCP_TRANSPORT", "stdio")
API_KEY = os.environ.get("MCP_API_KEY", "")
PORT = int(os.environ.get("PORT", "8000"))

mcp = FastMCP(
    "textbook",
    instructions=(
        "Database of the Italian textbook 'Italiano facile' (CEFR A2-B1). "
        "Structure: topic areas contain numbered 'schede' (worksheets); each "
        "scheda has pages and numbered exercises. Use get_toc to orient "
        "yourself, list_exercises/get_exercise to work on exercises, "
        "submit_solution to record a student's answer (optionally with your "
        "grading), and get_progress to see what has been done."),
)


# ---------------------------------------------------------------------------
# db helpers
# ---------------------------------------------------------------------------
def db() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA busy_timeout = 5000")
    return con


def rows(cur: sqlite3.Cursor) -> list[dict[str, Any]]:
    return [dict(r) for r in cur.fetchall()]


def _exercise_brief(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["topics"] = json.loads(d.get("topics") or "[]")
    return d


# ---------------------------------------------------------------------------
# tools
# ---------------------------------------------------------------------------
@mcp.tool
def get_toc() -> list[dict[str, Any]]:
    """Table of contents: topic areas with their schede (number, title,
    book/PDF page ranges) plus exercise counts and progress per scheda."""
    con = db()
    out = []
    topics = con.execute(
        "SELECT * FROM units WHERE kind='topic' ORDER BY sort_order").fetchall()
    for t in topics:
        children = rows(con.execute(
            """SELECT u.id, u.number, u.title,
                      u.book_page_start, u.book_page_end,
                      u.pdf_page_start, u.pdf_page_end,
                      (SELECT COUNT(*) FROM exercises e WHERE e.unit_id = u.id)
                        AS exercise_count,
                      (SELECT COUNT(*) FROM exercise_progress p
                        WHERE p.unit_id = u.id AND p.status = 'completed')
                        AS completed_count
               FROM units u WHERE u.parent_id = ? ORDER BY u.number""",
            (t["id"],)))
        out.append({
            "topic": t["title"],
            "book_pages": [t["book_page_start"], t["book_page_end"]],
            "schede": children,
        })
    con.close()
    return out


@mcp.tool
def get_page(pdf_page: int | None = None,
             book_page: int | None = None) -> dict[str, Any]:
    """Full content of one book page (OCR markdown). Look it up by PDF page
    or by printed book page."""
    if pdf_page is None and book_page is None:
        raise ValueError("pass pdf_page or book_page")
    con = db()
    if pdf_page is not None:
        r = con.execute("SELECT * FROM pages WHERE pdf_page=?",
                        (pdf_page,)).fetchone()
    else:
        r = con.execute("SELECT * FROM pages WHERE book_page=?",
                        (book_page,)).fetchone()
    con.close()
    if r is None:
        raise ValueError("page not found")
    d = dict(r)
    d["unit"] = _unit_label(d.pop("unit_id"))
    d.pop("meta", None)
    return d


def _unit_label(unit_id: int | None) -> str | None:
    if unit_id is None:
        return None
    con = db()
    r = con.execute("SELECT kind, number, title FROM units WHERE id=?",
                    (unit_id,)).fetchone()
    con.close()
    if r is None:
        return None
    return (f"scheda {r['number']}: {r['title']}" if r["kind"] == "scheda"
            else r["title"])


@mcp.tool
def list_exercises(
    scheda: int | None = None,
    topic: str | None = None,
    type: str | None = None,
    status: Literal["not_started", "in_progress", "completed"] | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """List exercises (brief). Filters: scheda number, topic substring
    (e.g. 'preposizioni'), exercise type, progress status."""
    con = db()
    q = """SELECT e.id, e.unit_id, u.number AS scheda, e.label, e.type,
                  e.cefr, e.topics, e.instruction, p.status, p.attempts
           FROM exercises e
           JOIN units u ON u.id = e.unit_id
           LEFT JOIN exercise_progress p ON p.exercise_id = e.id
           WHERE 1=1"""
    args: list[Any] = []
    if scheda is not None:
        q += " AND u.number = ?"
        args.append(scheda)
    if topic:
        q += (" AND EXISTS (SELECT 1 FROM json_each(e.topics) je "
              "WHERE je.value LIKE ?)")
        args.append(f"%{topic}%")
    if type:
        q += " AND e.type = ?"
        args.append(type)
    if status:
        q += " AND p.status = ?"
        args.append(status)
    q += " ORDER BY u.number, e.label LIMIT ?"
    args.append(limit)
    out = [_exercise_brief(r) for r in con.execute(q, args).fetchall()]
    con.close()
    return out


@mcp.tool
def get_exercise(exercise_id: int) -> dict[str, Any]:
    """Full exercise: instruction, content (markdown + structured items),
    metadata, source page, and the history of submitted solutions."""
    con = db()
    r = con.execute("SELECT * FROM exercises WHERE id=?",
                    (exercise_id,)).fetchone()
    if r is None:
        con.close()
        raise ValueError(f"exercise {exercise_id} not found")
    d = dict(r)
    d["topics"] = json.loads(d["topics"] or "[]")
    d["content"] = json.loads(d["content"] or "{}")
    d["unit"] = _unit_label(d["unit_id"])
    page = con.execute(
        "SELECT pdf_page, book_page FROM pages WHERE id=?",
        (d["page_id"],)).fetchone()
    d["page"] = dict(page) if page else None
    d["solutions"] = rows(con.execute(
        """SELECT id, submitted_by, answer_md, answer, is_correct, score,
                  feedback, graded_by, created_at
           FROM solutions WHERE exercise_id=? ORDER BY created_at DESC""",
        (exercise_id,)))
    d["progress"] = dict(con.execute(
        "SELECT * FROM exercise_progress WHERE exercise_id=?",
        (exercise_id,)).fetchone())
    con.close()
    return d


def _snippet(text: str, query: str, width: int = 160) -> str:
    i = text.lower().find(query.lower())
    if i < 0:
        return text[:width]
    a = max(0, i - width // 2)
    b = min(len(text), i + len(query) + width // 2)
    return ("…" if a else "") + text[a:b] + ("…" if b < len(text) else "")


@mcp.tool
def search(query: str, limit: int = 10) -> dict[str, list[dict[str, Any]]]:
    """Full-text search over all pages and exercises (Italian). Returns
    matches with a context snippet and references."""
    query = query.strip()
    if not query:
        raise ValueError("empty query")
    con = db()
    out: dict[str, list[dict[str, Any]]] = {"pages": [], "exercises": []}
    if len(query) >= 3:
        match = '"' + query.replace('"', '""') + '"'
        page_rows = con.execute(
            "SELECT rowid FROM pages_fts WHERE pages_fts MATCH ? LIMIT ?",
            (match, limit)).fetchall()
        ex_rows = con.execute(
            "SELECT rowid FROM exercises_fts WHERE exercises_fts MATCH ? LIMIT ?",
            (match, limit)).fetchall()
    else:  # trigram needs >= 3 chars; fall back to LIKE
        like = f"%{query}%"
        page_rows = con.execute(
            "SELECT id AS rowid FROM pages WHERE markdown LIKE ? LIMIT ?",
            (like, limit)).fetchall()
        ex_rows = con.execute(
            """SELECT id AS rowid FROM exercises
               WHERE instruction LIKE ? OR content_md LIKE ? LIMIT ?""",
            (like, like, limit)).fetchall()
    for r in page_rows:
        p = con.execute(
            "SELECT pdf_page, book_page, kind, markdown FROM pages WHERE id=?",
            (r["rowid"],)).fetchone()
        out["pages"].append({
            "pdf_page": p["pdf_page"], "book_page": p["book_page"],
            "kind": p["kind"], "snippet": _snippet(p["markdown"], query)})
    for r in ex_rows:
        e = con.execute(
            """SELECT e.id, u.number AS scheda, e.label, e.instruction,
                      e.content_md
               FROM exercises e JOIN units u ON u.id = e.unit_id
               WHERE e.id=?""", (r["rowid"],)).fetchone()
        out["exercises"].append({
            "exercise_id": e["id"], "scheda": e["scheda"], "label": e["label"],
            "instruction": e["instruction"],
            "snippet": _snippet(e["instruction"] + "\n" + e["content_md"],
                                query)})
    con.close()
    return out


@mcp.tool
def submit_solution(
    exercise_id: int,
    answer_md: str | None = None,
    answer: Any | None = None,
    submitted_by: str = "unknown",
    is_correct: bool | None = None,
    score: float | None = None,
    feedback: str | None = None,
    graded_by: str | None = None,
) -> dict[str, Any]:
    """Record a solution attempt for an exercise. The server only stores
    data: grading (is_correct/score/feedback) is whatever the caller
    provides; leave them out to record an ungraded submission."""
    con = db()
    exists = con.execute("SELECT 1 FROM exercises WHERE id=?",
                         (exercise_id,)).fetchone()
    if not exists:
        con.close()
        raise ValueError(f"exercise {exercise_id} not found")
    cur = con.execute(
        """INSERT INTO solutions
             (exercise_id, submitted_by, answer_md, answer,
              is_correct, score, feedback, graded_by)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (exercise_id, submitted_by, answer_md,
         json.dumps(answer, ensure_ascii=False) if answer is not None else None,
         None if is_correct is None else int(is_correct),
         score, feedback, graded_by))
    con.commit()
    new_id = cur.lastrowid
    row = dict(con.execute("SELECT * FROM solutions WHERE id=?",
                           (new_id,)).fetchone())
    row["progress"] = dict(con.execute(
        "SELECT * FROM exercise_progress WHERE exercise_id=?",
        (exercise_id,)).fetchone())
    con.close()
    return row


@mcp.tool
def get_progress(scheda: int | None = None) -> dict[str, Any]:
    """Progress rollup: per scheda (or the whole book when scheda is given)
    counts of exercises by status, attempts, and recent activity."""
    con = db()
    q = """SELECT u.number AS scheda, u.title,
                  COUNT(*) AS exercises,
                  SUM(CASE WHEN p.status = 'completed' THEN 1 ELSE 0 END)
                    AS completed,
                  SUM(CASE WHEN p.status = 'in_progress' THEN 1 ELSE 0 END)
                    AS in_progress,
                  SUM(CASE WHEN p.status = 'not_started' THEN 1 ELSE 0 END)
                    AS not_started,
                  SUM(p.attempts) AS attempts,
                  MAX(p.last_attempt_at) AS last_activity
           FROM exercise_progress p JOIN units u ON u.id = p.unit_id"""
    args: list[Any] = []
    if scheda is not None:
        q += " WHERE u.number = ?"
        args.append(scheda)
    q += " GROUP BY u.id ORDER BY u.number"
    per_scheda = rows(con.execute(q, args))
    total = {
        "exercises": sum(r["exercises"] for r in per_scheda),
        "completed": sum(r["completed"] for r in per_scheda),
        "in_progress": sum(r["in_progress"] for r in per_scheda),
        "not_started": sum(r["not_started"] for r in per_scheda),
        "attempts": sum(r["attempts"] or 0 for r in per_scheda),
    }
    con.close()
    return {"total": total, "per_scheda": per_scheda}


# ---------------------------------------------------------------------------
# entrypoint: stdio (default) or streamable-http with optional bearer auth
# ---------------------------------------------------------------------------
class _BearerAuth:
    """Pure-ASGI middleware: require `Authorization: Bearer <token>`.
    /health is always public (for uptime checks behind a proxy)."""

    def __init__(self, app, token: str):
        self.app = app
        self.token = token

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope.get("path") == "/health":
            await _plain(send, 200, b"ok")
            return
        headers = dict(scope.get("headers") or [])
        auth = headers.get(b"authorization", b"").decode(errors="replace")
        if auth != f"Bearer {self.token}":
            await _plain(send, 401, b'{"error":"unauthorized"}',
                         content_type=b"application/json")
            return
        await self.app(scope, receive, send)


async def _plain(send, status: int, body: bytes,
                 content_type: bytes = b"text/plain") -> None:
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", content_type)]})
    await send({"type": "http.response.body", "body": body})


def main() -> None:
    if TRANSPORT in ("streamable-http", "http"):
        import uvicorn
        middleware = []
        if API_KEY:
            from starlette.middleware import Middleware
            middleware.append(Middleware(_BearerAuth, token=API_KEY))
        app = mcp.http_app(path="/mcp", middleware=middleware)
        print(f"[mcp] serving streamable-http on 0.0.0.0:{PORT}/mcp "
              f"(auth: {'bearer' if API_KEY else 'none'})")
        uvicorn.run(app, host="0.0.0.0", port=PORT)
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
