"""The preview of `analysis collect` proposals: citations hang under their event, never under the person."""

from __future__ import annotations

from genea.analysis.models import Proposal
from genea.analysis.preview import EventBlock, Group, Item
from genea.analysis.sourcenote import event_description
from genea.collect.build import ExistingCitations
from genea.collect.reading import Doubt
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
    life = " – ".join(scope.person.get(k) or "?" for k in ("birth", "death"))
    person = Group("PERSON", scope.person.get("gramps_id"),
                   f"{scope.person.get('name', '')} ({scope.person.get('gramps_id')})".strip()
                   + (f", {life}" if life != "? – ?" else ""))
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
    new_places: set[str] = set()

    def cite(block: EventBlock, on: str, p: Proposal, note: str | None) -> None:
        pl = p.payload
        ref = pl["citation"]
        kind = "citation" if ref == "new" else "reuse"
        block.items.append(Item(kind, on, f"{pl['doc']}: {pl.get('page')} ({_cite_name(ref)})", p.id,
                                existing=not (ref == "new" or ref.startswith("new:"))))
        if ref == "new" and note:
            block.items.append(Item("note", "CITATION", note, p.id))

    for p in proposals:
        pl = p.payload
        if p.operation == "cite_event":
            ev = events.get(pl["event_key"])
            if ev is None:
                person.own.append(Item("citation", "PERSON", f"{pl['doc']}: {pl.get('page')}", p.id,
                                       ["ERROR: a citation can only hang on an event, not on the person"]))
                continue
            cite(block_of(ev), _on(ev.key, ev.type), p, pl.get("note"))
        elif p.operation == "add_event":
            owner = pl["owner"]
            group = groups.get(owner.split(":")[1], person) if owner.startswith("family:") else person
            on = ("FAMILY EVENT " if owner.startswith("family:") else "EVENT ") + pl["tag"]
            place, flags = _place(pl)
            description = event_description(pl)
            label = ", ".join(x for x in (f"{pl['tag']} {pl.get('date') or ''}".strip(), place,
                                          description) if x)
            block = EventBlock(label, False)
            block.items.append(Item("event", on, label, p.id, flags))
            match = pl.get("place_match") or {}
            if pl.get("place") and not match.get("handle") and not match.get("candidates") \
                    and pl["place"] not in new_places:
                new_places.add(pl["place"])
                block.items.append(Item("place", on, pl["place"], p.id))
            if pl.get("note"):
                block.items.append(Item("note", on, pl["note"], p.id))
            cite(block, on, p, pl.get("note_links"))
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


def _place(pl: dict) -> tuple[str, list[str]]:
    """The place part of a new event's label, and an ERROR when several tree places fit."""
    name = pl.get("place")
    if not name:
        return "", []
    match = pl.get("place_match") or {}
    if match.get("candidates"):
        return f"place {name}", [f"ERROR: place {name!r} matches several places in Gramps "
                                 f"({', '.join(match['candidates'])}); apply refuses"]
    if match.get("handle"):
        flags = [f"WARNING: place matched by name ending: {match.get('title')}"] if match.get("suffix") else []
        return f"{match.get('title') or name} (in Gramps)", flags
    return f"+ new place {name}", []


def doubts_section(doubts: list[tuple[str, list[Doubt]]], links: dict[str, list[tuple[str, str]]],
                   perlites: dict[str, str | None] | None = None) -> list[str]:
    """The "Reading doubts" section: per document, what the reader was unsure of in the transcription, with the
    Immich link of the page (or of every page) and the perlite link of the md when it has one. Review only: doubts
    never become proposals."""
    out: list[str] = []
    for doc, items in doubts:
        if not items:
            continue
        out += [f"### {doc}", ""]
        md = (perlites or {}).get(doc)
        for d in items:
            pages = [(label, url) for label, url in links.get(doc, []) if d.page is None or label == d.page]
            out.append(f"- [{d.page or 'whole document'}] {d.text}")
            out += [f"  - immich{label}: {url}" for label, url in pages] or ["  - no Immich link"]
            if md:
                out.append(f"  - perlite: {md}")
        out.append("")
    return ["## Reading doubts", "", *out] if out else []
