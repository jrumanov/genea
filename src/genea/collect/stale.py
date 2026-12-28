"""Which document readings must be redone because the Gramps tree changed since they were made."""

from __future__ import annotations

from genea.collect.reading import Reading
from genea.collect.scope import TreeScope
from genea.gramps.resolve import TAG_TO_GRAMPS


def stale_readings(old: TreeScope, now: TreeScope, readings: list[Reading]) -> list[str]:
    """Doc paths to read again: an event a reading cites or disputes is gone, or an event type it proves or adds
    was added or changed (its `change` differs) in the tree."""
    old_by, now_by = {e.key: e for e in old.events}, {e.key: e for e in now.events}
    moved = {e.type for k, e in now_by.items() if k not in old_by or old_by[k].change != e.change}
    out = []
    for r in readings:
        keys = [p.key for p in r.proves] + [c.key for c in r.conflicts]
        types = {now_by[p.key].type for p in r.proves if p.key in now_by}
        types |= {TAG_TO_GRAMPS.get(n.tag, n.tag) for n in r.new_events}
        if any(k not in now_by for k in keys) or types & moved:
            out.append(r.doc)
    return out
