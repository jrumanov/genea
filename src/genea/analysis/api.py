"""Analysis operations shared by the CLI and the MCP server. Each takes a ToolContext and returns a ToolResult."""

from __future__ import annotations

import hashlib
import math

from genea.analysis import store
from genea.analysis.detectors import detect
from genea.analysis.models import (PAGE_SIZE, SEVERITIES, Analysis, AnalysisList, AnalysisNote, AnalysisPage,
                                   AnalysisSummary, AnalysisUpdate, FindingView, Proposal)
from genea.analysis.report import STATE_WARNINGS, render_report
from genea.analysis.scope import resolve_scope
from genea.analysis.sourcenote import NOTE_KINDS
from genea.index.progress import index_state
from genea.tools.base import (
    ToolContext,
    ToolError,
    person_id,
)


def tree_hash(ctx: ToolContext, ged_file: str) -> str:
    return hashlib.sha256(ctx.kb.resolve_inside(ged_file).read_bytes()).hexdigest()


def tree_index_state(ctx: ToolContext, ged_file: str, digest: str) -> str:
    """'ready' only if indexing finished and the index was built from exactly this version of the tree."""
    state = index_state(ctx.kb)
    if state != "ready":
        return state
    row = ctx.conn.execute("SELECT sha256 FROM files WHERE path = ?", (ged_file,)).fetchone()
    return "ready" if row is not None and row["sha256"] == digest else "outdated"


def current_state(ctx: ToolContext, analysis: Analysis) -> str:
    """The analysis' index state now: 'outdated' once the tree changed after it, or it was made on an old index."""
    try:
        digest = tree_hash(ctx, analysis.ged_file)
    except (OSError, ValueError):
        return "outdated"
    if digest != analysis.base_hash:
        return "outdated"
    state = tree_index_state(ctx, analysis.ged_file, digest)
    if state != "ready":
        return state
    return "ready" if analysis.index_state == "ready" else "outdated"


def not_in_tree(ctx: ToolContext, analysis: Analysis) -> set[str]:
    """Ids of written proposals whose change the indexed tree does not show (where the index can show it)."""
    from genea.analysis.apply import written_but_missing  # apply.py imports this module

    return {p.id for p in analysis.proposals if written_but_missing(ctx, analysis, p)}


def write_report(ctx: ToolContext, analysis: Analysis) -> None:
    store.write_atomic(store.analysis_dir(ctx.kb, analysis.name) / "report.md",
                       render_report(analysis, missing=not_in_tree(ctx, analysis)))


def analyze(ctx: ToolContext, kind: str, target_id: str, direction: str = "both", depth: int = 4) -> AnalysisPage:
    spec, scope = resolve_scope(ctx, kind, target_id, direction, depth)
    name = store.scope_name(scope.ged_file, spec)
    old = store.load(ctx.kb, name) if store.exists(ctx.kb, name) else None
    if old is not None and old.ged_file != scope.ged_file:  # another tree with the same file name
        name = store.scope_name(scope.ged_file, spec, unique=True)
        old = store.load(ctx.kb, name) if store.exists(ctx.kb, name) else None
    if old is not None and old.ged_file != scope.ged_file:
        raise ToolError(f"The analysis {name!r} belongs to {old.ged_file}, not {scope.ged_file}; its proposals "
                        "cannot be moved to another tree. Rename or remove its folder under .genea/analyses.")
    digest = tree_hash(ctx, scope.ged_file)
    stamp = store.now()
    analysis = Analysis(
        name=name, scope=spec, ged_file=scope.ged_file, base_hash=digest,
        index_state=tree_index_state(ctx, scope.ged_file, digest),
        created=old.created if old else stamp, updated=stamp,
        people=[person_id(scope.ged_file, x) for x in scope.people],
        boundary=[person_id(scope.ged_file, x) for x in scope.boundary],
        findings=detect(ctx, scope),
        proposals=old.proposals if old else [], dismissed=old.dismissed if old else {},
        notes=old.notes if old else [], iterations=old.iterations if old else 0,
    )
    store.save(ctx.kb, analysis)
    write_report(ctx, analysis)
    return _page(ctx, analysis, 1, None)


def read_analysis(ctx: ToolContext, name: str, severity: str | None = None, page: int = 1) -> AnalysisPage:
    return _page(ctx, store.load(ctx.kb, name), page, severity)


def list_all(ctx: ToolContext) -> AnalysisList:
    return AnalysisList(analyses=[
        AnalysisSummary(name=a.name, scope=a.scope, counts=a.counts(), iterations=a.iterations, updated=a.updated)
        for a in store.list_analyses(ctx.kb)])


