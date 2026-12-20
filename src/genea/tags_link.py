"""Propose tree ids for the quoted (unlinked) people of a tag block. Pure reading: nothing is written here."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from genea.tags import PersonRef, TagBlock
from genea.text import normalize
from genea.tools.people import BIRTH_TYPES, DEATH_TYPES, event_rows, first_event, parents_of

NAME_SCORE = 0.6   # a name match alone is never enough to choose a person
EVIDENCE = 0.4     # added when the date or the parentage fits, subtracted when it contradicts
MIN_SCORE = 0.8
YEAR_TOLERANCE = 2   # birth/death year of the entry against the tree
MARRIAGE_AGE = (14, 70)
_TARGET_ROLES = {"child", "deceased", "groom", "bride", "spouse"}


@dataclass(frozen=True)
class Candidate:
    xref: str
    ged_file: str
    name: str
    birth: str | None
    score: float


@dataclass(frozen=True)
class Proposal:
    path: str
    ref: str
    role: str
    candidates: list[Candidate]
    chosen: Candidate | None


def _year(event: str) -> int | None:
    words = event.split("@")[0].split()
    if len(words) > 1 and words[1].lstrip("~")[:4].isdigit():
        return int(words[1].lstrip("~")[:4])
    return None


def _event_year(block: TagBlock, kind_words: tuple[str, ...]) -> int | None:
    for event in block.events:
        if event.split()[0] in kind_words and (year := _year(event)) is not None:
            return year
    return None


def _tree_year(events, types) -> int | None:
    event = first_event(events, types)
    return int(event["date_from"][:4]) if event is not None and event["date_from"] else None


def _score(conn, block: TagBlock, person: PersonRef, ged: str, xref: str, target_xrefs: list[tuple[str, str]]) -> float:
    score = NAME_SCORE
    events = event_rows(conn, ged, xref)
    birth, death = _tree_year(events, BIRTH_TYPES), _tree_year(events, DEATH_TYPES)
    if person.role in _TARGET_ROLES:
        if person.role in ("child",):
            year, known = _event_year(block, ("birth", "baptism")), birth
        elif person.role == "deceased":
            year, known = _event_year(block, ("death", "burial")), death
        else:
            marriage, year, known = _event_year(block, ("marriage",)), None, None
            if marriage is not None and birth is not None:
                age = marriage - birth
                score += EVIDENCE if MARRIAGE_AGE[0] <= age <= MARRIAGE_AGE[1] else -EVIDENCE
        if year is not None and known is not None:
            score += EVIDENCE if abs(year - known) <= YEAR_TOLERANCE else -EVIDENCE
    elif person.role in ("father", "mother") and target_xrefs:
        is_parent = any(xref in parents_of(conn, t_ged, t) and ged == t_ged for t_ged, t in target_xrefs)
        score += EVIDENCE if is_parent else -EVIDENCE
    return round(score, 2)


def _candidates(conn, ref: str, ged_file: str | None = None) -> list[tuple[str, str]]:
    tokens = normalize(ref).split()
    if not tokens:
        return []
    where = " AND ".join("names_norm LIKE ?" for _ in tokens) + (" AND ged_file = ?" if ged_file else "")
    return [(r["ged_file"], r["xref"]) for r in conn.execute(
        "SELECT ged_file, xref FROM persons WHERE " + where, [f"%{t}%" for t in tokens] + ([ged_file] if ged_file else []))]


def propose_links(conn: sqlite3.Connection, path: Path, block: TagBlock, ged_file: str | None = None) -> list[Proposal]:
    """One proposal per quoted person, targets first (parents are checked against the resolved target). With
    `ged_file` only that tree is searched (the tree of the KB folder, see trees.yaml)."""
    quoted = [p for p in block.people if not p.linked]
    order = sorted(quoted, key=lambda p: not (p.role in _TARGET_ROLES or p.target))
    target_xrefs: list[tuple[str, str]] = []
    for p in block.people:  # targets already linked by id
        if p.linked and p.target:
            target_xrefs += [(g, f"@{p.ref.strip('@')}@") for (g,) in
                             conn.execute("SELECT ged_file FROM persons WHERE xref = ?", (f"@{p.ref.strip('@')}@",))
                             if ged_file is None or g == ged_file]
    proposals = []
    for person in order:
        scored = []
        for ged, xref in _candidates(conn, person.ref, ged_file):
            row = conn.execute("SELECT given, surname FROM persons WHERE ged_file = ? AND xref = ?", (ged, xref)).fetchone()
            events = event_rows(conn, ged, xref)
            birth = first_event(events, BIRTH_TYPES)
            scored.append(Candidate(xref.strip("@"), ged, " ".join(f"{row['given'] or ''} {row['surname'] or ''}".split()),
                                    birth["date_raw"] if birth is not None else None,
                                    _score(conn, block, person, ged, xref, target_xrefs)))
        scored.sort(key=lambda c: (-c.score, c.name, c.xref))
        chosen = scored[0] if scored and scored[0].score >= MIN_SCORE and (
            len(scored) == 1 or scored[1].score < scored[0].score) else None
        if chosen is not None and person.target:
            target_xrefs.append((chosen.ged_file, f"@{chosen.xref}@"))
        proposals.append(Proposal(str(path), person.ref, person.role, scored, chosen))
    return proposals
