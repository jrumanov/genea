"""Apply an analysis' proposals to Gramps Web, undo one, or only snapshot the tree (spec §3, §5, §8, §9).

Every precondition is checked before the first Gramps request, and the analysis is saved after each proposal,
so a crash keeps the record of what was written.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import httpx

from genea.analysis import store
from genea.analysis.api import tree_hash, write_report
from genea.analysis.models import Analysis, Proposal, WriteRecord
from genea.changes.export import describe_operation
from genea.gramps.check import check_text
from genea.gramps.client import Conflict, GrampsClient, GrampsError, open_client, tree_for
from genea.gramps.credentials import CredentialsMissing
from genea.gramps.note_links import link_notes
from genea.gramps.resolve import Resolver, Stale
from genea.gramps.snapshot import (Exports, Runner, SnapshotError, check_repo, default_runner, open_pr, keep_main_head,
                                   matches_main, repo_of)
from genea.gramps.write import CLASSES, SINGULAR, WriteLog, write_proposal
from genea.links import CitationLinks
from genea.tools.base import ToolContext, ToolError

_GRAMPS_ID = re.compile(r"^[PS]\d+$")  # a place or source named by Gramps id, which the index does not hold


@dataclass
class Plan:
    analysis: Analysis
    proposals: list[Proposal]
    repo: Path
    ged_rel: Path  # the .ged relative to repo


@dataclass
class ApplyResult:
    written: list[str]
    stale: dict[str, str]
    failed: dict[str, str]
    pr: str | None
    message: str


def _xref(ref: str) -> str:
    return ref.split("#", 1)[-1]


def _repo(ctx: ToolContext, ged_file: str, run: Runner) -> tuple[Path, Path]:
    """The tree's git repo and the .ged inside it, after check_repo passed."""
    try:
        tree_for(ctx.kb.settings, ged_file)
    except GrampsError as exc:
        raise ToolError(str(exc)) from exc
    path = ctx.kb.resolve_inside(ged_file).resolve()
    try:
        repo = repo_of(path, run)
        check_repo(repo, run)
    except SnapshotError as exc:
        raise ToolError(f"Nothing was written to Gramps Web: {exc}") from exc
    return repo, path.relative_to(repo.resolve())


def _client(ctx: ToolContext, ged_file: str, transport: httpx.BaseTransport | None) -> GrampsClient:
    try:
        return open_client(ctx.kb, ged_file, transport)
    except (GrampsError, CredentialsMissing) as exc:
        raise ToolError(f"Nothing was written to Gramps Web: {exc}") from exc


def _exports(ctx: ToolContext, client: GrampsClient) -> Exports:
    # the GED export drops note links, so the XML is always fetched to write their URLs into the GED
    xml = client.export("gramps")
    ged = link_notes(client.export("ged"), xml)
    return Exports(ged=ged, xml=xml if ctx.kb.settings.gramps_web_xml_snapshot else None)


def _save(ctx: ToolContext, analysis: Analysis) -> None:
    analysis.updated = store.now()
    store.save(ctx.kb, analysis)


def prepare(ctx: ToolContext, name: str, only: list[str] | None = None, run: Runner = default_runner) -> Plan:
    """Check every precondition of apply (spec §3.1); no Gramps request is made."""
    analysis = store.load(ctx.kb, name)
    base = analysis.last_build.base_hash if analysis.last_build else analysis.base_hash
    if base != tree_hash(ctx, analysis.ged_file):
        raise ToolError(f"The tree changed after this analysis was made. Run `genea analysis build {name}` again "
                        f"(or analyze again for {analysis.scope.kind} {analysis.scope.id}) first.")
    active = {p.id for p in analysis.proposals if p.status == "active"}
    chosen = set(only) if only is not None else active
    unknown = [pid for pid in (only or []) if pid not in active]
    if unknown:
        raise ToolError(f"{', '.join(unknown)} is not an active proposal of {name}.")
    undecided = [p.id for p in analysis.proposals
                 if p.id in chosen and p.conflict is not None and p.conflict.decision == "undecided"]
    if undecided:
        raise ToolError(f"{', '.join(undecided)} have an undecided conflict; decide keep, replace or both with "
                        "`genea analysis decide`.")
    if not chosen:
        raise ToolError(f"{name} has no active proposals to apply.")
    repo, ged_rel = _repo(ctx, analysis.ged_file, run)
    proposals = [p for p in analysis.proposals if p.id in chosen]
    return Plan(analysis=analysis, proposals=proposals, repo=repo, ged_rel=ged_rel)


