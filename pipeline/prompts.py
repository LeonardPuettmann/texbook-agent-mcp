"""Prompts for the mistral-medium structuring passes."""

BOOK_CONTEXT = """\
You are structuring the OCR output of the Italian textbook "Italiano facile" \
(Diffusione Scolastica, 2009). It teaches Italian grammar to non-native \
speakers at CEFR level A2/B1. The book is organized into topic areas \
(e.g. IL NOME, L'ARTICOLO, L'AGGETTIVO, IL VERBO) that contain numbered \
worksheets called "scheda" (SCHEDA 1, SCHEDA 2, ...). Each scheda covers a \
sub-topic, contains grammar explanations and numbered exercises, and ends \
with a wrap-up section ("In questa scheda hai imparato ...").
Always reply with ONLY a JSON object, no markdown fences, no commentary."""

# ---------------------------------------------------------------------------
# TOC pass
# ---------------------------------------------------------------------------
TOC_SYSTEM = BOOK_CONTEXT + """

Task: reconstruct the table of contents (INDICE) as a tree of units."""

TOC_USER = """\
Below is the OCR markdown of the book's INDICE pages. The two-column layout \
may be interleaved; use the page numbers at the end of each dotted entry and \
the visual hierarchy (topic areas vs. numbered schede) to reconstruct order.

Return JSON:
{{
  "units": [
    {{
      "kind": "topic",
      "number": null,
      "title": "IL NOME",
      "book_page_start": <int|null>,
      "book_page_end": null,
      "sections": [],
      "children": [
        {{
          "kind": "scheda",
          "number": 1,
          "title": "IL SIGNIFICATO E LA FORMA",
          "book_page_start": <int|null>,
          "book_page_end": null,
          "sections": [
            {{"title": "Che cos'è il nome?", "book_page": 10, "kind": "grammar"}},
            {{"title": "La famiglia", "book_page": 16, "kind": "vocabulary"}}
          ],
          "children": []
        }}
      ]
    }}
  ]
}}

Rules:
- Top level: topic areas (kind="topic", number=null). Their children are the \
numbered schede (kind="scheda", number=<scheda number>).
- Keep the original Italian titles (uppercase as printed for units; section \
titles as printed, without the trailing dots and page number).
- Each scheda's "sections" are its index entries (the lines with dotted \
leaders). Entries marked with a book/reading icon (📖) are vocabulary boards \
(kind="vocabulary"); everything else is kind="grammar". Multi-line entries \
(wrapped titles) must be joined into ONE section title.
- book_page_start: the FIRST printed page number of that unit according to \
the index entries (the lowest page number among its entries).
- Schede not explicitly listed under a topic still belong to the topic whose \
page range contains them; keep scheda numbers strictly increasing.

INDICE markdown:
{toc_markdown}"""

# ---------------------------------------------------------------------------
# Page classification pass
# ---------------------------------------------------------------------------
CLASSIFY_SYSTEM = BOOK_CONTEXT + """

Task: classify pages of the book and identify which scheda each page \
belongs to."""

CLASSIFY_USER = """\
The book's schede (from the table of contents):
{scheda_list}

Below are several PDF pages. For each one you get its OCR markdown plus the \
extracted header and footer. Hints: the footer usually ENDS with the printed \
book page number; the header alternates between the current topic area and \
"SCHEDA <n>".

For EACH page return:
- pdf_page: the PDF page number (given in the marker)
- book_page: the printed book page number if you can determine it (usually \
the trailing number in the footer), else null
- scheda_number: the number of the scheda this page belongs to (pages carry \
a running header like "SCHEDA 5"), or null if the page is not part of any \
scheda (front matter, index)
- kind: one of "front_matter" (title/imprint/teacher introduction), "toc" \
(index pages), "lesson" (grammar explanation only), "exercises" (mainly \
exercises), "mixed" (both explanation and exercises)

Return JSON: {{"pages": [{{"pdf_page": <int>, "book_page": <int|null>, \
"scheda_number": <int|null>, "kind": "..."}}, ...]}}

{pages_block}"""