def _page(ctx: ToolContext, analysis: Analysis, page: int, severity: str | None) -> AnalysisPage:
    if severity is not None and severity not in SEVERITIES:
        raise ToolError(f"Unknown severity {severity!r}; use {', '.join(SEVERITIES)}.")
    findings = [f for f in analysis.findings if severity is None or f.severity == severity]
    pages = max(1, math.ceil(len(findings) / PAGE_SIZE))
    if not 1 <= page <= pages:
        raise ToolError(f"page must be between 1 and {pages}")
    chunk = findings[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]
    shown = {f.id for f in chunk}
    known = {f.id for f in analysis.findings}
    proposals = [p for p in analysis.proposals
                 if p.finding_id in shown or (page == 1 and p.finding_id not in known)]
    sources = list({s.cite(): s for f in chunk for s in f.sources}.values())
    folder = store.analysis_dir(ctx.kb, analysis.name)
    state = current_state(ctx, analysis)
    return AnalysisPage(
        name=analysis.name, scope=analysis.scope, ged_file=analysis.ged_file, index_state=state,
        counts=analysis.counts(), page=page, pages=pages,
        findings=[FindingView(**f.model_dump(), status=analysis.finding_status(f.id)) for f in chunk],
        proposals=proposals, report=ctx.kb.rel(folder / "report.md"),
        not_in_tree=sorted(not_in_tree(ctx, analysis)), message=STATE_WARNINGS.get(state), sources=sources,
    )


NOTE_LIMIT = 4000  # characters of one analysis note


def _save(ctx: ToolContext, analysis: Analysis) -> None:
    analysis.updated = store.now()
    store.save(ctx.kb, analysis)
    if analysis.kind != "collect":  # a collect run has no report; its preview is printed instead
        write_report(ctx, analysis)


def _proposal(analysis: Analysis, name: str, proposal_id: str) -> Proposal:
    proposal = next((p for p in analysis.proposals if p.id == proposal_id), None)
    if proposal is None:
        raise ToolError(f"No proposal {proposal_id} in {name}.")
    return proposal


def set_note_kind(ctx: ToolContext, name: str, proposal_id: str, kind: str) -> AnalysisUpdate:
    analysis = store.load(ctx.kb, name)
    proposal = _proposal(analysis, name, proposal_id)
    if proposal.operation != "add_note" or proposal.status != "active":
        raise ToolError(f"{proposal_id} is not an active add_note proposal; only those have a kind.")
    if kind not in NOTE_KINDS:
        raise ToolError(f"The kind must be {', '.join(NOTE_KINDS[:-1])} or {NOTE_KINDS[-1]}.")
    proposal.payload["kind"] = kind
    _save(ctx, analysis)
    return AnalysisUpdate(name=name, proposal_id=proposal_id, status=proposal.status,
                          message=f"{proposal_id}: kind {kind}.")


def withdraw(ctx: ToolContext, name: str, proposal_id: str) -> AnalysisUpdate:
    analysis = store.load(ctx.kb, name)
    proposal = next((p for p in analysis.proposals if p.id == proposal_id), None)
    if proposal is None:
        raise ToolError(f"No proposal {proposal_id} in {name}.")
    if proposal.status == "written":
        raise ToolError(f"{proposal_id} is written to Gramps Web; to undo the run, run `genea analysis undo {name}`.")
    users = [p.id for p in analysis.proposals
             if p.status != "withdrawn" and p.payload.get("child_id") == f"proposal:{proposal_id}"]
    if users:
        raise ToolError(f"{', '.join(users)} link(s) this new person; withdraw {users[0]} first.")
    proposal.status = "withdrawn"
    _save(ctx, analysis)
    return AnalysisUpdate(name=name, proposal_id=proposal_id, status="withdrawn",
                          message=f"Withdrew {proposal_id}.")


def dismiss(ctx: ToolContext, name: str, finding_id: str, reason: str = "") -> AnalysisUpdate:
    analysis = store.load(ctx.kb, name)
    if finding_id not in {f.id for f in analysis.findings}:
        raise ToolError(f"No finding {finding_id} in {name}.")
    analysis.dismissed[finding_id] = (reason or "").strip()
    _save(ctx, analysis)
    return AnalysisUpdate(name=name, status="dismissed", message=f"Dismissed {finding_id}.")


def add_note(ctx: ToolContext, name: str, text: str) -> AnalysisUpdate:
    text = (text or "").strip()
    if not text:
        raise ToolError("The note is empty.")
    if len(text) > NOTE_LIMIT:
        raise ToolError(f"Keep a note under {NOTE_LIMIT} characters.")
    analysis = store.load(ctx.kb, name)
    analysis.notes.append(AnalysisNote(created=store.now(), text=text))
    _save(ctx, analysis)
    return AnalysisUpdate(name=name, message="Note added to the report.")
