"""Steps 2-3 data of `analysis collect`: the person's events in the Gramps tree, spouse families included."""

from __future__ import annotations

from pydantic import BaseModel

from genea.gramps.client import GrampsClient, GrampsError
from genea.ingest.gedcom.dates import MONTHS

_MONTH_NAMES = {v: k for k, v in MONTHS.items()}
_MODIFIERS = {1: "BEF", 2: "AFT", 3: "ABT"}


class ScopeEvent(BaseModel):
    key: str
    handle: str
    type: str
    date: str
    place: str
    change: int
    citations: list[str]


class TreeScope(BaseModel):
    person: dict
    families: list[str]
    events: list[ScopeEvent]


def _part(day: int, month: int, year: int) -> str:
    return " ".join(str(x) for x in (day or None, _MONTH_NAMES.get(month) if month else None, year) if x)


def date_text(gramps_date: dict | None) -> str:
    if not gramps_date:
        return ""
    v = gramps_date.get("dateval") or []
    if len(v) < 3 or not v[2]:
        return gramps_date.get("text") or ""
    first = _part(v[0], v[1], v[2])
    mod = gramps_date.get("modifier") or 0
    if mod in (4, 5) and len(v) >= 7:
        a, b = ("BET", "AND") if mod == 4 else ("FROM", "TO")
        return f"{a} {first} {b} {_part(v[4], v[5], v[6])}"
    prefix = _MODIFIERS.get(mod)
    return f"{prefix} {first}" if prefix else first


def _place(client: GrampsClient, handle: str) -> str:
    if not handle:
        return ""
    try:
        place, _ = client.get("places", handle)
    except GrampsError:
        return ""
    return (place.get("profile") or {}).get("name") or (place.get("name") or {}).get("value") or place.get("title", "")


def _events(client: GrampsClient, owner: dict, prefix: str) -> list[ScopeEvent]:
    out = []
    for ref in owner.get("event_ref_list") or []:
        ev, _ = client.get("events", ref["ref"])
        out.append(ScopeEvent(key=f"{prefix}{ref['ref']}", handle=ref["ref"], type=str(ev.get("type", "")),
                              date=date_text(ev.get("date")), place=_place(client, ev.get("place", "")),
                              change=int(ev.get("change") or 0), citations=list(ev.get("citation_list") or [])))
    return out


def read_scope(client: GrampsClient, person_gid: str) -> TreeScope:
    person = client.find_by_gramps_id("people", person_gid)
    if person is None:
        raise GrampsError(f"no person {person_gid} in the tree")
    prof = person.get("profile") or {}
    info = {"gramps_id": person_gid, "handle": person["handle"],
            "name": f"{prof.get('name_given', '')} {prof.get('name_surname', '')}".strip(),
            "birth": (prof.get("birth") or {}).get("date", ""), "death": (prof.get("death") or {}).get("date", "")}
    events = _events(client, person, "person:")
    families = []
    for fh in person.get("family_list") or []:  # spouse families only, never parent_family_list
        fam, _ = client.get("families", fh)
        families.append(fam["gramps_id"])
        events += _events(client, fam, f"family:{fam['gramps_id']}:")
    return TreeScope(person=info, families=families, events=events)
