"""Step 2: structure the OCR output with mistral-medium.

Subcommands:
  toc        reconstruct the units tree (topics -> schede -> sections)
             from the INDICE pages -> data/structured/units.json
  classify   classify every page (kind, book_page, scheda_number)
             -> data/structured/pages.json
  extract    extract exercises per page
             -> data/structured/exercises/page-NNN.json
  retag      precise topics + section assignment per exercise
             -> data/structured/topics.json

Usage:
  python pipeline/02_structure.py toc [--force]
  python pipeline/02_structure.py classify [--force] [--batch 6]
  python pipeline/02_structure.py extract [--force] [--scheda N]
  python pipeline/02_structure.py retag [--force] [--scheda N]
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
                     EXTRACT_USER, RETAG_SYSTEM, RETAG_USER, TOC_SYSTEM,
                     TOC_USER)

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
def _standalone_numbers(pdf_page: int, book_page: int | None) -> str:
    """Standalone 1-2 digit numerals in the text layer (candidate printed
    exercise numbers), excluding the book page number itself."""
    import re
    nums = re.findall(r"^\s*(\d{1,2})\s*$", page_plain(pdf_page),
                      flags=re.MULTILINE)
    out = [n for n in nums if book_page is None or n != str(book_page)]
    return ", ".join(out) if out else "(none)"


def _recover_labels(parsed: PageExercises, pdf_page: int,
                    book_page: int | None) -> PageExercises:
    """Deterministic label recovery: if a page has exactly ONE unlabeled
    exercise and exactly ONE candidate numeral is not already used as a
    label on this page, that numeral is its printed number."""
    import re
    nums = re.findall(r"^\s*(\d{1,2})\s*$", page_plain(pdf_page),
                      flags=re.MULTILINE)
    cands = {n for n in nums if book_page is None or n != str(book_page)}
    used = {e.label for e in parsed.exercises if e.label}
    remaining = sorted(cands - used, key=int)
    unlabeled = [e for e in parsed.exercises if not e.label]
    if len(unlabeled) == 1 and len(remaining) == 1:
        unlabeled[0].label = remaining[0]
        print(f"[extract] page {pdf_page}: recovered label "
              f"'{remaining[0]}' from text layer")
    return parsed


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
                standalone_numbers=_standalone_numbers(
                    pdf_page, info.get("book_page")),
            ),
            max_tokens=4000,
        )
        try:
            parsed = PageExercises.model_validate(raw)
        except ValidationError as e:
            raise SystemExit(f"[extract] validation failed on page {pdf_page}: {e}\nraw: {raw}")
        parsed = _recover_labels(parsed, pdf_page, info.get("book_page"))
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


# ---------------------------------------------------------------------------
# retag: precise topics + section assignment per exercise
# ---------------------------------------------------------------------------
def run_retag(force: bool = False, scheda: int | None = None) -> None:
    out = STRUCT_DIR / "topics.json"
    existing: dict[tuple[int, int], dict] = {}
    if out.exists() and not force:
        existing = {(a["pdf_page"], a["pos"]): a
                    for a in json.loads(out.read_text())["assignments"]}

    units = load_units()
    schede = {s["number"]: s for s in flat_schede(units)}

    # group extracted exercises per scheda; each exercise is identified by
    # (pdf_page, pos) = position within its page (collision-free, unlike
    # labels which can repeat or be empty)
    per_scheda: dict[int, list[dict]] = {}
    import glob
    for path in sorted(glob.glob(str(EXER_DIR / "page-*.json"))):
        data = json.loads(open(path).read())
        snum = data.get("scheda_number")
        for pos, e in enumerate(data["exercises"]):
            per_scheda.setdefault(snum, []).append(
                {"pdf_page": data["pdf_page"], "pos": pos,
                 "label": e.get("label", ""),
                 "instruction": e.get("instruction", ""),
                 "content_md": e.get("content_md", "")[:200]})

    for snum in sorted(per_scheda, key=lambda x: (x is None, x)):
        if snum is None or (scheda is not None and snum != scheda):
            continue
        exs = per_scheda[snum]
        if all((a["pdf_page"], a["pos"]) in existing for a in exs):
            continue
        s = schede.get(snum, {})
        section_list = "\n".join(
            f"- {sec['title']} (book p.{sec['book_page']}, {sec['kind']})"
            for sec in s.get("sections", []))
        exercise_list = "\n".join(
            f"--- id={a['pdf_page']}.{a['pos']} label=\"{a['label']}\"\n"
            f"{a['instruction']}\n{a['content_md']}"
            for a in exs)
        raw = chat_json(
            RETAG_SYSTEM,
            RETAG_USER.format(scheda_number=snum,
                              scheda_title=s.get("title", "?"),
                              topic_title=s.get("topic", "?"),
                              section_list=section_list,
                              exercise_list=exercise_list),
            max_tokens=4000)
        n_new = 0
        for a in raw.get("assignments", []):
            aid = str(a.get("id", ""))
            if "." not in aid:
                continue
            pdf_page, pos = int(aid.split(".")[0]), int(aid.split(".")[1])
            label = next((x["label"] for x in exs
                          if x["pdf_page"] == pdf_page and x["pos"] == pos), "")
            existing[(pdf_page, pos)] = {
                "pdf_page": pdf_page, "pos": pos, "label": label,
                "scheda_number": snum,
                "section": a.get("section"),
                "topics": a.get("topics", [])}
            n_new += 1
        print(f"[retag] scheda {snum}: {n_new} assignments "
              f"({len(exs)} exercises)")

    assignments = sorted(existing.values(),
                         key=lambda a: (a.get("scheda_number") or 0,
                                        a["pdf_page"], a["pos"]))
    out.write_text(json.dumps({"assignments": assignments},
                              ensure_ascii=False, indent=1))
    print(f"[retag] {len(assignments)} assignments -> {out}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["toc", "classify", "extract", "retag"])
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
    elif args.cmd == "retag":
        run_retag(force=args.force, scheda=args.scheda)
    else:  # pragma: no cover
        sys.exit(1)
