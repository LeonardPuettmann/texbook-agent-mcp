"""Smoke test: exercise every MCP tool over stdio, then verify the
streamable-http transport + bearer auth with raw HTTP checks.

Usage: uv run python scripts/smoke_test.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from fastmcp import Client

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "mcp_server" / "server.py"
DB = ROOT / "data" / "textbook.db"
HTTP_PORT = 8137

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        failures.append(name)


def data_of(result) -> object:
    """FastMCP CallToolResult -> parsed JSON payload."""
    if result.data is not None:
        return result.data
    return json.loads(result.content[0].text)


async def test_stdio() -> None:
    print("== stdio transport ==")
    async with Client(str(SERVER)) as client:
        toc = data_of(await client.call_tool("get_toc", {}))
        check("get_toc", isinstance(toc, list) and len(toc) >= 9
              and toc[0]["schede"], f"{len(toc)} topics")
        first_scheda = toc[0]["schede"][0]
        check("get_toc sections+checkmark",
              len(first_scheda["sections"]) > 0
              and "book_page" in first_scheda["sections"][0]
              and first_scheda["is_complete"] is False,
              f"{len(first_scheda['sections'])} sections in scheda 1")

        page = data_of(await client.call_tool("get_page", {"pdf_page": 115}))
        check("get_page", page["book_page"] == 117 and "preposiz" in
              page["markdown"].lower(), f"pdf 115 -> book {page['book_page']}")

        exs = data_of(await client.call_tool(
            "list_exercises", {"scheda": first_scheda["number"]}))
        check("list_exercises(scheda)", len(exs) == first_scheda["exercise_count"],
              f"{len(exs)} exercises")
        exs2 = data_of(await client.call_tool(
            "list_exercises", {"topic": "preposizioni", "type": "fill_blank"}))
        check("list_exercises(filters)", len(exs2) > 0, f"{len(exs2)} matches")
        exs3 = data_of(await client.call_tool(
            "list_exercises", {"section": "imperfetto"}))
        check("list_exercises(section)",
              len(exs3) > 0 and all("mperfetto" in (e["section"] or "")
                                    for e in exs3), f"{len(exs3)} matches")

        ex = data_of(await client.call_tool("get_exercise",
                                            {"exercise_id": exs[0]["id"]}))
        check("get_exercise", bool(ex["instruction"]) and "content" in ex
              and ex["progress"]["status"] == "not_started")

        hits = data_of(await client.call_tool("search",
                                              {"query": "preposizioni"}))
        check("search", len(hits["exercises"]) > 0 and len(hits["pages"]) > 0,
              f"{len(hits['exercises'])} exercises, {len(hits['pages'])} pages")

        prog0 = data_of(await client.call_tool("get_progress", {}))
        check("get_progress(initial)",
              prog0["total"]["exercises"] == 150
              and prog0["total"]["not_started"] == 150)

        sol = data_of(await client.call_tool("submit_solution", {
            "exercise_id": exs[0]["id"],
            "answer_md": "smoke test answer",
            "submitted_by": "smoke_test",
            "is_correct": True,
            "score": 1.0,
            "feedback": "auto-graded by smoke test",
            "graded_by": "smoke_test",
        }))
        check("submit_solution", sol["id"] is not None
              and sol["progress"]["attempts"] == 1
              and sol["progress"]["status"] == "completed")

        prog1 = data_of(await client.call_tool(
            "get_progress", {"scheda": first_scheda["number"]}))
        check("get_progress(after submit)",
              prog1["total"]["completed"] == 1
              and "schede_complete" in prog1["total"])

        # cleanup: remove the test solution directly from the db
        con = sqlite3.connect(DB)
        con.execute("DELETE FROM solutions WHERE submitted_by='smoke_test'")
        con.commit()
        n = con.execute("SELECT COUNT(*) FROM solutions").fetchone()[0]
        con.close()
        check("cleanup", n == 0)


def _http(path: str, token: str | None, body: bytes | None = None,
          headers: dict | None = None) -> tuple[int, bytes]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{HTTP_PORT}{path}", data=body,
        headers=headers or {}, method="POST" if body else "GET")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_http() -> None:
    print("== streamable-http transport (bearer auth) ==")
    env = dict(os.environ)
    env.update({"MCP_TRANSPORT": "streamable-http", "PORT": str(HTTP_PORT),
                "MCP_API_KEY": "smoketoken"})
    proc = subprocess.Popen(
        [sys.executable, str(SERVER)], env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):  # wait for readiness
            try:
                code, _ = _http("/health", None)
                if code == 200:
                    break
            except OSError:
                time.sleep(0.2)
        else:
            check("http startup", False, "server did not come up")
            return
        check("http startup + public /health", True)

        code, _ = _http("/mcp", None, body=b"{}",
                        headers={"Content-Type": "application/json"})
        check("auth rejects missing token", code == 401, f"got {code}")

        init = json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                       "clientInfo": {"name": "smoke", "version": "0"}},
        }).encode()
        code, body = _http("/mcp", "smoketoken", body=init, headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream"})
        ok = code == 200 and (b"textbook" in body or b"protocolVersion" in body)
        check("MCP initialize with token", ok, f"got {code}")
    finally:
        proc.terminate()
        proc.wait(timeout=10)


if __name__ == "__main__":
    asyncio.run(test_stdio())
    test_http()
    print()
    if failures:
        print(f"{len(failures)} FAILURES: {failures}")
        sys.exit(1)
    print("ALL SMOKE TESTS PASSED")
