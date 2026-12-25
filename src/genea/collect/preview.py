"""The preview of `analysis collect` proposals: citations hang under their event, never under the person."""

from __future__ import annotations

from genea.analysis.models import Proposal
from genea.analysis.preview import EventBlock, Group, Item
from genea.collect.build import ExistingCitations
from genea.collect.scope import ScopeEvent, TreeScope


def _label(ev: ScopeEvent) -> str:
    return ", ".join(x for x in (f"{ev.type} {ev.date}".strip(), ev.place) if x)


def _on(key: str, type_: str) -> str:
    return ("FAMILY EVENT " if key.startswith("family:") else "EVENT ") + _tag(type_)


_TAGS = {"Birth": "BIRT", "Death": "DEAT", "Marriage": "MARR", "Baptism": "BAPM", "Christening": "CHR",
         "Burial": "BURI", "Divorce": "DIV", "Residence": "RESI", "Census": "CENS", "Occupation": "OCCU"}


def _tag(type_: str) -> str:
    return _TAGS.get(type_, type_)


def collect_preview(scope: TreeScope, proposals: list[Proposal], existing: ExistingCitations) -> list[Group]:
    """One group for the person and one per spouse family; events carry their existing and proposed citations."""
    person = Group("PERSON", scope.person.get("gramps_id"),
                   f"{scope.person.get('name', '')} ({scope.person.get('gramps_id')})".strip())
    groups = {"person": person} | {f: Group("FAMILY", f, f) for f in scope.families}
    events = {e.key: e for e in scope.events}
    blocks: dict[str, EventBlock] = {}

    def group_of(key: str) -> Group:
        return groups.get(key.split(":")[1], person) if key.startswith("family:") else person

    def block_of(ev: ScopeEvent) -> EventBlock:
        if ev.key not in blocks:
            blocks[ev.key] = EventBlock(_label(ev), True)
            group_of(ev.key).events.append(blocks[ev.key])
            for handle in ev.citations:
                blocks[ev.key].items.append(Item("context", _on(ev.key, ev.type),
                                                 f"existing citation {handle}", ""))
        return blocks[ev.key]

    for ev in scope.events:
        if ev.citations:
            block_of(ev)
    for p in proposals:
        pl = p.payload
        if p.operation == "cite_event":
            ev = events.get(pl["event_key"])
            if ev is None:
                person.own.append(Item("citation", "PERSON", f"{pl['doc']}: {pl.get('page')}", p.id,
                                       ["ERROR: a citation can only hang on an event, not on the person"]))
                continue
            block_of(ev).items.append(Item("citation", _on(ev.key, ev.type), f"{pl['doc']}: {pl.get('page')}"
                                           f" ({_cite_name(pl['citation'])})", p.id))
        elif p.operation == "add_event":
            owner = pl["owner"]
            group = groups.get(owner.split(":")[1], person) if owner.startswith("family:") else person
            on = ("FAMILY EVENT " if owner.startswith("family:") else "EVENT ") + pl["tag"]
            label = ", ".join(x for x in (f"{pl['tag']} {pl.get('date') or ''}".strip(), pl.get("place")) if x)
            block = EventBlock(label, False)
            block.items.append(Item("event", on, label, p.id))
            block.items.append(Item("note", on, pl["note"], p.id))
            block.items.append(Item("citation", on, f"{pl['doc']}: {pl.get('page')} ({_cite_name(pl['citation'])})",
                                    p.id))
            group.events.append(block)
        elif p.operation == "add_note":
            person.own.append(Item("note", "PERSON", pl["text"], p.id))
        else:
            person.own.append(Item("other", "PERSON", p.operation, p.id, [f"ERROR: unexpected {p.operation}"]))
    return [g for g in groups.values() if g.events or g.own]


def _cite_name(citation: str) -> str:
    if citation == "new" or citation.startswith("new:"):
        return "new citation" if citation == "new" else "reuses the new citation"
    return f"existing citation {citation}"
