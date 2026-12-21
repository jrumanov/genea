"""The 1:1 check: every GEDCOM record that changed between two exports must be explained by a written proposal."""

from __future__ import annotations

import re

from genea.analysis.models import Proposal

_XREF = re.compile(r"^0 @([^@]+)@")
_BARE = re.compile(r"@([^@]+)@\s*$")
_CREATED_KINDS = {"people", "families", "notes"}


def _records(data: bytes) -> dict[str, str]:
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    records: dict[str, str] = {}
    current: str | None = None
    lines: list[str] = []
    for line in text.split("\n"):
        if line.startswith("0 "):
            if current is not None:
                records[current] = "\n".join(lines)
            m = _XREF.match(line)
            current = m.group(1) if m else None  # HEAD, TRLR: ignored
            lines = [line]
        else:
            lines.append(line)
    if current is not None:
        records[current] = "\n".join(lines)
    return records


def changed_records(before: bytes, after: bytes) -> set[str]:
    a, b = _records(before), _records(after)
    return {x for x in a.keys() | b.keys() if a.get(x) != b.get(x)}


def _xref(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    m = _BARE.search(value)
    return m.group(1) if m else None


def _created(proposals: list[Proposal]) -> set[str]:
    return {
        o.gramps_id
        for p in proposals if p.written
        for o in p.written.objects
        if o.created and o.kind in _CREATED_KINDS and o.gramps_id
    }


def _person_of(ref: object, known: list[Proposal]) -> str | None:
    """The Gramps id of the person the proposal `proposal:<id>` created, if that proposal was written."""
    if not isinstance(ref, str) or not ref.startswith("proposal:"):
        return None
    pid = ref.split(":", 1)[1]
    for q in known:
        if q.id == pid and q.written:
            return next((o.gramps_id for o in q.written.objects if o.kind == "people" and o.created and o.gramps_id),
                        None)
    return None


def expected_records(proposals: list[Proposal], known: list[Proposal] | None = None) -> set[str]:
    out: set[str] = set()
    for p in proposals:
        if p.written:
            out |= {o.gramps_id for o in p.written.objects if o.kind in _CREATED_KINDS and o.gramps_id}
        for key in ("person_id", "family_id", "child_id"):
            x = _xref(p.payload.get(key))
            if x:
                out.add(x)
        if person := _person_of(p.payload.get("child_id"), known or proposals):
            out.add(person)
    return out


def check_text(before: bytes, after: bytes, proposals: list[Proposal], known: list[Proposal] | None = None) -> str:
    unexpected = sorted(changed_records(before, after) - expected_records(proposals, known))
    missing = sorted(_created(proposals) - _records(after).keys())
    blocks: list[str] = []
    if unexpected:
        blocks.append("Changed but not written by genea:\n" + "\n".join(f"- {x}" for x in unexpected))
    if missing:
        blocks.append("Written but missing in the export:\n" + "\n".join(f"- {x}" for x in missing))
    return "\n\n".join(blocks) or "Check: every changed record is explained by a proposal."
