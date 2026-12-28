"""Steps 2-3 data of `analysis collect`: the person's events in the Gramps tree, spouse families included."""

from __future__ import annotations

from pydantic import BaseModel

from genea.gramps.client import GrampsError
from genea.gramps.local import TreeReader
from genea.gramps.resolve import _show_date, _type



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
    changes: dict[str, int] = {}  # "person" and spouse-family ids -> their `change`, checked again by apply


def date_text(gramps_date: dict | None) -> str:
    """The Gramps date as GEDCOM text, with BEF/AFT/ABT/EST/CAL and a Julian marker (not on ranges)."""
    if not gramps_date:
        return ""
    text = _show_date(gramps_date)
    if text == "no date":
        return ""
    if gramps_date.get("calendar") == 1 and (gramps_date.get("modifier") or 0) not in (4, 5):
        text = f"@#DJULIAN@ {text}"
    return text


def _place(client: TreeReader, handle: str) -> str:
    if not handle:
        return ""
    try:
        place, _ = client.get("places", handle, profile=True)
    except GrampsError:
        return ""
    return (place.get("profile") or {}).get("name") or (place.get("name") or {}).get("value") or place.get("title", "")


def _events(client: TreeReader, owner: dict, prefix: str) -> list[ScopeEvent]:
    out = []
    for ref in owner.get("event_ref_list") or []:
        ev, _ = client.get("events", ref["ref"])
        out.append(ScopeEvent(key=f"{prefix}{ref['ref']}", handle=ref["ref"], type=_type(ev),
                              date=date_text(ev.get("date")), place=_place(client, ev.get("place", "")),
                              change=int(ev.get("change") or 0), citations=list(ev.get("citation_list") or [])))
    return out


def read_scope(client: TreeReader, person_gid: str) -> TreeScope:
    person = client.find_by_gramps_id("people", person_gid)
    if person is None:
        raise GrampsError(f"no person {person_gid} in the tree")
    prof = person.get("profile") or {}
    info = {"gramps_id": person_gid, "handle": person["handle"],
            "name": f"{prof.get('name_given', '')} {prof.get('name_surname', '')}".strip(),
            "birth": (prof.get("birth") or {}).get("date", ""), "death": (prof.get("death") or {}).get("date", "")}
    events = _events(client, person, "person:")
    changes = {"person": int(person.get("change") or 0)}
    families = []
    for fh in person.get("family_list") or []:  # spouse families only, never parent_family_list
        fam, _ = client.get("families", fh)
        families.append(fam["gramps_id"])
        changes[fam["gramps_id"]] = int(fam.get("change") or 0)
        events += _events(client, fam, f"family:{fam['gramps_id']}:")
    return TreeScope(person=info, families=families, events=events, changes=changes)
