"""Pydantic models for the structured pipeline artifacts."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class Section(BaseModel):
    title: str                        # e.g. "Come passare dal maschile al femminile?"
    book_page: int | None = None
    kind: str = "grammar"             # grammar | vocabulary (📖 entries)


class UnitNode(BaseModel):
    kind: Literal["topic", "scheda"]
    number: int | None = None          # scheda number, None for topics
    title: str
    book_page_start: int | None = None
    book_page_end: int | None = None
    sections: list[Section] = Field(default_factory=list)  # schede only
    children: list["UnitNode"] = Field(default_factory=list)


class Toc(BaseModel):
    units: list[UnitNode]


class PageInfo(BaseModel):
    pdf_page: int
    book_page: int | None = None
    scheda_number: int | None = None
    kind: Literal["front_matter", "toc", "lesson", "exercises", "mixed"]


class PageBatch(BaseModel):
    pages: list[PageInfo]


class ExerciseOut(BaseModel):
    label: str = ""                    # printed exercise number, e.g. "7"
    instruction: str = ""              # the task text ("Completa le frasi ...")
    content_md: str = ""               # full exercise content as markdown
    items: list[Any] = Field(default_factory=list)  # structured sub-parts
    type: str = "other"
    topics: list[str] = Field(default_factory=list)
    cefr: str = "A2-B1"


class PageExercises(BaseModel):
    exercises: list[ExerciseOut] = Field(default_factory=list)
