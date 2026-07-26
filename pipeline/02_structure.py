"""Step 2: structure the OCR output with mistral-medium.

Subcommands:
  toc        reconstruct the units tree from the INDICE pages
             -> data/structured/units.json
  classify   classify every page (kind, book_page, scheda_number)
             -> data/structured/pages.json
  extract    extract exercises per page
             -> data/structured/exercises/page-NNN.json

Usage:
  python pipeline/02_structure.py toc [--force]
  python pipeline/02_structure.py classify [--force] [--batch 6]
  python pipeline/02_structure.py extract [--force] [--scheda N]
"""
from __future__ import annotations

import argparse
import json
import sys

from pydantic import ValidationError

from common import (EXER_DIR, STRUCT_DIR, chat_json, ocr_page_count,
                    page_markdown, page_plain, read_ocr_raw)
from models import PageBatch, PageExercises, Toc
from prompts import (CLASSIFY_SYSTEM, CLASSIFY_USER, EXTRACT_SYSTEM,
                     EXTRACT_USER, TOC_SYSTEM, TOC_USER)

MAX_MD_CHARS = 3000  # per-page markdown cap for the classification pass


def _toc_entry_lines(md: str) -> int:
    """Count index-like lines: dotted leaders ending in a page number."""
    import re
    return len(re.findall(r"\.{3,}\s*\d+\s*$", md, flags=re.MULTILINE))


def _find_toc_pages(n: int) -> list[int]:
    """The page containing 'INDICE' plus following continuation pages
    (they still consist mostly of dotted index entries)."""
    start = next((p for p in range(1, n + 1)
                  if "INDICE" in page_markdown(p).upper()), None)
    if start is None:
        return []
    pages = [start]
    p = start + 1
    while p <= n and _toc_entry_lines(page_markdown(p)) >= 3:
        pages.append(p)
        p += 1
    return pages


# ---------------------------------------------------------------------------
# toc
# ---------------------------------------------------------------------------
def run_toc(force: bool = False) -> None:
    out = STRUCT_DIR / "units.json"
    if out.exists() and not force:
        print(f"[toc] skip: {out} exists (use --force to redo)")
        return
    STRUCT_DIR.mkdir(parents=True, exist_ok=True)

    n = ocr_page_count()
    toc_pages = _find_toc_pages(n)
    if not toc_pages:
        raise SystemExit("[toc] no INDICE pages found in OCR output")
    print(f"[toc] INDICE found on pdf pages: {toc_pages}")

    toc_md = "\n\n".join(
        f"--- pdf page {p} ---\n{page_markdown(p)}" for p in toc_pages
    )
    raw = chat_json(TOC_SYSTEM, TOC_USER.format(toc_markdown=toc_md),
                    max_tokens=4000)
    try:
        toc = Toc.model_validate(raw)
    except ValidationError as e:
        raise SystemExit(f"[toc] validation failed: {e}\nraw: {raw}")

    data = toc.model_dump()
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    n_schede = sum(len(u["children"]) for u in data["units"])
    print(f"[toc] {len(data['units'])} topics, {n_schede} schede -> {out}")
    for u in data["units"]:
        kids = ", ".join(str(c["number"]) for c in u["children"])
        print(f"      {u['title']:<20} schede: {kids}")


def load_units() -> dict:
    return json.loads((STRUCT_DIR / "units.json").read_text())


def flat_schede(units: dict) -> list[dict]:
    """Flat list of schede with their topic title, in order."""
    out = []
    for topic in units["units"]:
        for child in topic["children"]:
            out.append({**child, "topic": topic["title"]})
    return sorted(out, key=lambda s: (s["number"] is None, s["number"]))


# ---------------------------------------------------------------------------
# classify
# ---------------------------------------------------------------------------
def _page_block(pdf_page: int, raw_pages: dict[int, dict]) -> str:
    raw = raw_pages.get(pdf_page, {})
    md = page_markdown(pdf_page)
    if len(md) > MAX_MD_CHARS:
        md = md[:MAX_MD_CHARS] + "\n[... truncated ...]"
    return (f"=== PDF PAGE {pdf_page} ===\n"
            f"header: {raw.get('header')!r}\n"
            f"footer: {raw.get('footer')!r}\n"
            f"markdown:\n{md}\n")


def _fixup_pages(pages: list[dict], units: dict,
                 raw_pages: dict[int, dict]) -> list[dict]:
    """Deterministic corrections after the LLM classification:

    1. book_page: the trailing number in the OCR footer is authoritative;
       where the footer has no number, use the observed constant offset for
       this book (book_page = pdf_page + BOOK_PAGE_OFFSET). Both override
       the model value.
    2. Vocabulary boards ("LA SCUOLA", ...) are classified as front_matter
       with no scheda, but they belong to the scheda whose book-page range
       contains them (ranges derived from the TOC start pages).
    """
    import re

    from common import BOOK_PAGE_OFFSET

    starts = sorted(
        (s["book_page_start"], s["number"])
        for s in flat_schede(units) if s["book_page_start"]
    )
    for p in pages:
        foot = (raw_pages.get(p["pdf_page"]) or {}).get("footer") or ""
        m = re.search(r"(\d{1,3})\s*$", foot)
        derived = int(m.group(1)) if m else p["pdf_page"] + BOOK_PAGE_OFFSET
        if p.get("book_page") != derived:
            if p.get("book_page") is not None:
                print(f"[fixup] pdf {p['pdf_page']}: book_page "
                      f"{p['book_page']} -> {derived} "
                      f"({'footer' if m else 'offset'})")
            p["book_page"] = derived

        if (p["kind"] == "front_matter" and p.get("scheda_number") is None
                and p.get("book_page")):
            bp = p["book_page"]
            for i, (start, num) in enumerate(starts):
                end = starts[i + 1][0] - 1 if i + 1 < len(starts) else 999
                if start <= bp <= end:
                    print(f"[fixup] pdf {p['pdf_page']}: vocab board "
                          f"(book p.{bp}) -> scheda {num}, kind=lesson")
                    p["scheda_number"] = num
                    p["kind"] = "lesson"
                    break
    return pages


