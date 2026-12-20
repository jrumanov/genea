"""Add the tree parents of a birth certificate's child to the `People:` line. Pure reading except `add_parents`."""

from __future__ import annotations

import sqlite3

from genea.tags import TagBlock
from genea.tools.people import families_as_child


def parents_in_tree(conn: sqlite3.Connection, ged_file: str, xref: str) -> list[tuple[str, str]]:
    """[(role, id)] of the father and mother of `xref` (id without `@`); nothing when the person has no family as
    a child or several (adoptions, duplicates), because then the parents are not certain."""
    families = families_as_child(conn, ged_file, xref)
    if len(families) != 1:
        return []
    family = families[0]
    return [(role, family[column].strip("@")) for role, column in (("father", "husband_xref"), ("mother", "wife_xref"))
            if family[column]]


def child_target(block: TagBlock) -> str | None:
    """The id of the linked child flagged `target` of a birth certificate, else None."""
    if block.doc_type != "birth certificate":
        return None
    ids = [p.ref.strip("@") for p in block.people if p.linked and p.target and p.role == "child"]
    return ids[0] if len(ids) == 1 else None


def add_parents(text: str, block: TagBlock, parents: list[tuple[str, str]]) -> str:
    """Append `<id> (father|mother)` to the `People:` line for every parent whose id is not listed yet; the rest of
    the text (and its line endings) stays unchanged."""
    listed = {p.ref.strip("@") for p in block.people if p.linked}
    extra = [f"{pid} ({role})" for role, pid in parents if pid not in listed]
    if not extra:
        return text
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if line.startswith("People:"):
            suffix = "\r" if line.endswith("\r") else ""
            lines[i] = line.rstrip("\r") + ", " + ", ".join(extra) + suffix
            break
    return "\n".join(lines)