# ---------------------------------------------------------------------------
# Retag pass: precise topics + section assignment per exercise
# ---------------------------------------------------------------------------
RETAG_SYSTEM = BOOK_CONTEXT + """

Task: assign each exercise of a scheda to the printed index section it \
trains, and give it precise topic tags."""

RETAG_USER = """\
Scheda {scheda_number}: "{scheda_title}" (topic area: {topic_title}).

Sections of this scheda (from the printed index):
{section_list}

Exercises of this scheda (each identified by id=<pdf_page>.<position>):
{exercise_list}

For EVERY exercise return:
- id: exactly as given ("<pdf_page>.<position>")
- section: the EXACT title of the section this exercise trains (from the \
list above), or null if none fits. Review/wrap-up exercises (RIPASSIAMO) \
belong to the grammar section whose content they review, NOT to the \
vocabulary section, unless they are clearly vocabulary exercises.
- topics: 1-3 precise topic tags derived from the section title(s), as \
short lowercase Italian noun phrases naming the grammar point, e.g. \
"formazione del femminile", "plurale dei nomi in -co e -go", "passato \
prossimo", "pronomi personali diretti", "preposizioni semplici". \
NEVER generic single words like "nome", "verbo", "grammatica". \
You may add ONE extra tag not in the index only if the exercise trains \
something specific no section covers (e.g. "lessico della famiglia").

Return JSON: {{"assignments": [{{"id": "<pdf_page>.<position>", \
"section": "<exact title|null>", "topics": ["..."]}}, ...]}}"""

# ---------------------------------------------------------------------------
# Exercise extraction pass
# ---------------------------------------------------------------------------
EXTRACT_SYSTEM = BOOK_CONTEXT + """

Task: extract every exercise from a book page, faithfully and completely."""

EXTRACT_USER = """\
This is PDF page {pdf_page} of scheda {scheda_number} ("{scheda_title}").

OCR markdown of the page (structural source of truth):
---
{markdown}
---

Plain text layer of the same page (cross-check only — layout may be jumbled, \
but it preserves some exercise numbers that the OCR dropped, e.g. a numeral \
printed in a colored box):
---
{plain_text}
---

Standalone numerals found in that text layer (strong candidates for printed \
exercise numbers; the printed book page number was already removed): \
{standalone_numbers}

Extract ALL exercises on this page (numbered tasks like "7 Completa le \
frasi ...", but also unnumbered tasks if clearly exercises). Do NOT invent \
exercises; if the page has none, return an empty list. Keep the original \
Italian text verbatim, including dotted blanks ("........" or "...fiori...").
The exercise label is its printed number; if the OCR markdown does not show \
it, recover it from the candidate numerals above or the plain text layer \
(the number usually stands alone right before the instruction). Use "" only \
if no number can be determined.

IMPORTANT: an instruction followed by a numbered list is ONE exercise — the \
numbers are its ITEMS, not separate exercises (put them in "items", e.g. \
items = ["1. ...", "2. ..."]). Never create one exercise per item.

Return JSON:
{{"exercises": [
  {{
    "label": "<printed exercise number as string, e.g. \\"7\\"; empty string if none>",
    "instruction": "<the task instruction, e.g. \\"Completa le frasi inserendo la preposizione adatta.\\">",
    "content_md": "<the full exercise content as markdown, WITHOUT the instruction>",
    "items": [<list of the individual sub-items as strings, e.g. each sentence to complete; empty list if not applicable>],
    "type": "<one of: fill_blank | multiple_choice | transform | classify | match | order | answer_questions | complete_table | translate | open | other>",
    "topics": ["<Italian grammar topics in lowercase Italian, e.g. \\"preposizioni\\", \\"articoli determinativi\\">"],
    "cefr": "<estimated CEFR level like \\"A2\\" or \\"B1\\"; default \\"A2-B1\\">"
  }}
]}}"""
