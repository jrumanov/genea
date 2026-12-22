"""Swap the base of the links in Gramps citations (e.g. after the Immich or Perlite address changed).

The links sit in notes on the citation (one per line) and, in older write-backs, in the citation page. Only text that
starts with one of the old bases is touched, and a note that carries styling tags is left alone (a changed length
would shift the tags)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from genea.gramps.client import Conflict, GrampsClient

Replacement = tuple[str, str]  # old base, new base


@dataclass
class Change:
    kind: str  # "notes" or "citations"
    handle: str
    gramps_id: str
    urls: list[tuple[str, str]] = field(default_factory=list)  # (old link, new link), first occurrence each


@dataclass
class Plan:
    changes: list[Change] = field(default_factory=list)
    styled: list[str] = field(default_factory=list)  # gramps ids of notes skipped because they carry tags


@dataclass
class Result:
    written: int = 0
    failed: dict[str, str] = field(default_factory=dict)  # gramps id -> why


def parse_replacements(specs: list[str]) -> list[Replacement]:
    out: list[Replacement] = []
    for spec in specs:
        old, sep, new = spec.partition("=")
        old, new = old.strip().rstrip("/"), new.strip().rstrip("/")
        if not sep or not old.startswith(("http://", "https://")) or not new.startswith(("http://", "https://")):
            raise ValueError(f"'{spec}' is not OLD=NEW with two http(s) addresses, e.g. "
                             f"https://immich.example.ts.net=http://immich.home")
        out.append((old, new))
    return out


def _pattern(old: str) -> re.Pattern[str]:
    return re.compile(re.escape(old) + r"(?=[/\s]|$)")


def rewrite(text: str, replacements: list[Replacement]) -> tuple[str, list[tuple[str, str]]]:
    """The text with every old base replaced, and the (old link, new link) pairs it changed."""
    pairs: list[tuple[str, str]] = []
    for old, new in replacements:
        for m in re.finditer(re.escape(old) + r"(?=[/\s]|$)\S*", text):
            link = m.group(0)
            pairs.append((link, new + link[len(old):]))
        text = _pattern(old).sub(new, text)
    return text, pairs


def plan_relink(client: GrampsClient, replacements: list[Replacement]) -> Plan:
    plan = Plan()
    for row in client.list_all("notes", "handle,gramps_id,text"):
        text = row.get("text") or {}
        _, pairs = rewrite(text.get("string", ""), replacements)
        if not pairs:
            continue
        if text.get("tags"):
            plan.styled.append(row.get("gramps_id", row["handle"]))
            continue
        plan.changes.append(Change("notes", row["handle"], row.get("gramps_id", ""), pairs))
    for row in client.list_all("citations", "handle,gramps_id,page"):
        _, pairs = rewrite(row.get("page") or "", replacements)
        if pairs:
            plan.changes.append(Change("citations", row["handle"], row.get("gramps_id", ""), pairs))
    return plan


def apply_relink(client: GrampsClient, plan: Plan, replacements: list[Replacement]) -> Result:
    """Write each change on a fresh copy of the object, so an edit made meanwhile in Gramps Web is not overwritten."""
    result = Result()
    for change in plan.changes:
        label = f"{change.kind[:-1]} {change.gramps_id or change.handle}"
        try:
            obj, etag = client.get(change.kind, change.handle)
            if change.kind == "notes":
                text = obj.get("text") or {}
                if text.get("tags"):
                    result.failed[label] = "the note was styled meanwhile"
                    continue
                new, pairs = rewrite(text.get("string", ""), replacements)
                obj["text"] = {**text, "string": new}
            else:
                new, pairs = rewrite(obj.get("page") or "", replacements)
                obj["page"] = new
            if not pairs:  # someone already changed it
                continue
            client.update(change.kind, change.handle, obj, etag)
            result.written += 1
        except Conflict:
            result.failed[label] = "changed on the server meanwhile; run it again"
        except Exception as exc:  # one object must not stop the others
            result.failed[label] = str(exc)
    return result
