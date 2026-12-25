"""The grouped preview of what `genea analysis apply` would write: one section per person or family, events
under it, citations under their event, notes under the person (`genea.collect.preview` fills it)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal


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