def _created_person(p: Proposal) -> str | None:
    if p.operation != "add_person" or p.written is None:
        return None
    return next((o.handle for o in p.written.objects if o.kind == "people" and o.created), None)


def _title(ged_rel: Path, text: str) -> str:
    """A PR title that names the tree, so a list of PRs shows which tree each one changed."""
    return f"[{ged_rel.stem}] {text}"


def _body(analysis: Analysis, written: list[Proposal], stale: dict[str, str], failed: dict[str, str]) -> str:
    out = []
    for p in written:
        out += [f"- {p.id}: {describe_operation(p.operation, p.payload)}", f"  Why: {p.rationale}",
                f"  Evidence: {', '.join(s.cite() for s in p.sources) or 'no sources'}"]
        if p.written and p.written.objects:
            out.append("  Records: " + ", ".join(_name(o.kind, o.gramps_id, o.handle) for o in p.written.objects))
    if stale or failed:
        out += ["", "Not written:"]
        out += [f"- {pid} (stale): {why}" for pid, why in stale.items()]
        out += [f"- {pid} (failed): {why}" for pid, why in failed.items()]
    return "\n".join(out)


def _write_all(ctx: ToolContext, analysis: Analysis, plan: Plan, client: GrampsClient, resolver: Resolver,
               log: WriteLog, new_people: dict[str, str], written: list[Proposal], stale: dict[str, str],
               failed: dict[str, str]) -> list[str]:
    """Write the proposals; returns what was left out of their citations (see CitationLinks.warnings)."""
    links = CitationLinks(ctx.kb.settings, ctx.kb.root)
    for p in sorted(plan.proposals, key=lambda p: p.operation != "add_person"):  # new people first
        try:
            record = write_proposal(client, resolver.resolve(p, new_people), log, links)
        except Stale as exc:
            p.status, p.stale_reason, p.error = "stale", str(exc), None
            stale[p.id] = p.stale_reason
        except Conflict as exc:
            if "could not be restored" in str(exc):  # partly applied: not stale, the user must check it
                p.status, p.stale_reason, p.error = "failed", None, f"changed in Gramps while writing: {exc}"
                failed[p.id] = p.error
            else:
                p.status, p.stale_reason, p.error = "stale", f"changed in Gramps while writing: {exc}", None
                stale[p.id] = p.stale_reason
        except (ValueError, GrampsError) as exc:
            p.status, p.stale_reason, p.error = "failed", None, str(exc)
            failed[p.id] = p.error
        else:
            p.status, p.stale_reason, p.error, p.written = "written", None, None, record
            written.append(p)
            if any(o.kind == "places" for o in record.objects):
                resolver.forget_places()  # the next proposal of this run may use the new place
            if handle := _created_person(p):
                new_people[p.id] = handle
        _save(ctx, analysis)  # after each proposal, so a crash keeps what was written
    return links.warnings()


