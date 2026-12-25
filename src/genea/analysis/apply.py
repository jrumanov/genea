"""Helpers of the Gramps Web write path (`genea.collect.apply`), the snapshot PR, and the read-side check of
written proposals."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import httpx

from genea.analysis.models import Analysis, Proposal
from genea.gramps.client import GrampsClient, GrampsError, open_client, tree_for
from genea.gramps.credentials import CredentialsMissing
from genea.gramps.note_links import link_notes
from genea.gramps.snapshot import (Exports, Runner, SnapshotError, check_repo, default_runner, matches_main, open_pr,
                                   repo_of)
from genea.tools.base import ToolContext, ToolError

_GRAMPS_ID = re.compile(r"^[PS]\d+$")  # a place or source named by Gramps id, which the index does not hold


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


def _title(ged_rel: Path, text: str) -> str:
    """A PR title that names the tree, so a list of PRs shows which tree each one changed."""
    return f"[{ged_rel.stem}] {text}"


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