def run_classify(force: bool = False, batch: int = 6) -> None:
    out = STRUCT_DIR / "pages.json"
    STRUCT_DIR.mkdir(parents=True, exist_ok=True)
    existing: dict[int, dict] = {}
    if out.exists() and not force:
        existing = {p["pdf_page"]: p for p in json.loads(out.read_text())["pages"]}

    units = load_units()
    scheda_list = "\n".join(
        f"- SCHEDA {s['number']}: {s['title']} (topic: {s['topic']}, "
        f"starts at book page {s['book_page_start']})"
        for s in flat_schede(units)
    )
    raw_pages = {p["index"] + 1: p for p in read_ocr_raw()["pages"]}

    n = ocr_page_count()
    todo = [p for p in range(1, n + 1) if p not in existing]
    print(f"[classify] {len(existing)} pages cached, {len(todo)} to classify")

    for i in range(0, len(todo), batch):
        chunk = todo[i:i + batch]
        block = "\n".join(_page_block(p, raw_pages) for p in chunk)
        raw = chat_json(
            CLASSIFY_SYSTEM,
            CLASSIFY_USER.format(scheda_list=scheda_list, pages_block=block),
            max_tokens=2000,
        )
        try:
            parsed = PageBatch.model_validate(raw)
        except ValidationError as e:
            raise SystemExit(f"[classify] validation failed for {chunk}: {e}\nraw: {raw}")
        got = {p.pdf_page for p in parsed.pages}
        missing = set(chunk) - got
        if missing:
            print(f"[classify] WARNING: model skipped pages {sorted(missing)}; leaving uncached")
        for p in parsed.pages:
            if p.pdf_page in chunk:
                existing[p.pdf_page] = p.model_dump()
        print(f"[classify] done {chunk}")

    pages = [existing[k] for k in sorted(existing)]
    pages = _fixup_pages(pages, units, raw_pages)
    out.write_text(json.dumps({"pages": pages}, ensure_ascii=False, indent=1))
    print(f"[classify] {len(pages)} pages -> {out}")


def load_pages() -> dict[int, dict]:
    data = json.loads((STRUCT_DIR / "pages.json").read_text())
    return {p["pdf_page"]: p for p in data["pages"]}


# ---------------------------------------------------------------------------
# extract
# ---------------------------------------------------------------------------
def run_extract(force: bool = False, scheda: int | None = None) -> None:
    EXER_DIR.mkdir(parents=True, exist_ok=True)
    pages = load_pages()
    schede = {s["number"]: s for s in flat_schede(load_units())}

    todo = []
    for pdf_page, info in sorted(pages.items()):
        if info["kind"] in ("front_matter", "toc"):
            continue
        if scheda is not None and info.get("scheda_number") != scheda:
            continue
        out = EXER_DIR / f"page-{pdf_page:03d}.json"
        if out.exists() and not force:
            continue
        todo.append(pdf_page)

    print(f"[extract] {len(todo)} pages to process"
          + (f" (scheda {scheda} only)" if scheda else ""))

    n_ex = 0
    for pdf_page in todo:
        info = pages[pdf_page]
        snum = info.get("scheda_number")
        stitle = schede.get(snum, {}).get("title", "?")
        raw = chat_json(
            EXTRACT_SYSTEM,
            EXTRACT_USER.format(
                pdf_page=pdf_page,
                scheda_number=snum if snum is not None else "?",
                scheda_title=stitle,
                markdown=page_markdown(pdf_page),
                plain_text=page_plain(pdf_page),
            ),
            max_tokens=4000,
        )
        try:
            parsed = PageExercises.model_validate(raw)
        except ValidationError as e:
            raise SystemExit(f"[extract] validation failed on page {pdf_page}: {e}\nraw: {raw}")
        payload = {
            "pdf_page": pdf_page,
            "scheda_number": snum,
            "exercises": [e.model_dump() for e in parsed.exercises],
        }
        (EXER_DIR / f"page-{pdf_page:03d}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=1))
        n_ex += len(parsed.exercises)
        print(f"[extract] page {pdf_page}: {len(parsed.exercises)} exercises")

    print(f"[extract] total {n_ex} exercises extracted this run")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["toc", "classify", "extract"])
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--batch", type=int, default=6)
    ap.add_argument("--scheda", type=int, default=None)
    args = ap.parse_args()

    if args.cmd == "toc":
        run_toc(force=args.force)
    elif args.cmd == "classify":
        run_classify(force=args.force, batch=args.batch)
    elif args.cmd == "extract":
        run_extract(force=args.force, scheda=args.scheda)
    else:  # pragma: no cover
        sys.exit(1)
