"""Step 4 of `analysis collect`: validated readings become proposals; nothing that exists is changed."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit

from genea.analysis import store
from genea.analysis.models import Proposal
from genea.analysis.sourcenote import NOTE_FOOTER, note_text, strip_footer
from genea.collect.reading import Reading
from genea.collect.scope import ScopeEvent, TreeScope
from genea.collect.select import SelectedDoc
from genea.gramps.client import GrampsClient
from genea.gramps.dates import to_gramps_date
from genea.gramps.resolve import Resolver
from genea.links import CitationLinks
from genea.tools.models import SourceRef

_URL = re.compile(r"https?://\S+")

EVENT_SK = {"Birth": "Narodenie", "Baptism": "Krst", "Christening": "Krst", "Death": "Úmrtie", "Burial": "Pohreb",
            "Marriage": "Sobáš", "Divorce": "Rozvod", "Engagement": "Zásnuby", "Residence": "Bydlisko",
            "Occupation": "Povolanie", "Census": "Sčítanie ľudu", "Emigration": "Vysťahovanie",
            "Immigration": "Prisťahovanie", "Confirmation": "Birmovka", "Education": "Vzdelanie"}


def normalise_perlite(url: str) -> str:
    """One spelling of a Perlite URL: lower-case scheme/host, '03-documents', '-' in the file name, no trailing slash."""
    parts = urlsplit(url.strip())
    path = unquote(parts.path).rstrip("/").replace("03 documents", "03-documents")
    folder, sep, name = path.rpartition("/")
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), folder + sep + name.replace("~", "-"), "", ""))


def _gid_num(gid: str) -> tuple[int, str]:
    digits = re.sub(r"\D", "", gid)
    return (int(digits) if digits else 1 << 62, gid)


class ExistingCitations:
    """Normalised Perlite URL -> the oldest citation (handle, gramps_id) whose note carries it."""

    def __init__(self, by_url: dict[str, tuple[str, str]]):
        self.by_url = by_url

    @classmethod
    def from_tree(cls, client: GrampsClient) -> ExistingCitations:
        notes = {n["handle"]: (n.get("text") or {}).get("string", "")
                 for n in client.list_all("notes", "handle,text")}
        by_url: dict[str, tuple[str, str]] = {}
        for c in client.list_all("citations", "handle,gramps_id,note_list"):
            for nh in c.get("note_list") or []:
                for url in _URL.findall(notes.get(nh, "")):
                    key = normalise_perlite(url)
                    old = by_url.get(key)
                    if old is None or _gid_num(c.get("gramps_id", "")) < _gid_num(old[1]):
                        by_url[key] = (c["handle"], c.get("gramps_id", ""))
        return cls(by_url)

    def find(self, url: str | None) -> tuple[str, str] | None:
        return self.by_url.get(normalise_perlite(url)) if url else None


def _date_key(ev: ScopeEvent) -> tuple:
    try:
        d = to_gramps_date(ev.date).get("dateval") or [0, 0, 0]
    except ValueError:
        return (1, 0, 0, 0)
    return (0 if d[2] else 1, d[2], d[1], d[0])


def immich_links(doc: SelectedDoc, links: CitationLinks) -> list[tuple[str, str]]:
    """(page label, Immich URL) of each page image of the document that Immich knows."""
    out = []
    if links.s.immich_url_remote:
        for label, image in doc.images:
            if asset := links._asset(Path(image)):
                out.append((label, f"{links.s.immich_url_remote.rstrip('/')}/photos/{asset}"))
    return out


def _links_note(doc: SelectedDoc, links: CitationLinks) -> str | None:
    lines = [f"immich{label}: {url}" for label, url in immich_links(doc, links)]
    if doc.perlite:
        lines.append(f"perlite: {doc.perlite}")
    return note_text("\n".join(lines)) if lines else None


def _norm(line: str) -> str:
    return " ".join(line.split())


def build_proposals(scope: TreeScope, docs: list[SelectedDoc], readings: list[Reading],
                    existing: ExistingCitations, person_notes: list[str], links: CitationLinks) -> list[Proposal]:
    by_path = {d.path: d for d in docs}
    events = {e.key: e for e in scope.events}
    known = {_norm(line) for n in person_notes if NOTE_FOOTER in n
             for line in strip_footer(n).splitlines() if line.strip()}
    created = store.now()
    new_cited: set[str] = set()

    def citation(doc: SelectedDoc) -> tuple[str, str | None]:
        """("new", note) the first time a document needs a new citation, then "new:<doc>"; or an existing handle."""
        found = existing.find(doc.perlite)
        if found:
            return found[0], None
        if doc.path in new_cited:
            return f"new:{doc.path}", None
        new_cited.add(doc.path)
        return "new", _links_note(doc, links)

    def proposal(operation: str, payload: dict, doc: str, rationale: str) -> Proposal:
        return Proposal(id="", author="claude", operation=operation, payload=payload,
                        sources=[SourceRef(file=doc)], rationale=rationale, created=created)

    cites: list[tuple[ScopeEvent, SelectedDoc, str]] = []
    adds, leads, todos = [], [], []
    for r in readings:
        doc = by_path.get(r.doc)
        if doc is None:
            continue
        conflicted = {c.key for c in r.conflicts}
        for p in r.proves:
            ev = events.get(p.key)
            if ev is None or p.key in conflicted:
                continue
            found = existing.find(doc.perlite)
            if found and found[0] in ev.citations:
                continue  # already cited on this event
            cites.append((ev, doc, p.quote))
        adds.extend((doc, n) for n in r.new_events)
        for c in r.conflicts:
            ev = events.get(c.key)
            if ev is None:
                continue
            tree_value = ev.date if c.field == "date" else ev.place
            todos.append((r.doc, f"{EVENT_SK.get(ev.type, ev.type)}: v strome {tree_value or '–'}, "
                                 f"v dokumente {c.document_value} ({r.doc})"))
        for lead in r.leads:
            name = f"{lead.name} ({lead.id})" if lead.id else lead.name
            leads.append((r.doc, f"{name} – {lead.fact} – {r.doc}"))
        todos.extend((r.doc, t.strip()) for t in r.todos)

    def order(item):
        ev = item[0]
        return (0 if ev.key.startswith("person:") else 1, _date_key(ev))

    out: list[Proposal] = []
    for ev, doc, quote in sorted(cites, key=order):
        handle, note = citation(doc)
        out.append(proposal("cite_event", {"event_key": ev.key, "doc": doc.path, "citation": handle,
                                           "page": doc.title, "note": note}, doc.path, quote))
    for doc, n in adds:
        handle, note = citation(doc)
        out.append(proposal("add_event", {"owner": n.owner, "tag": n.tag, "date": n.date, "place": n.place,
                                          "address": n.address, "note": n.note, "doc": doc.path,
                                          "citation": handle, "page": doc.title, "note_links": note},
                            doc.path, n.note))
    new_leads = []
    for d, line in leads:
        if _norm(line) not in known:
            known.add(_norm(line))
            new_leads.append((d, line))
    if new_leads:
        out.append(proposal("add_note", {"text": note_text("Leads:\n" + "\n".join(l for _, l in new_leads)), "kind": "note"},
                            new_leads[0][0], "Leads"))
        out[-1].sources = [SourceRef(file=d) for d in dict.fromkeys(d for d, _ in new_leads)]
    for d, text in todos:
        if _norm("TODO: " + text) in known or _norm(text) in known:
            continue
        known.add(_norm("TODO: " + text))
        out.append(proposal("add_note", {"text": note_text(text, "todo"), "kind": "todo"}, d, text))
    for i, p in enumerate(out, 1):
        p.id = f"p-{i}"
    return out


def resolve_places(proposals: list[Proposal], resolver: Resolver) -> None:
    """Record on each new event how its place maps to the tree, so the preview shows what apply will do."""
    for p in proposals:
        if p.operation == "add_event" and p.payload.get("place"):
            m = resolver.match_place(p.payload["place"])
            p.payload["place_match"] = {"handle": m.handle, "title": m.title, "candidates": m.candidates,
                                     "suffix": m.suffix}
