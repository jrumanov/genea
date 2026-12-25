"""The job a Claude reader gets per document and the validated JSON reading it returns."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ValidationError

from genea.collect.scope import TreeScope
from genea.gramps.dates import to_gramps_date
from genea.gramps.resolve import TAG_TO_GRAMPS


class Job(BaseModel):
    doc: dict
    text: str
    scope: TreeScope


class Proof(BaseModel):
    key: str
    quote: str


class NewEvent(BaseModel):
    owner: str
    tag: str
    date: str | None = None
    place: str | None = None
    address: str | None = None
    note: str


class ConflictOut(BaseModel):
    key: str
    field: Literal["date", "place"]
    document_value: str


class Lead(BaseModel):
    name: str
    id: str | None = None
    fact: str


class Reading(BaseModel):
    doc: str
    proves: list[Proof]
    new_events: list[NewEvent]
    conflicts: list[ConflictOut]
    leads: list[Lead]
    todos: list[str]


def validate_reading(raw: str, job: Job) -> tuple[Reading | None, list[str]]:
    try:
        reading = Reading.model_validate_json(raw)
    except ValidationError as e:
        return None, [f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors()]
    except ValueError as e:
        return None, [f"not valid JSON: {e}"]
    errors: list[str] = []
    keys = {e.key for e in job.scope.events}
    for p in reading.proves:
        if p.key not in keys:
            errors.append(f"proves: unknown key {p.key}")
    for c in reading.conflicts:
        if c.key not in keys:
            errors.append(f"conflicts: unknown key {c.key}")
    for c in reading.conflicts:
        if c.field == "date":
            try:
                to_gramps_date(c.document_value)
            except ValueError as e:
                errors.append(f"conflicts: bad GEDCOM date {c.document_value!r}: {e}")
    owners = {"person", *(f"family:{f}" for f in job.scope.families)}
    for n in reading.new_events:
        if n.owner not in owners:
            errors.append(f"new_events: owner {n.owner} is not in scope")
        if n.tag not in TAG_TO_GRAMPS:
            errors.append(f"new_events: unknown tag {n.tag!r}")
        if n.date:
            try:
                to_gramps_date(n.date)
            except ValueError as e:
                errors.append(f"new_events: bad GEDCOM date {n.date!r}: {e}")
    return (None, errors) if errors else (reading, [])