def apply_analysis(ctx: ToolContext, plan: Plan, transport: httpx.BaseTransport | None = None,
                   run: Runner = default_runner) -> ApplyResult:
    analysis = plan.analysis
    try:
        check_repo(plan.repo, run)  # again: the user may have taken a while to confirm the preview
    except SnapshotError as exc:
        raise ToolError(f"Nothing was written to Gramps Web: {exc}") from exc
    written: list[Proposal] = []
    stale: dict[str, str] = {}
    failed: dict[str, str] = {}
    pr, note, check = None, "", ""
    link_warnings: list[str] = []
    with _client(ctx, analysis.ged_file, transport) as client:
        try:
            current = _exports(ctx, client)
        except GrampsError as exc:
            raise ToolError(f"Nothing was written to Gramps Web: the export failed: {exc}") from exc
        if not matches_main(plan.repo, plan.ged_rel, current):
            raise ToolError(f"Nothing was written to Gramps Web: Gramps Web has changes that are not in main. "
                            f"If a genea or snapshot PR for this tree is open, merge it and `git pull`; otherwise run "
                            f"`genea snapshot {analysis.ged_file}`, merge that PR, `git pull`; then try again.")
        resolver = Resolver(client, ctx.kb.settings.gramps_document_source)
        log = WriteLog(store.analysis_dir(ctx.kb, analysis.name) / "writes.jsonl")
        try:
            resolver.document_source_handle()
        except ValueError as exc:
            raise ToolError(f"Nothing was written to Gramps Web: {exc}") from exc
        new_people = {p.id: h for p in analysis.proposals if (h := _created_person(p))}
        try:
            link_warnings = _write_all(ctx, analysis, plan, client, resolver, log, new_people, written, stale, failed)
        except Exception as exc:
            if not written:
                raise
            ids = ", ".join(p.id for p in written)
            raise ToolError(f"The write stopped ({type(exc).__name__}: {exc}) after {ids} were written to Gramps "
                            f"Web; they are recorded. Run `genea snapshot {analysis.ged_file}` for the PR.") from exc
        if written:
            title = _title(plan.ged_rel, f"genea: {analysis.name} ({len(written)} changes)")
            try:
                after = _exports(ctx, client)
                ged_path = plan.repo / plan.ged_rel
                on_main = ged_path.read_bytes() if ged_path.exists() else None
                check = check_text(on_main or b"", after.ged, [*written, *(x for x in plan.proposals if x.id in failed)],
                                  analysis.proposals)
                pr = open_pr(plan.repo, plan.ged_rel, analysis.name,
                             Exports(ged=keep_main_head(on_main or b"", after.ged), xml=after.xml),
                             _body(analysis, written, stale, failed) + "\n\n" + check, title, run)
            except (GrampsError, SnapshotError) as exc:
                note = (f" The changes are in Gramps Web, but the snapshot PR failed: {exc}. "
                        f"Run `genea snapshot {analysis.ged_file}` for the PR.")
            else:
                for p in written:
                    p.written.pr = pr
    _save(ctx, analysis)
    write_report(ctx, analysis)
    message = f"Wrote {len(written)} proposal(s) to Gramps Web, {len(stale)} stale, {len(failed)} failed."
    if pr:
        message += f" Snapshot PR: {pr}. Merge it, `git pull`, then run `genea index`."
    elif not written:
        message += " Nothing was written, so no snapshot PR was opened."
    return ApplyResult(written=[p.id for p in written], stale=stale, failed=failed, pr=pr,
                       message=message + note + _unclean(check) + "".join(f"\n{w}" for w in link_warnings))


def _unclean(check: str) -> str:
    """The Check block for the terminal, only when it found something."""
    return "" if not check or check.startswith("Check: every") else "\n\n" + check


def _name(kind: str, gramps_id: str | None, handle: str) -> str:
    return f"{SINGULAR.get(kind, kind)} {gramps_id or handle}"


