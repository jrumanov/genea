"""Step 6 of `analysis collect`: write the whole run to Gramps Web as one transaction, then open the snapshot PR.

Existing citations, their notes and existing notes are never changed; a tree event only gets citation handles
appended to its citation_list. Every object that is updated is read again first, and nothing is posted when its
`change` differs from the scope the proposals were built from.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from uuid import uuid4

import httpx
from pydantic import ValidationError

from genea.analysis import store
from genea.analysis.apply import ApplyResult, _client, _exports, _repo, _title
from genea.analysis.models import Analysis, Proposal, WriteRecord, WrittenObject
from genea.analysis.sourcenote import event_description
from genea.collect.scope import TreeScope
from genea.gramps.client import GrampsClient, GrampsError
from genea.gramps.dates import to_gramps_date
from genea.gramps.raw import RawError, to_raw
from genea.gramps.resolve import TAG_TO_GRAMPS, Resolver
from genea.gramps.snapshot import Exports, Runner, SnapshotError, default_runner, keep_main_head, matches_main, open_pr
from genea.tools.base import ToolError

_NOTHING = "Nothing was written to Gramps Web"
CLASSES = {"people": "Person", "families": "Family", "events": "Event", "notes": "Note", "citations": "Citation",
           "places": "Place"}


def _add_event_ref(owner: dict, event_handle: str, type_name: str, role: str = "Primary") -> dict:
    """The person or family with the event appended; a first Birth or Death also becomes its birth/death event."""
    owner = {**owner, "event_ref_list": [*(owner.get("event_ref_list") or []), {
        "_class": "EventRef", "ref": event_handle, "role": role}]}
    index = len(owner["event_ref_list"]) - 1
    for name, key in (("Birth", "birth_ref_index"), ("Death", "death_ref_index")):
        if type_name == name and owner.get(key, -1) == -1:
            owner[key] = index
    return owner


def load_scope(kb, name: str) -> TreeScope:
    path = store.analysis_dir(kb, name) / "scope.json"
    if not path.is_file():
        raise ToolError(f"{name} has no scope.json; run `genea analysis collect` first.")
    try:
        return TreeScope.model_validate_json(path.read_text(encoding="utf-8"))
    except (ValidationError, OSError) as exc:
        raise ToolError(f"The scope.json of {name} is damaged: {exc}") from exc


class _Plan:
    """The change list of one run: new objects first, then the updated ones."""

    def __init__(self, client: GrampsClient, scope: TreeScope, person: str):
        self.client, self.scope, self.person = client, scope, person
        self.adds: list[tuple[str, dict]] = []  # (kind, object)
        self.updates: dict[tuple[str, str], tuple[dict, dict]] = {}  # (kind, handle) -> (old, new)
        self.touched: dict[str, list[tuple[str, str, bool]]] = {}  # proposal id -> (kind, handle, created)
        self._ids: dict[str, list[str]] = {}

    def _gramps_id(self, kind: str) -> str:
        if not self._ids.get(kind):
            raise AssertionError(f"no Gramps id reserved for {kind}")
        return self._ids[kind].pop(0)

    def reserve(self, counts: dict[str, int]) -> None:
        self._ids = {k: self.client.next_gramps_ids(k, n) for k, n in counts.items() if n}

    def add(self, pid: str, kind: str, obj: dict) -> str:
        handle = uuid4().hex
        self.adds.append((kind, {**obj, "_class": CLASSES[kind], "handle": handle,
                                 "gramps_id": self._gramps_id(kind)}))
        self.touched.setdefault(pid, []).append((kind, handle, True))
        return handle

    def _read(self, kind: str, handle: str, label: str, change: int | None) -> dict:
        key = (kind, handle)
        if key not in self.updates:
            obj, _ = self.client.get(kind, handle)
            if change is not None and int(obj.get("change") or 0) != change:
                raise ToolError(f"Gramps changed since the preview: {label} {obj.get('gramps_id') or handle}. "
                                f"Run `genea analysis collect {self.person}` again.")
            self.updates[key] = (obj, copy.deepcopy(obj))
        return self.updates[key][1]

    def event(self, pid: str, event_key: str) -> dict:
        ev = next((e for e in self.scope.events if e.key == event_key), None)
        if ev is None:
            raise ToolError(f"{pid}: the event {event_key} is not in the scope. "
                            f"Run `genea analysis collect {self.person}` again.")
        obj = self._read("events", ev.handle, "event", ev.change)
        self.touched.setdefault(pid, []).append(("events", ev.handle, False))
        return obj

    def owner(self, pid: str, owner: str) -> tuple[str, dict]:
        if owner == "person":
            kind, handle, key = "people", self.scope.person["handle"], "person"
        else:
            fid = owner.split(":", 1)[1]
            found = self.client.find_by_gramps_id("families", fid)
            if found is None:
                raise ToolError(f"Gramps changed since the preview: family {fid} is gone. "
                                f"Run `genea analysis collect {self.person}` again.")
            kind, handle, key = "families", found["handle"], fid
        obj = self._read(kind, handle, "person" if kind == "people" else "family", self.scope.changes.get(key))
        self.touched.setdefault(pid, []).append((kind, handle, False))
        return kind, obj

    def changes(self) -> list[dict]:
        """The payload of POST /api/transactions/: raw Gramps objects, `old` as the object is stored now."""
        try:
            out = [{"type": "add", "_class": obj["_class"], "handle": obj["handle"], "old": None,
                    "new": to_raw(obj)} for _, obj in self.adds]
            for (kind, handle), (old, new) in self.updates.items():
                raw_old, raw_new = to_raw(old, CLASSES[kind]), to_raw(new, CLASSES[kind])
                if raw_old != raw_new:
                    out.append({"type": "update", "_class": CLASSES[kind], "handle": handle, "old": raw_old,
                                "new": raw_new})
        except RawError as exc:
            raise ToolError(f"{_NOTHING}: {exc}") from exc
        return out


def _counts(proposals: list[Proposal], places: set[str]) -> dict[str, int]:
    counts = {"events": 0, "citations": 0, "notes": 0, "places": len(places)}
    for p in proposals:
        pl = p.payload
        if p.operation in ("cite_event", "add_event") and pl["citation"] == "new":
            counts["citations"] += 1
            counts["notes"] += bool(pl.get("note") if p.operation == "cite_event" else pl.get("note_links"))
        if p.operation == "add_event":
            counts["events"] += 1
            counts["notes"] += bool(pl.get("note"))
        if p.operation == "add_note":
            counts["notes"] += 1
    return counts


def _build(plan: _Plan, proposals: list[Proposal], source: str) -> None:
    unknown = [p.id for p in proposals if p.operation not in ("cite_event", "add_event", "add_note")]
    if unknown:
        raise ToolError(f"{_NOTHING}: {', '.join(unknown)} are not collect proposals.")
    places: dict[str, str | None] = {}
    for p in proposals:
        if p.operation == "add_event" and p.payload.get("place") and p.payload["place"] not in places:
            name, match = p.payload["place"], p.payload.get("place_match")
            if match is None:
                raise ToolError(f"{_NOTHING}: {p.id} has no place match from the preview; run "
                                f"`genea analysis collect {plan.person}` again.")
            if match.get("candidates"):
                raise ToolError(f"{_NOTHING}: {p.id}: place {name!r} matches several places in Gramps "
                                f"({', '.join(match['candidates'])}); fix the place in Gramps or withdraw {p.id}.")
            if match.get("handle"):  # the place the preview showed, never a new lookup
                try:
                    plan.client.get("places", match["handle"])
                except GrampsError as exc:
                    if "404" not in str(exc):
                        raise ToolError(f"{_NOTHING}: place {match['handle']} could not be read: {exc}") from exc
                    raise ToolError(f"Gramps changed since the preview: place {match.get('title') or name} is gone. "
                                    f"Run `genea analysis collect {plan.person}` again.") from exc
            places[name] = match.get("handle")
    reused = dict.fromkeys(p.payload["citation"] for p in proposals if p.operation in ("cite_event", "add_event")
                           and p.payload["citation"] != "new" and not p.payload["citation"].startswith("new:"))
    for handle in reused:  # the only handles written without having been read in this apply
        try:
            plan.client.get("citations", handle)
        except GrampsError as exc:
            if "404" not in str(exc):
                raise ToolError(f"{_NOTHING}: citation {handle} could not be read: {exc}") from exc
            raise ToolError(f"Gramps changed since the preview: citation {handle} is gone. "
                            f"Run `genea analysis collect {plan.person}` again.") from exc
    plan.reserve(_counts(proposals, {k for k, v in places.items() if v is None}))
    new_cites: dict[str, str] = {}  # document -> its new citation in this run

    def note(pid: str, text: str) -> str:
        return plan.add(pid, "notes", {"text": {"_class": "StyledText", "string": text}})

    def citation(p: Proposal, note_text: str | None) -> str:
        ref = p.payload["citation"]
        if ref == "new":
            obj = {"source_handle": source, "page": p.payload.get("page") or ""}
            if note_text:
                obj["note_list"] = [note(p.id, note_text)]
            new_cites[p.payload["doc"]] = plan.add(p.id, "citations", obj)
            return new_cites[p.payload["doc"]]
        if ref.startswith("new:"):
            if ref[4:] not in new_cites:
                raise ToolError(f"{_NOTHING}: {p.id} reuses the new citation of {ref[4:]}, but no proposal "
                                "before it creates one (was it withdrawn?).")
            return new_cites[ref[4:]]
        return ref  # an existing citation: only its handle is added to the event

    for p in proposals:
        pl = p.payload
        if p.operation == "cite_event":
            event = plan.event(p.id, pl["event_key"])
            handle = citation(p, pl.get("note"))
            if handle not in (event.get("citation_list") or []):
                event["citation_list"] = [*(event.get("citation_list") or []), handle]
        elif p.operation == "add_event":
            kind, owner = plan.owner(p.id, pl["owner"])
            type_name = TAG_TO_GRAMPS.get(pl["tag"])
            if type_name is None:
                raise ToolError(f"{_NOTHING}: {p.id}: event type {pl['tag']} has no Gramps event type.")
            event = {"type": type_name, "place": ""}
            if pl.get("date"):
                try:
                    event["date"] = to_gramps_date(pl["date"])
                except ValueError as exc:
                    raise ToolError(f"{_NOTHING}: {p.id}: {exc}") from exc
            if place := pl.get("place"):
                if places[place] is None:
                    places[place] = plan.add(p.id, "places", {"title": place,
                                                              "name": {"_class": "PlaceName", "value": place}})
                event["place"] = places[place]
            if description := event_description(pl):
                event["description"] = description
            if pl.get("note"):
                event["note_list"] = [note(p.id, pl["note"])]
            event["citation_list"] = [citation(p, pl.get("note_links"))]
            handle = plan.add(p.id, "events", event)
            new = _add_event_ref(owner, handle, type_name, "Family" if kind == "families" else "Primary")
            owner.clear()
            owner.update(new)
        else:
            kind, owner = plan.owner(p.id, "person")
            owner["note_list"] = [*(owner.get("note_list") or []), note(p.id, pl["text"])]


def _describe(p: Proposal) -> str:
    pl = p.payload
    if p.operation == "cite_event":
        return f"Cite {pl['doc']} on {pl['event_key']}"
    if p.operation == "add_event":
        what = ", ".join(x for x in (pl["tag"], pl.get("date"), pl.get("place")) if x)
        return f"Add {what} to {pl['owner']} (from {pl['doc']})"
    return f"Add a note: {' '.join(pl['text'].split())[:80]}"


def _body(analysis: Analysis, written: list[Proposal], tid: int) -> str:
    out = [f"One Gramps Web transaction ({tid}) for {analysis.person}."]
    for p in written:
        out += [f"- {p.id}: {_describe(p)}", f"  Why: {p.rationale}"]
    return "\n".join(out)


def apply_collect(ctx, name: str, transport: httpx.BaseTransport | None = None, run: Runner = default_runner,
                  dry_run: bool = False, dump: Path | None = None) -> ApplyResult:
    """`dump` (dry runs too) writes the exact POST /api/transactions/ payload to that file."""
    analysis = store.load(ctx.kb, name)
    if analysis.kind != "collect":
        raise ToolError(f"{name} is not a collect run.")
    if analysis.transaction is not None:
        raise ToolError(f"{name} is already written (transaction {analysis.transaction}); undo it first.")
    proposals = [p for p in analysis.proposals if p.status == "active"]
    if not proposals:
        raise ToolError(f"{name} has no active proposals to apply.")
    scope = load_scope(ctx.kb, name)
    if not scope.changes:
        raise ToolError(f"scope.json is from an older run; run `genea analysis collect "
                        f"{analysis.person or scope.person.get('gramps_id', '')}` again.")
    repo, ged_rel = _repo(ctx, analysis.ged_file, run)
    with _client(ctx, analysis.ged_file, transport) as client:
        try:
            current = _exports(ctx, client)
        except GrampsError as exc:
            raise ToolError(f"{_NOTHING}: the export failed: {exc}") from exc
        if not matches_main(repo, ged_rel, current):
            raise ToolError(f"{_NOTHING}: Gramps Web has changes that are not in main. "
                            f"If a genea or snapshot PR for this tree is open, merge it and `git pull`; otherwise run "
                            f"`genea snapshot {analysis.ged_file}`, merge that PR, `git pull`; then try again.")
        resolver = Resolver(client, ctx.kb.settings.gramps_document_source)
        try:
            source = resolver.document_source_handle()
        except ValueError as exc:
            raise ToolError(f"{_NOTHING}: {exc}") from exc
        plan = _Plan(client, scope, analysis.person or scope.person.get("gramps_id", ""))
        _build(plan, proposals, source)
        changes = plan.changes()
        if not changes:
            raise ToolError(f"{_NOTHING}: the active proposals of {name} change nothing in the tree.")
        if dump is not None:
            dump.write_text(json.dumps(changes, ensure_ascii=False, indent=1), encoding="utf-8")
        if dry_run:
            return ApplyResult(written=[], stale={}, failed={}, pr=None,
                               message=f"Dry run: {len(changes)} changes in one transaction would be written "
                                       f"({len(plan.adds)} new, {len(changes) - len(plan.adds)} updated).")
        try:
            client.post_transaction(changes)
        except GrampsError as exc:
            raise ToolError(f"Gramps Web refused the transaction, so nothing was written: {exc}") from exc
        first = changes[0]
        try:
            tid = client.latest_transaction(first["_class"], first["handle"])
        except GrampsError as exc:
            raise ToolError(f"The run was written to Gramps Web, but its transaction id could not be read ({exc}); "
                            f"undo it in Gramps Web by hand if needed. Run `genea snapshot {analysis.ged_file}` "
                            "for the PR.") from exc
        at = store.now()
        gids = {obj["handle"]: obj["gramps_id"] for _, obj in plan.adds}
        olds = {h: old.get("gramps_id") for (_, h), (old, _) in plan.updates.items()}
        posted = {c["handle"] for c in changes}
        for p in proposals:
            objects = [WrittenObject(kind=k, handle=h, gramps_id=gids.get(h) or olds.get(h), created=c, transaction=tid)
                       for k, h, c in dict.fromkeys(plan.touched.get(p.id, [])) if h in posted]
            p.status, p.stale_reason, p.error = "written", None, None
            p.written = WriteRecord(at=at, objects=objects)
        analysis.transaction = tid
        analysis.updated = at
        store.save(ctx.kb, analysis)
        pr, note = None, ""
        try:
            after = _exports(ctx, client)
            ged_path = Path(repo) / ged_rel
            on_main = ged_path.read_bytes() if ged_path.exists() else b""
            pr = open_pr(repo, ged_rel, name, Exports(ged=keep_main_head(on_main, after.ged), xml=after.xml),
                         _body(analysis, proposals, tid),
                         _title(ged_rel, f"genea: {name} ({len(proposals)} changes)"), run)
        except (GrampsError, SnapshotError) as exc:
            note = (f" The changes are in Gramps Web, but the snapshot PR failed: {exc}. "
                    f"Run `genea snapshot {analysis.ged_file}` for the PR.")
        else:
            for p in proposals:
                p.written.pr = pr
            store.save(ctx.kb, analysis)
    message = f"Wrote {len(proposals)} proposal(s) to Gramps Web as transaction {tid}."
    if pr:
        message += f" Snapshot PR: {pr}. Merge it, `git pull`, then run `genea index`."
    return ApplyResult(written=[p.id for p in proposals], stale={}, failed={}, pr=pr, message=message + note)


def undo_collect(ctx, name: str, transport: httpx.BaseTransport | None = None,
                 run: Runner = default_runner) -> ApplyResult:
    analysis = store.load(ctx.kb, name)
    if analysis.kind != "collect":
        raise ToolError(f"{name} is not a collect run.")
    tid = analysis.transaction
    if tid is None:
        raise ToolError(f"{name} is not written to Gramps Web, so there is nothing to undo.")
    written = [p for p in analysis.proposals if p.status == "written" and p.written is not None]
    own = {(CLASSES[o.kind], o.handle) for p in written for o in p.written.objects}
    repo, ged_rel = _repo(ctx, analysis.ged_file, run)
    with _client(ctx, analysis.ged_file, transport) as client:
        try:
            current = _exports(ctx, client)
        except GrampsError as exc:
            raise ToolError(f"Nothing was undone: the export failed: {exc}") from exc
        if not matches_main(repo, ged_rel, current):
            prs = sorted({p.written.pr for p in written if p.written.pr})
            own_pr = f" This run's own snapshot PR ({', '.join(prs)}) is probably not merged yet." if prs else ""
            raise ToolError("Nothing was undone: Gramps Web has changes that are not in main." + own_pr + " "
                            f"If a genea or snapshot PR for this tree is open, merge it and `git pull`; otherwise run "
                            f"`genea snapshot {analysis.ged_file}`, merge that PR, `git pull`; then try again.")
        try:
            tx = client.transaction(tid)
        except GrampsError as exc:
            raise ToolError(f"Nothing was undone: transaction {tid} could not be read: {exc}") from exc
        if any((c["obj_class"], c["obj_handle"]) not in own for c in tx.get("changes", [])):
            raise ToolError(f"Transaction {tid} ({tx.get('description', '')}) is not genea's own: it changes "
                            f"records {name} did not write. Nothing was undone; fix it in Gramps by hand.")
        try:
            client.undo(tid)
        except GrampsError as exc:
            raise ToolError(f"Gramps refused to undo transaction {tid} ({exc}); nothing was undone. "
                            "Fix it in Gramps by hand.") from exc
        for p in written:
            p.status, p.written = "active", None
        analysis.transaction = None
        analysis.updated = store.now()
        store.save(ctx.kb, analysis)
        pr, note = None, ""
        try:
            after = _exports(ctx, client)
            ged_path = Path(repo) / ged_rel
            on_main = ged_path.read_bytes() if ged_path.exists() else b""
            pr = open_pr(repo, ged_rel, name, Exports(ged=keep_main_head(on_main, after.ged), xml=after.xml),
                         f"Undid the collect run {name} (transaction {tid}); {len(written)} proposal(s) are active again.",
                         _title(ged_rel, f"genea: undo {name}"), run)
        except (GrampsError, SnapshotError) as exc:
            note = (f" The snapshot PR failed: {exc}. Run `genea snapshot {analysis.ged_file}` for the PR.")
    message = f"Undid transaction {tid} of {name} in Gramps Web; {len(written)} proposal(s) are active again."
    if pr:
        message += f" Snapshot PR: {pr}."
    return ApplyResult(written=[], stale={}, failed={}, pr=pr, message=message + note)
