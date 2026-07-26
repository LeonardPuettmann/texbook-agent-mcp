"""Quality audit of the extracted exercises (read-only).

Checks the pipeline artifacts and prints findings grouped by severity.
Run after `extract`; fix severe issues by re-extracting the named pages
(delete data/structured/exercises/page-NNN.json, then re-run extract).

Usage: uv run python scripts/quality_report.py
"""
from __future__ import annotations

import glob
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXER = ROOT / "data" / "structured" / "exercises"
PDT = ROOT / "data" / "pdftotext"
PAGES = ROOT / "data" / "structured" / "pages.json"

EXPECTED_TYPES = {
    "fill_blank", "multiple_choice", "transform", "classify", "match",
    "order", "answer_questions", "complete_table", "translate", "open",
    "other",
}

severe: list[str] = []
warn: list[str] = []
info: list[str] = []

exercises = []
for path in sorted(glob.glob(str(EXER / "page-*.json"))):
    data = json.loads(Path(path).read_text())
    for pos, e in enumerate(data["exercises"]):
        exercises.append((data["pdf_page"], data.get("scheda_number"), pos, e))

# --- per-exercise checks ---------------------------------------------------
type_counter: Counter = Counter()
for pdf, snum, pos, e in exercises:
    tag = f"pdf {pdf} s{snum} [{e.get('label') or '·'}]"
    instr = (e.get("instruction") or "").strip()
    cmd = (e.get("content_md") or "").strip()
    items = e.get("items") or []
    etype = e.get("type", "other")
    type_counter[etype] += 1

    if not instr:
        warn.append(f"{tag}: empty instruction")
    if not cmd and not items:
        if re.search(r"fumett|pagina|tavola|tabella nella", instr, re.I):
            info.append(f"{tag}: instruction-only exercise "
                        "(references material on another page)")
        else:
            severe.append(f"{tag}: no content at all "
                          "(empty content_md AND items)")
    if etype == "fill_blank" and not items and cmd and "\n" not in cmd \
            and len(cmd) < 120:
        warn.append(f"{tag}: fill_blank with 0 items and tiny content")
    if etype not in EXPECTED_TYPES:
        warn.append(f"{tag}: unexpected type {etype!r}")
    if len(instr) > 300:
        warn.append(f"{tag}: very long instruction ({len(instr)} chars) - "
                    "may have swallowed content")
    if cmd and instr and cmd.startswith(instr[:60]) and len(instr) > 20:
        info.append(f"{tag}: content_md starts with the instruction")
    label = e.get("label") or ""
    if label and not re.fullmatch(r"\d{1,2}", label):
        info.append(f"{tag}: unusual label {label!r} (from extraction)")
    if not e.get("topics"):
        info.append(f"{tag}: no topics")
    cefr = e.get("cefr", "")
    if cefr and not re.fullmatch(r"[ABC][12](-[ABC][12])?", cefr):
        info.append(f"{tag}: odd cefr {cefr!r}")

# --- missed-exercise scan: exercise-number lines in pdftotext on pages
# classified as exercise-bearing but with zero extracted exercises ---------
pages = {p["pdf_page"]: p
         for p in json.loads(PAGES.read_text())["pages"]}
with_ex = {pdf for pdf, *_ in exercises}
for pdf, info_p in sorted(pages.items()):
    if info_p["kind"] not in ("exercises", "mixed") or pdf in with_ex:
        continue
    txt_file = PDT / f"page-{pdf:03d}.txt"
    if not txt_file.exists():
        continue
    nums = re.findall(r"^\s*(\d{1,2})\s*$", txt_file.read_text(),
                      flags=re.MULTILINE)
    nums = [n for n in nums if n != str(info_p.get("book_page"))]
    if nums:
        severe.append(f"pdf {pdf} s{info_p.get('scheda_number')}: 0 exercises "
                      f"extracted but pdftotext shows standalone numbers "
                      f"{nums[:6]} (kind={info_p['kind']}) - likely missed")

# --- label sequence check per scheda ---------------------------------------
by_scheda: dict[int, list[str]] = defaultdict(list)
for pdf, snum, pos, e in exercises:
    if snum:
        by_scheda[snum].append(e.get("label") or "")
for snum in sorted(by_scheda):
    labels = by_scheda[snum]
    nums = sorted(int(x) for x in labels if x.isdigit())
    if nums:
        missing = [n for n in range(1, max(nums) + 1) if n not in nums]
        if missing:
            info.append(f"scheda {snum}: printed labels missing {missing} "
                        f"(max {max(nums)}); check if intentional")

# --- report -----------------------------------------------------------------
print(f"audited {len(exercises)} exercises\n")
print(f"type distribution: {dict(type_counter.most_common())}\n")
for title, lst in [("SEVERE", severe), ("WARN", warn), ("INFO", info)]:
    print(f"===== {title} ({len(lst)}) =====")
    for line in lst:
        print(" ", line)
    print()
