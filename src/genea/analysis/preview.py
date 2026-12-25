"""The preview of what `genea analysis apply` would write, grouped by the record it lands on.

It resolves every proposal with the same Resolver apply uses (read-only Gramps calls), so it shows the records,
places and citations apply would create or change, each labelled with what it hangs on (person, family, event, ...).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

import httpx

from genea.analysis.models import Analysis, Proposal
from genea.analysis.sourcenote import citation_page, event_description, note_text, superseded_text
from genea.changes.export import describe_operation
from genea.gramps.client import GrampsClient, GrampsError, open_client
from genea.gramps.credentials import CredentialsMissing
from genea.gramps.dates import same_date
from genea.gramps.resolve import Resolver, Stale, Target, _show_date, gramps_id
from genea.gramps.write import _shared_citation
from genea.links import Cite, CitationLinks, same_citation
from genea.tools.base import ToolContext

NEW_PLACE = "(new, will be created in Gramps)"
SKIPPED = "(already on this record, nothing is written)"


@dataclass
class Item:
    kind: Literal["event", "citation", "reuse", "note", "place", "change", "other", "context"]
    on: str  # what it hangs on: PERSON, FAMILY, EVENT BIRT, FAMILY EVENT MARR, PERSON (from note), CITATION, ...
    text: str
    proposal_id: str
    flags: list[str] = field(default_factory=list)


@dataclass
class EventBlock:
    label: str
    existing: bool  # the event is already in Gramps
    items: list[Item] = field(default_factory=list)


@dataclass
class Group:
    kind: Literal["PERSON", "FAMILY"]
    gramps_id: str | None  # None: a person apply will create
    title: str
    events: list[EventBlock] = field(default_factory=list)
    own: list[Item] = field(default_factory=list)  # items of the person or family itself


class _Citations:
    """What `write._shared_citation` needs of its writer: the client and the tree's citations, read once; plus the
    citations earlier proposals of this run create (apply re-reads the tree before each proposal, so it reuses them)."""

    def __init__(self, client: GrampsClient):
        self.client = client
        self.tree_citations: list[dict] | None = None
        self.planned: list[tuple[str, str, Cite, str]] = []  # (document source, plain page, cite, proposal id)


def citation_state(cache: _Citations, owner: dict | None, document_source: str | None, plain: str, cite: Cite,
                   proposal_id: str = "") -> tuple[Literal["new", "reused", "skipped", "planned"], str]:
    """What apply does with a Genea citation and what it names: the same checks as write._cite, in the same order.

    skipped: already on the record. reused: a citation of the tree, named by its Gramps id. planned: one an earlier
    proposal of this run creates, named by that proposal. new: apply creates it (and the preview remembers it)."""
    if not document_source:
        return "new", ""
    for handle in (owner or {}).get("citation_list") or []:
        c, _ = cache.client.get("citations", handle)
        notes = [(cache.client.get("notes", n)[0].get("text") or {}).get("string", "") for n in c.get("note_list") or []]
        if c.get("source_handle") == document_source and same_citation(c.get("page") or "", notes, plain, cite):
            return "skipped", ""
    if cache.tree_citations is None:
        cache.tree_citations = cache.client.list_all("citations", "handle,gramps_id,source_handle,page,note_list")
    if shared := _shared_citation(cache, document_source, plain, cite):  # type: ignore[arg-type]
        gid = next((c.get("gramps_id") for c in cache.tree_citations if c["handle"] == shared), None)
        return "reused", gid or shared
    for source, page, planned_cite, pid in cache.planned:
        if source == document_source and same_citation(planned_cite.page, [planned_cite.note or ""], plain, cite):
            return "planned", pid
    cache.planned.append((document_source, plain, cite, proposal_id))
    return "new", ""


def _person_title(obj: dict) -> str:
    name = obj.get("primary_name") or {}
    given = name.get("first_name")
    surname = ((name.get("surname_list") or [{}])[0]).get("surname")
    if not (given or surname):
        profile = obj.get("profile") or {}
        given, surname = profile.get("name_given"), profile.get("name_surname")
    text = " ".join(x for x in (given, surname) if x)
    ident = obj.get("gramps_id")
    return f"{text} ({ident})" if text and ident else text or ident or "?"


def _one_line(p: Proposal) -> str:
    return " ".join(describe_operation(p.operation, p.payload).split())


def _group(resolver: Resolver, p: Proposal, groups: dict[tuple, Group]) -> Group:
    pl = p.payload
    ref = pl.get("person_id") or pl.get("family_id")
    if not ref:  # add_person
        key = ("PERSON", None, p.id)
        title = f"new person {pl.get('given', '')} {pl.get('surname', '')}".strip()
        return groups.setdefault(key, Group("PERSON", None, title))
    try:
        kind, obj = resolver.owner_of(pl)
        title = _person_title(obj) if kind == "PERSON" else obj.get("gramps_id") or ref
        ident = obj.get("gramps_id") or gramps_id(ref)
    except Stale:  # gone from Gramps: the proposal itself is then flagged stale
        kind, title, ident = ("FAMILY" if pl.get("family_id") else "PERSON"), ref, gramps_id(ref)
    return groups.setdefault((kind, ident), Group(kind, ident, title))  # type: ignore[arg-type]


def _block(group: Group, label: str, existing: bool) -> EventBlock:
    for block in group.events:
        if block.label == label and block.existing == existing:
            return block
    block = EventBlock(label, existing)
    group.events.append(block)
    return block


def _place_text(resolver: Resolver, target: Target, title: str | None) -> str:
    if target.place_handle:
        return resolver.place_label(target.place_handle)
    return title or ""


def _place_item(resolver: Resolver, target: Target, on: str, pid: str) -> Item | None:
    if not target.new_place:
        return None
    item = Item("place", on, f"{target.new_place} {NEW_PLACE}", pid)
    similar = resolver.similar_places(target.new_place)
    if similar:
        item.flags.append("similar place exists: " + ", ".join(similar))
    return item


def _citations(resolver: Resolver, cache: _Citations, p: Proposal, target: Target, links: CitationLinks | None,
               owner: dict | None, on: str) -> list[Item]:
    """One citation row per proposal source, each followed by the note with its links."""
    out: list[Item] = []
    for ref in p.sources:
        plain = citation_page(ref)
        cite = links.cite(ref) if links else Cite(plain, None)
        item = Item("citation", on, f"{resolver.document_source}: {cite.page}", p.id)
        if ref.file.endswith(".ged"):
            item.flags.append(f"tree reference in citation: {plain}")
        state, ref_name = citation_state(cache, owner, target.document_source, plain, cite, p.id)
        out.append(item)
        if state == "new":
            if cite.note:
                out.append(Item("note", "CITATION", cite.note, p.id))
            continue
        item.kind = "reuse"
        item.text += {"skipped": f" {SKIPPED}", "reused": f" → reuses citation {ref_name}",
                      "planned": f" → reuses the citation {ref_name} creates"}[state]
    return out


def _replaced(resolver: Resolver, p: Proposal, target: Target, group: Group) -> None:
    if p.conflict is None or p.conflict.decision != "replace" or target.old_event is None:
        return
    tag = (p.anchor or {}).get("type") or p.payload.get("type") or ""
    block = _block(group, resolver.describe_event(target.old_event[1]), True)
    block.items.append(Item("note", f"EVENT {tag} (replaced event)",
                            note_text(superseded_text(p.operation, p.payload)), p.id))


def _add_event(resolver, cache, p, target, links, group) -> None:
    pl = p.payload
    tag = pl["type"]
    on = ("FAMILY EVENT " if group.kind == "FAMILY" else "EVENT ") + tag
    place = _place_text(resolver, target, target.new_place)
    label = ", ".join(x for x in (f"{tag} {pl.get('date') or ''}".strip(), place) if x)
    description = event_description(pl)
    block = _block(group, label, False)
    block.items.append(Item("event", on, label + (f" ({description})" if description else ""), p.id))
    if (item := _place_item(resolver, target, on, p.id)) is not None:
        block.items.append(item)
    if pl.get("note"):
        block.items.append(Item("note", on, note_text(pl["note"]), p.id))
    block.items += _citations(resolver, cache, p, target, links, None, on)
    _replaced(resolver, p, target, group)


def _add_note(resolver, cache, p, target, links, group) -> None:
    group.own.append(Item("note", group.kind, note_text(p.payload["text"], p.payload.get("kind")), p.id))
    owner = (target.reads.get("person") or target.reads.get("family") or (None, None))[1]
    group.own += _citations(resolver, cache, p, target, links, owner, f"{group.kind} (from note)")
    _replaced(resolver, p, target, group)


def _add_source_citation(resolver, cache, p, target, links, group) -> None:
    pl = p.payload
    tag = pl.get("event_type")
    owner = target.reads["owner"][1]
    if tag:
        on = ("FAMILY EVENT " if pl.get("family_id") else "EVENT ") + tag
        block = _block(group, resolver.describe_event(owner), True)
    else:
        on, block = group.kind, None
    if pl["source"] == resolver.document_source and not pl.get("page"):
        items = _citations(resolver, cache, p, target, links, owner, on)
    else:
        page = pl.get("page")
        items = [Item("citation", on, pl["source"] + (f", {page}" if page else ""), p.id)]
    if block is None:
        for item in items:
            if item.kind in ("citation", "reuse"):
                item.flags.append(f"lands on the {group.kind.lower()}, not on an event; add event_type to attach "
                                  "it to one")
        group.own += items
    else:
        block.items += items


def _update_event(resolver, cache, p, target, links, group) -> None:
    pl = p.payload
    event = target.reads["event"][1]
    tag = (p.anchor or {}).get("type") or ""
    block = _block(group, resolver.describe_event(event), True)
    on = f"EVENT {tag}"
    if pl.get("date") and not same_date(event.get("date"), pl["date"]):
        block.items.append(Item("change", on, f"date: {_show_date(event.get('date'))} → {pl['date']}", p.id))
    if pl.get("place"):
        before = resolver.place_label(event["place"]) if event.get("place") else "no place"
        after = resolver.place_label(target.place_handle) if target.place_handle else f"{target.new_place} {NEW_PLACE}"
        if before != after:
            block.items.append(Item("change", on, f"place: {before} → {after}", p.id))


def _link_child(resolver, cache, p, target, links, group) -> None:
    child_id = p.payload["child_id"]
    if child_id.startswith("proposal:"):
        who = f"(new person of {child_id.split(':', 1)[1]})"
    else:
        who = _person_title(resolver.owner_of({"person_id": child_id})[1])
    group.own.append(Item("change", "FAMILY", f"+ child {who}", p.id))


def _add_person(resolver, cache, p, target, links, group) -> None:
    pl = p.payload
    if pl.get("birth_date") or pl.get("birth_place"):
        place = _place_text(resolver, target, pl.get("birth_place"))
        label = ", ".join(x for x in (f"BIRT {pl.get('birth_date') or ''}".strip(), place) if x)
        _block(group, label, False).items.append(Item("event", "EVENT BIRT", label, p.id))
    group.own += _citations(resolver, cache, p, target, links, None, "PERSON")


_BUILDERS = {"add_event": _add_event, "add_note": _add_note, "add_source_citation": _add_source_citation,
             "update_event": _update_event, "link_child": _link_child, "add_person": _add_person}


def plan_preview(resolver: Resolver, proposals: list[Proposal], links: CitationLinks | None = None) -> list[Group]:
    """The proposals as groups by the person or family they land on, in the order they first appear."""
    groups: dict[tuple, Group] = {}
    cache = _Citations(resolver.client)
    for p in proposals:
        group = _group(resolver, p, groups)
        try:
            # a child apply creates in the same run does not exist yet, so there is nothing to resolve
            new_child = p.operation == "link_child" and p.payload["child_id"].startswith("proposal:")
            target = None if new_child else resolver.resolve(p, {})
            _BUILDERS[p.operation](resolver, cache, p, target, links, group)
        except Stale as exc:
            group.own.append(Item("other", group.kind, _one_line(p), p.id, [f"stale: {exc}"]))
        except ValueError as exc:
            group.own.append(Item("other", group.kind, _one_line(p), p.id, [f"will fail: {exc}"]))
    return list(groups.values())


_COUNTED = (("event", "+", "events"), ("place", "+", "places"), ("citation", "+", "citations"), ("note", "+", "notes"),
            ("reuse", "=", "reused"))
_MARK = {"change": "~", "other": "!", "reuse": "=", "context": "·"}


def _items(group: Group) -> list[Item]:
    return [i for b in group.events for i in b.items] + group.own


def _counts(items: list[Item]) -> str:
    parts = [f"{sign}{sum(i.kind == kind for i in items)} {word}" for kind, sign, word in _COUNTED]
    return ", ".join(parts + [f"~{sum(i.kind == 'change' for i in items)} changes"])


def _text(item: Item) -> str:
    """One line of an item's text: the links of a citation note joined, a long note shortened to its first line."""
    if item.on == "CITATION":
        return " / ".join(item.text.splitlines())
    lines = item.text.splitlines() or [""]
    return lines[0] + (" …" if any(line.strip() for line in lines[1:]) else "")


