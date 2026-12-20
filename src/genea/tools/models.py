"""Typed tool results. Every result carries the sources it was built from."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, computed_field, model_serializer

from genea.ingest.transcript import format_time
from genea.viewer.links import build_link


class SourceRef(BaseModel):
    file: str
    line: int | None = None
    page: int | None = None
    chunk: int | None = None
    start_s: float | None = None
    linked: bool = Field(default=True, exclude=True)
    person: str | None = Field(default=None, exclude=True)  # image links open on this person's face

    @computed_field  # type: ignore[prop-decorator]
    @property
    def link(self) -> str | None:
        if not self.linked:
            return None
        return build_link(self.file, line=self.line, page=self.page, chunk=self.chunk, start_s=self.start_s,
                          person=self.person)

    @model_serializer(mode="wrap")
    def _drop_empty_link(self, handler, info):
        data = handler(self)
        if data.get("link") is None or (info.context or {}).get("strip_links"):
            data.pop("link", None)  # no viewer running: output stays as before
        return data

    def cite(self) -> str:
        if self.line is not None:
            return f"[{self.file}:L{self.line}]"
        if self.page is not None:
            return f"[{self.file} p.{self.page}]"
        if self.start_s is not None:
            return f"[{self.file} @{format_time(self.start_s)}]"
        return f"[{self.file}]"


class ToolResult(BaseModel):
    sources: list[SourceRef] = Field(default_factory=list)


class PersonSummary(BaseModel):
    id: str
    name: str
    sex: str | None = None
    birth: str | None = None
    death: str | None = None
    source: SourceRef


class PersonMatches(ToolResult):
    query: str
    candidates: list[PersonSummary]


class EventOut(BaseModel):
    type: str
    description: str | None = None
    date: str | None = None
    date_from: str | None = None
    date_to: str | None = None
    place: str | None = None
    citations: list[dict] = Field(default_factory=list)
    source: SourceRef


class PersonDetail(ToolResult):
    id: str
    name: str
    given: str | None = None
    surname: str | None = None
    sex: str | None = None
    name_variants: list[str] = Field(default_factory=list)
    notes: str | None = None
    events: list[EventOut] = Field(default_factory=list)
    parents: list[PersonSummary] = Field(default_factory=list)
    spouses: list[PersonSummary] = Field(default_factory=list)
    children: list[PersonSummary] = Field(default_factory=list)
    families_as_spouse: list[str] = Field(default_factory=list)
    families_as_child: list[str] = Field(default_factory=list)


class RelativeOut(BaseModel):
    generation: int
    person: PersonSummary


class RelativesResult(ToolResult):
    person: PersonSummary
    relation: str
    relatives: list[RelativeOut]


class TimelineEntry(BaseModel):
    date: str | None = None
    date_from: str | None = None
    role: str
    person_id: str
    person_name: str
    type: str
    place: str | None = None
    source: SourceRef


class Timeline(ToolResult):
    person: PersonSummary
    entries: list[TimelineEntry]


class DocHit(BaseModel):
    file: str
    page: int | None = None
    start_s: float | None = None
    end_s: float | None = Field(default=None, exclude=True)
    kind: str = "text"
    chunk: int
    link: str | None = None
    text: str
    score: float = Field(exclude=True)
    source: SourceRef = Field(exclude=True)  # the result's `sources` carries it once
    cut: bool = False  # the passage is shortened: read_document shows the whole page or moment
    also: list[str] = Field(default_factory=list)  # other sides of the same document, e.g. harok_b for harok_a

    @model_serializer(mode="wrap")
    def _compact(self, handler):
        data = handler(self)
        if data.get("kind") == "text":
            data.pop("kind", None)
        if not data.get("also"):
            data.pop("also", None)
        if not data.get("cut"):
            data.pop("cut", None)
        if data.get("link") is None:
            data.pop("link", None)
        return data


class SearchResult(ToolResult):
    query: str = Field(exclude=True)
    hits: list[DocHit]
    more_files: int = 0  # at least this many more candidate files matched but were not returned
    more_chunks: int = 0  # at least this many more candidate chunks matched but were not returned
    note: str | None = None


class Mention(BaseModel):
    page: int | None = None
    chunk: int
    start_s: float | None = None
    snippet: str
    link: str | None = None

    @model_serializer(mode="wrap")
    def _compact(self, handler):
        data = handler(self)
        if data.get("link") is None:
            data.pop("link", None)
        return data


class DocumentMentions(BaseModel):
    file: str
    match: Literal["exact", "variant", "weak"]
    confidence: float
    chunks: int  # matching chunks in this file
    ambiguous: bool
    mentions: list[Mention]  # at most MENTIONS_PER_FILE
    tagged: bool = False  # the file's tag block names the person (roles below), whatever the text says
    roles: list[str] = []
    source: SourceRef


class PersonDocuments(ToolResult):
    person: PersonSummary
    total_files: int
    total_chunks: int
    ambiguous_files: int
    page: int
    pages: int
    files: list[DocumentMentions]
    note: str


class DocumentText(ToolResult):
    file: str
    page: int | None = None
    start_s: float | None = None
    next_start_s: float | None = None
    text: str
    truncated: bool


class ImageOut(BaseModel):
    file: str
    sidecar: str | None = None
    title: str | None = None
    description: str | None = None
    date_taken: str | None = None
    keywords: list[str] = Field(default_factory=list)
    persons_shown: list[str] = Field(default_factory=list)
    place: str | None = None
    gps_lat: float | None = None
    gps_lon: float | None = None
    source: SourceRef


class ImageResult(ToolResult):
    images: list[ImageOut]


class Conflict(BaseModel):
    kind: str
    severity: Literal["error", "needs_review"]
    person_id: str
    message: str
    sources: list[SourceRef] = Field(default_factory=list)


class ConflictResult(ToolResult):
    conflicts: list[Conflict]


class NoteResult(ToolResult):
    path: str


class ChangeResult(ToolResult):
    id: str
    status: str
    created: bool
    message: str