def undo_proposal(ctx: ToolContext, name: str, proposal_id: str, transport: httpx.BaseTransport | None = None,
                  run: Runner = default_runner) -> ApplyResult:
    analysis = store.load(ctx.kb, name)
    p = next((x for x in analysis.proposals if x.id == proposal_id), None)
    if p is None:
        raise ToolError(f"No proposal {proposal_id} in {name}.")
    if p.status != "written" or p.written is None:
        raise ToolError(f"{proposal_id} is {p.status}; only a written proposal can be undone.")
    users = [x.id for x in analysis.proposals
             if x.status == "written" and x.payload.get("child_id") == f"proposal:{proposal_id}"]
    if users:
        raise ToolError(f"{', '.join(users)} link(s) the person {proposal_id} added; undo {users[0]} first.")
    unknown = [o for o in p.written.objects if o.transaction == 0]
    if unknown:
        raise ToolError(f"The Gramps transaction of {_name(unknown[0].kind, unknown[0].gramps_id, unknown[0].handle)} "
                        f"is unknown, so {proposal_id} cannot be undone through Gramps Web; fix it in Gramps by hand.")
    repo, ged_rel = _repo(ctx, analysis.ged_file, run)
    failed: dict[str, str] = {}
    undone = 0
    pr, note, check = None, "", ""
    with _client(ctx, analysis.ged_file, transport) as client:
        try:
            current = _exports(ctx, client)
        except GrampsError as exc:
            raise ToolError(f"Nothing was undone: the export failed: {exc}") from exc
        if not matches_main(repo, ged_rel, current):
            raise ToolError(f"Nothing was undone: Gramps Web has changes that are not in main. "
                            f"If a genea or snapshot PR for this tree is open, merge it and `git pull`; otherwise run "
                            f"`genea snapshot {analysis.ged_file}`, merge that PR, `git pull`; then try again.")
        # the records the proposal wrote; none is "created" here, since a vanished record is expected after an undo
        explained = p.model_copy(update={"written": WriteRecord(
            at=p.written.at, objects=[o.model_copy(update={"created": False}) for o in p.written.objects])})
        own = {(CLASSES[o.kind], o.handle) for o in p.written.objects}
        for tid in sorted({o.transaction for o in p.written.objects}, reverse=True):
            try:
                tx = client.transaction(tid)
            except GrampsError as exc:
                raise ToolError(f"Nothing was undone: transaction {tid} could not be read: {exc}") from exc
            if any((c["obj_class"], c["obj_handle"]) not in own for c in tx.get("changes", [])):
                raise ToolError(f"Transaction {tid} ({tx.get('description', '')}) is not genea's own: it changes "
                                f"records {proposal_id} did not write. Nothing was undone; fix it in Gramps by hand.")
        done: set[int] = set()
        total = len({o.transaction for o in p.written.objects})
        for obj in sorted(p.written.objects, key=lambda o: -o.transaction):  # newest first
            if obj.transaction not in done:
                try:
                    client.undo(obj.transaction)
                except GrampsError as exc:
                    what = _name(obj.kind, obj.gramps_id, obj.handle)
                    failed[p.id] = f"Gramps refused to undo {what} ({exc}); fix it in Gramps by hand"
                    if undone:
                        failed[p.id] += (f". {undone} of {total} transaction(s) were undone in Gramps, the rest "
                                         f"stay; fix {what} in Gramps")
                    break
                done.add(obj.transaction)
                undone += 1
            p.written.objects.remove(obj)  # a retry does not undo it twice
            _save(ctx, analysis)
        if not failed:
            p.status, p.written = "active", None
            _save(ctx, analysis)
        if undone:
            body = f"Undid {proposal_id} of {name}: {describe_operation(p.operation, p.payload)}."
            if failed:
                body += f"\n\nNot undone: {failed[p.id]}."
            try:
                after = _exports(ctx, client)
                ged_path = repo / ged_rel
                on_main = ged_path.read_bytes() if ged_path.exists() else None
                check = check_text(on_main or b"", after.ged, [explained], analysis.proposals)
                pr = open_pr(repo, ged_rel, name, Exports(ged=keep_main_head(on_main or b"", after.ged), xml=after.xml),
                             body + "\n\n" + check,
                             _title(ged_rel, f"genea: undo {name} {proposal_id}"), run)
            except (GrampsError, SnapshotError) as exc:
                note = f" The snapshot PR failed: {exc}. Run `genea snapshot {analysis.ged_file}` for the PR."
    write_report(ctx, analysis)
    if failed:
        message = f"{proposal_id} stays written: {failed[p.id]}."
    else:
        message = f"Undid {proposal_id} in Gramps Web; it is active again."
    if pr:
        message += f" Snapshot PR: {pr}."
    return ApplyResult(written=[], stale={}, failed=failed, pr=pr, message=message + note + _unclean(check))