def _rows(items: list[Item], indent: str) -> list[str]:
    out = []
    for item in items:
        pad = indent + ("  " if item.on == "CITATION" else "")  # the link note hangs under its citation
        flags = "".join(f" {flag}" if flag.startswith("ERROR") else f" WARNING: {flag}" for flag in item.flags)
        out.append(f"{pad}- {_MARK.get(item.kind, '+')} {item.kind} on {item.on}: {_text(item)} [{item.proposal_id}]"
                   f"{flags}")
    return out


def render_preview(name: str, groups: list[Group]) -> str:
    """The preview as Markdown: totals, problems, then one section per person or family."""
    every = [i for g in groups for i in _items(g)]
    out = [f"# Genea preview: {name}", f"{_counts(every)} in {len(groups)} records", ""]
    problems = [f"- {i.proposal_id}: {flag}" for i in every for flag in i.flags]
    if problems:
        out += ["## Problems", "", *problems, ""]
    for group in groups:
        out += [f"## {group.kind} {group.title}: {_counts(_items(group))}", ""]
        for block in group.events:
            if block.existing:
                out.append(f"- {block.label} (in Gramps)")
                out += _rows(block.items, "  ")
            else:
                out.append(f"- + {block.label}")
                out += _rows([i for i in block.items if i.kind != "event"], "  ")
        out += _rows(group.own, "")
        out.append("")
    return "\n".join(out)


class PreviewUnavailable(Exception):
    """Gramps Web could not be read, so the preview cannot show what is already there."""


def build_preview(ctx: ToolContext, analysis: Analysis, proposals: list[Proposal],
                  transport: httpx.BaseTransport | None = None) -> str:
    """The preview text of `proposals`, read from Gramps Web (read-only); PreviewUnavailable when it cannot be read."""
    try:
        client = open_client(ctx.kb, analysis.ged_file, transport)
    except (GrampsError, CredentialsMissing, httpx.HTTPError) as exc:
        raise PreviewUnavailable(str(exc)) from exc
    with client:
        try:
            resolver = Resolver(client, ctx.kb.settings.gramps_document_source)
            groups = plan_preview(resolver, proposals, CitationLinks(ctx.kb.settings, ctx.kb.root))
        except (GrampsError, httpx.HTTPError) as exc:
            raise PreviewUnavailable(str(exc)) from exc
    return render_preview(analysis.name, groups)
