"""Add the tree relatives named in an entry (parents, spouse) to the `People:` line of register records."""

from __future__ import annotations

import sqlite3

from genea.tags import TagBlock
from genea.tools.people import BIRTH_TYPES, DEATH_TYPES, event_rows, families_as_child, first_event, spouses_of

CHILD_AGE = 18   # a deceased younger than this is listed with the parents, an older one with the spouse


def _parents(conn: sqlite3.Connection, ged_file: str, xref: str) -> list[tuple[str, str]]:
    """[(role, id)] of the father and mother of `xref` (id without `@`); nothing when the person has no family as
    a child or several (adoptions, duplicates), because then the parents are not certain."""
    families = families_as_child(conn, ged_file, xref)
    if len(families) != 1:
        return []
    family = families[0]
    return [(role, family[column].strip("@")) for role, column in (("father", "husband_xref"), ("mother", "wife_xref"))
            if family[column]]


def _year(conn: sqlite3.Connection, ged_file: str, xref: str, types) -> int | None:
    event = first_event(event_rows(conn, ged_file, xref), types)
    return int(event["date_from"][:4]) if event is not None and event["date_from"] else None


def targets(block: TagBlock) -> list[tuple[str, str]]:
    """[(id, role)] of the linked people flagged `target` whose relatives the entry names: the child of a birth
    certificate, groom and bride of a marriage certificate, the deceased of a death certificate."""
    wanted = {"birth certificate": {"child"}, "marriage certificate": {"groom", "bride"},
              "death certificate": {"deceased"}}.get(block.doc_type, set())
    return [(p.ref.strip("@"), p.role) for p in block.people if p.linked and p.target and p.role in wanted]


def relatives_to_add(conn: sqlite3.Connection, block: TagBlock, ged_file: str) -> list[tuple[str, str]]:
    """[(role, id)] to list: parents of the child, groom and bride; for a deceased the parents when he or she died
    under 18, else the one spouse the tree knows (none when there are several or none)."""
    found: list[tuple[str, str]] = []
    for pid, role in targets(block):
        xref = f"@{pid}@"
        if role != "deceased":
            found += _parents(conn, ged_file, xref)
            continue
        born, died = _year(conn, ged_file, xref, BIRTH_TYPES), _year(conn, ged_file, xref, DEATH_TYPES)
        if born is None or died is None:
            continue
        if died - born < CHILD_AGE:
            found += _parents(conn, ged_file, xref)
        else:
            spouses = [s for s in spouses_of(conn, ged_file, xref) if s]
            if len(spouses) == 1:
                found.append(("spouse", spouses[0].strip("@")))
    return found


def add_relatives(text: str, block: TagBlock, relatives: list[tuple[str, str]]) -> str:
    """Append `<id> (<role>)` to the `People:` line for every relative whose id is not listed yet; the rest of
    the text (and its line endings) stays unchanged."""
    listed = {p.ref.strip("@") for p in block.people if p.linked}
    extra = []
    for role, pid in relatives:
        if pid not in listed:
            listed.add(pid)
            extra.append(f"{pid} ({role})")
    if not extra:
        return text
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if line.startswith("People:"):
            suffix = "\r" if line.endswith("\r") else ""
            lines[i] = line.rstrip("\r") + ", " + ", ".join(extra) + suffix
            break
    return "\n".join(lines)