def snapshot_only(ctx: ToolContext, ged_file: str, transport: httpx.BaseTransport | None = None,
                  run: Runner = default_runner) -> str:
    """Open a snapshot PR of the Gramps Web tree as it is: the changes in it that are not yet in main."""
    repo, ged_rel = _repo(ctx, ged_file, run)
    with _client(ctx, ged_file, transport) as client:
        try:
            now = _exports(ctx, client)
        except GrampsError as exc:
            raise ToolError(f"The export failed: {exc}") from exc
    if matches_main(repo, ged_rel, now):
        return "Gramps Web matches main; no snapshot PR was opened."
    today = date.today().isoformat()
    body = "The tree as it is in Gramps Web, changes not yet in main."
    try:
        url = open_pr(repo, ged_rel, "snapshot", now, body,
                      _title(ged_rel, f"Snapshot {today} from Gramps Web"), run)
    except SnapshotError as exc:
        raise ToolError(str(exc)) from exc
    return f"Snapshot PR: {url}"


def written_but_missing(ctx: ToolContext, analysis: Analysis, p: Proposal) -> bool:
    """Whether a written proposal's change is not visible in the indexed tree (where the index can show it).
    False when it cannot be checked."""
    if p.status != "written":
        return False
    ged, pl, q = analysis.ged_file, p.payload, ctx.conn.execute
    if p.operation in ("add_event", "add_note") and not pl.get("person_id"):
        return False  # a family's events and notes are not in the index
    if p.operation in ("update_event", "add_event"):
        tag = (p.anchor or {}).get("type") if p.operation == "update_event" else pl.get("type")
        rows = q("SELECT date_raw, place FROM events WHERE ged_file = ? AND owner_xref = ? AND type = ?",
                 (ged, _xref(pl["person_id"]), tag)).fetchall()
        place = pl.get("place")
        if place and _GRAMPS_ID.match(place):
            place = None
        return not any((not pl.get("date") or r["date_raw"] == pl["date"]) and (not place or r["place"] == place)
                       for r in rows)
    if p.operation == "add_note":
        row = q("SELECT notes FROM persons WHERE ged_file = ? AND xref = ?",
                (ged, _xref(pl["person_id"]))).fetchone()
        return row is None or pl["text"].strip() not in (row["notes"] or "")
    if p.operation == "add_source_citation":
        if not pl.get("event_type") or _GRAMPS_ID.match(pl["source"]):
            return False  # person-level citations and Gramps ids are not in the index
        rows = q("SELECT source_citations, date_raw FROM events WHERE ged_file = ? AND owner_xref = ? AND type = ?",
                 (ged, _xref(pl.get("person_id") or pl["family_id"]), pl["event_type"])).fetchall()
        if pl.get("date"):
            rows = [r for r in rows if " ".join((r["date_raw"] or "").upper().split()) == " ".join(pl["date"].upper().split())]
        return not any(c.get("source") == pl["source"] for r in rows for c in json.loads(r["source_citations"]))
    if p.operation == "link_child":
        child = pl["child_id"]
        if child.startswith("proposal:"):
            ref = next((x for x in analysis.proposals if x.id == child.split(":", 1)[1]), None)
            gid = next((o.gramps_id for o in (ref.written.objects if ref and ref.written else [])
                        if o.kind == "people" and o.created), None)
            if not gid:
                return False
            child = f"@{gid}@"
        row = q("SELECT 1 FROM family_children WHERE ged_file = ? AND family_xref = ? AND child_xref = ?",
                (ged, _xref(pl["family_id"]), _xref(child))).fetchone()
        return row is None
    if p.operation == "add_person":
        gid = next((o.gramps_id for o in (p.written.objects if p.written else [])
                    if o.kind == "people" and o.created), None)
        if gid:
            row = q("SELECT 1 FROM persons WHERE ged_file = ? AND xref = ?", (ged, f"@{gid}@")).fetchone()
        else:
            row = q("SELECT 1 FROM persons WHERE ged_file = ? AND given = ? AND surname = ?",
                    (ged, pl["given"], pl["surname"])).fetchone()
        return row is None
    return False
