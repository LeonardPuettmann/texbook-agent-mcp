"""Step 1: OCR textbook.pdf with mistral-ocr-latest (+ pdftotext cross-check).

Outputs:
  data/ocr/ocr_raw.json        full OCR API response
  data/ocr/pages/page-NNN.md   per-page markdown (1-based, matching PDF pages)
  data/pdftotext/page-NNN.txt  per-page embedded text (cross-check)

Idempotent: skips work that already exists unless --force is given.
"""
from __future__ import annotations

import base64
import json
import subprocess
import sys

from common import OCR_DIR, OCR_MODEL, OCR_PAGES, PDF_PATH, PDT_DIR, mistral


def run_ocr(force: bool = False) -> None:
    raw_path = OCR_DIR / "ocr_raw.json"
    if raw_path.exists() and not force:
        print(f"[ocr] skip: {raw_path} exists (use --force to redo)")
        return
    OCR_PAGES.mkdir(parents=True, exist_ok=True)

    b64 = base64.b64encode(PDF_PATH.read_bytes()).decode()
    client = mistral()
    kwargs = dict(
        model=OCR_MODEL,
        document={
            "type": "document_url",
            "document_url": f"data:application/pdf;base64,{b64}",
        },
        include_image_base64=False,
    )
    try:
        resp = client.ocr.process(**kwargs, extract_header=True, extract_footer=True)
    except Exception as e:  # older OCR models may not support header/footer extraction
        print(f"[ocr] header/footer extraction failed ({e}); retrying without")
        resp = client.ocr.process(**kwargs)

    data = resp.model_dump() if hasattr(resp, "model_dump") else dict(resp)
    raw_path.write_text(json.dumps(data, ensure_ascii=False, indent=1))

    n = 0
    for page in data.get("pages", []):
        idx = page.get("index", n)
        md = page.get("markdown") or ""
        (OCR_PAGES / f"page-{idx + 1:03d}.md").write_text(md)
        n += 1
    print(f"[ocr] wrote {n} pages -> {OCR_PAGES}")
    print(f"[ocr] usage: {data.get('usage_info')}")


def run_pdftotext(force: bool = False) -> None:
    PDT_DIR.mkdir(parents=True, exist_ok=True)
    info = subprocess.run(["pdfinfo", str(PDF_PATH)],
                          capture_output=True, text=True, check=True).stdout
    n_pages = int(info.split("Pages:")[1].split()[0])
    done = 0
    for p in range(1, n_pages + 1):
        out = PDT_DIR / f"page-{p:03d}.txt"
        if out.exists() and not force:
            continue
        r = subprocess.run(["pdftotext", "-f", str(p), "-l", str(p),
                            str(PDF_PATH), "-"],
                           capture_output=True, text=True, check=True)
        out.write_text(r.stdout)
        done += 1
    print(f"[pdftotext] wrote {done} pages -> {PDT_DIR} (total {n_pages})")


if __name__ == "__main__":
    force = "--force" in sys.argv
    run_ocr(force=force)
    run_pdftotext(force=force)
