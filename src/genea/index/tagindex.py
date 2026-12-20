"""Facet rows (doc type, people, places, events) from the tag block of an MD file."""

from __future__ import annotations

import re
import sqlite3

from genea.tags import TagError, parse_block
from genea.text import normalize


def _dates(event: str) -> tuple[str, str | None, str | None]:
    """`birth 1887-03-04 @ P1` -> ("birth", "1887-03-04", "1887-03-04"); `~1887` and partial dates widen."""
    words = event.split("@")[0].split()
    kind = words[0] if words else ""
    raw = words[1].lstrip("~") if len(words) > 1 else ""
    parts = raw.split("-")
    if not re.fullmatch(r"\d{4}(-\d{2}){0,2}", raw):
        return kind, None, None
    if len(parts) == 1:
        return kind, f"{raw}-01-01", f"{raw}-12-31"
    if len(parts) == 2:
        return kind, f"{raw}-01", f"{raw}-31"
    return kind, raw, raw


def store_tags(conn: sqlite3.Connection, file_id: int, text: str) -> str | None:
    """Replace the file's facet rows; returns a message when the block is malformed, else None."""
    for table in ("doc_tags", "doc_people", "doc_places", "doc_events"):
        conn.execute(f"DELETE FROM {table} WHERE file_id = ?", (file_id,))
    try:
        block = parse_block(text)
    except TagError as exc:
        return f"tag block: {exc}"
    if block is None:
        return None
    conn.execute("INSERT INTO doc_tags (file_id, doc_type, source) VALUES (?, ?, ?)",
                 (file_id, block.doc_type.strip().lower(), block.source))
    conn.executemany(
        "INSERT INTO doc_people (file_id, xref, ref, linked, role, target) VALUES (?, ?, ?, ?, ?, ?)",
        [(file_id, f"@{p.ref.strip('@')}@" if p.linked else None, p.ref, int(p.linked), p.role, int(p.target))
         for p in block.people])
    for place in block.places:
        ref, _, role = place.partition("(")
        ref = ref.strip().strip('"')
        conn.execute("INSERT INTO doc_places (file_id, ref, ref_norm, role) VALUES (?, ?, ?, ?)",
                     (file_id, ref, normalize(ref), role.rstrip(") ") or None))
    for event in block.events:
        kind, date_from, date_to = _dates(event)
        conn.execute("INSERT INTO doc_events (file_id, kind, date_from, date_to) VALUES (?, ?, ?, ?)",
                     (file_id, kind, date_from, date_to))
    return None
