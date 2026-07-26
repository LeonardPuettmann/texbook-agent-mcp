"""Shared helpers for the pipeline: paths, env, Mistral client, JSON chat."""
from __future__ import annotations

import json
import os
from pathlib import Path

from dotenv import load_dotenv

try:  # mistralai SDK v2 / v1 import paths
    from mistralai.client import Mistral
except ImportError:  # pragma: no cover
    from mistralai import Mistral  # type: ignore

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OCR_DIR = DATA / "ocr"
OCR_PAGES = OCR_DIR / "pages"
PDT_DIR = DATA / "pdftotext"
STRUCT_DIR = DATA / "structured"
EXER_DIR = STRUCT_DIR / "exercises"
PDF_PATH = DATA / "texbook" / "textbook.pdf"
MIGRATIONS = ROOT / "db" / "migrations"

load_dotenv(ROOT / ".env")

OCR_MODEL = os.environ.get("MISTRAL_OCR_MODEL", "mistral-ocr-latest")
MEDIUM_MODEL = os.environ.get("MISTRAL_MEDIUM_MODEL", "mistral-medium-latest")

# Fallback observed in this book: printed page = pdf page + 2
BOOK_PAGE_OFFSET = 2

_client: Mistral | None = None


def mistral() -> Mistral:
    global _client
    if _client is None:
        key = os.environ.get("MISTRAL_API_KEY")
        if not key:
            raise SystemExit("MISTRAL_API_KEY is missing (set it in .env)")
        _client = Mistral(api_key=key)
    return _client


def _strip_fence(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else t[3:]
        if t.rstrip().endswith("```"):
            t = t.rstrip()[:-3]
    return t.strip()


def chat_json(system: str, user: str, *, model: str | None = None,
              retries: int = 2, max_tokens: int | None = None):
    """Call the medium model expecting JSON; retry with error feedback."""
    client = mistral()
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    last_err: Exception | None = None
    for _ in range(retries + 1):
        kwargs: dict = dict(
            model=model or MEDIUM_MODEL,
            messages=messages,
            temperature=0,
            response_format={"type": "json_object"},
        )
        if max_tokens:
            kwargs["max_tokens"] = max_tokens
        resp = client.chat.complete(**kwargs)
        txt = resp.choices[0].message.content
        if isinstance(txt, list):  # content chunks
            txt = "".join(
                c.get("text", "") for c in txt if isinstance(c, dict)
            )
        try:
            return json.loads(_strip_fence(str(txt)))
        except Exception as e:  # noqa: BLE001 - report any parse failure to the model
            last_err = e
            messages.append({"role": "assistant", "content": str(txt)})
            messages.append({
                "role": "user",
                "content": (f"Your reply was not valid JSON ({e}). "
                            "Reply with ONLY the corrected JSON object."),
            })
    raise RuntimeError(f"model did not return valid JSON: {last_err}")


def read_ocr_raw() -> dict:
    return json.loads((OCR_DIR / "ocr_raw.json").read_text())


def page_markdown(pdf_page: int) -> str:
    return (OCR_PAGES / f"page-{pdf_page:03d}.md").read_text()


def page_plain(pdf_page: int) -> str:
    p = PDT_DIR / f"page-{pdf_page:03d}.txt"
    return p.read_text() if p.exists() else ""


def ocr_page_count() -> int:
    return len(list(OCR_PAGES.glob("page-*.md")))
