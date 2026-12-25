"""The grouped preview of what `genea analysis apply` would write: one section per person or family, events
under it, citations under their event, notes under the person (`genea.collect.preview` fills it)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from genea.analysis.sourcenote import strip_footer


@dataclass
class Item:
    kind: Literal["event", "citation", "reuse", "note", "place", "change", "other", "context"]
    on: str  # what it hangs on: PERSON, FAMILY, EVENT BIRT, FAMILY EVENT MARR, PERSON (from note), CITATION, ...
    text: str
    proposal_id: str
    flags: list[str] = field(default_factory=list)
    existing: bool = False  # a "reuse" of a citation already in Gramps (not one this run creates)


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


_MARK = {"change": "~", "other": "!", "reuse": "=", "context": "·"}


def _items(group: Group) -> list[Item]:
    return [i for b in group.events for i in b.items] + group.own


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def _counts(items: list[Item]) -> str:
    """'+1 event, +0 places, +1 citation (on 4 events), +2 notes': a new citation is counted once, however many
    events it is added to; reused existing citations and changes only when there are any."""
    def n(kind: str) -> int:
        return sum(i.kind == kind for i in items)

    attached = n("citation") + n("reuse")
    existing = sum(i.kind == "reuse" and i.existing for i in items)
    parts = [f"+{_plural(n('event'), 'event')}", f"+{_plural(n('place'), 'place')}",
             f"+{_plural(n('citation'), 'citation')} (on {_plural(attached, 'event')})"]
    if existing:
        parts.append(f"={_plural(existing, 'existing citation')} reused")
    parts.append(f"+{_plural(n('note'), 'note')}")
    if n("change"):
        parts.append(f"~{_plural(n('change'), 'change')}")
    return ", ".join(parts)


def _lines(item: Item) -> list[str]:
    """The item's text lines; a note loses its genea footer and blank lines."""
    text = strip_footer(item.text) if item.kind == "note" else item.text
    return [line for line in text.splitlines() if line.strip()] or [""]


def _rows(items: list[Item], indent: str) -> list[str]:
    out = []
    for item in items:
        pad = indent + ("  " if item.on == "CITATION" else "")  # the link note hangs under its citation
        flags = "".join(f" {flag}" if flag.startswith("ERROR") else f" WARNING: {flag}" for flag in item.flags)
        first, *rest = _lines(item)
        word = "citation" if item.kind == "reuse" else item.kind
        out.append(f"{pad}- {_MARK.get(item.kind, '+')} {word} on {item.on}: {first} [{item.proposal_id}]{flags}")
        out += [f"{pad}    {line}" for line in rest]
    return out


def _flags(items: list[Item]) -> str:
    return "".join(f" {f}" if f.startswith(("ERROR", "WARNING")) else f" WARNING: {f}" for i in items for f in i.flags)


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
                own = [i for i in block.items if i.kind in ("event", "place")]
                out.append(f"- + {block.label}{_flags(own)}")
                out += _rows([i for i in block.items if i.kind not in ("event", "place")], "  ")
        out += _rows(group.own, "")
        out.append("")
    return "\n".join(out)
