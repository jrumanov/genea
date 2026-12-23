"""The review file: one plain-text Markdown file per analysis showing exactly what apply would write.

It is the preview grouped by person or family (see genea.analysis.preview), read from Gramps Web; when Gramps Web
cannot be read it falls back to the list of proposals grouped by kind that render_review draws.

It is only read by the user (in Claude or an editor); nothing reads it back. Decisions and note kinds are set with
`genea analysis decide` and `genea analysis kind`.
"""

from __future__ import annotations

from pathlib import Path

import httpx

from genea.analysis import store
from genea.analysis.models import Analysis, Proposal
from genea.analysis.preview import PreviewUnavailable, build_preview
from genea.analysis.sourcenote import citation_page, event_description, note_text, superseded_text
from genea.changes.export import describe_operation
from genea.tools.base import ToolContext

OFFLINE_NOTICE = "Preview unavailable (Gramps Web not reachable): showing the proposals only."
SECTIONS = ("Events", "Residences", "Notes", "Conflicts", "Leads", "Other")
DECISIONS = ("keep", "replace", "both")


def _section(p: Proposal) -> str:
    if p.conflict is not None:
        return "Conflicts"
    if p.operation == "add_event":
        return "Residences" if p.payload["type"] == "RESI" else "Events"
    if p.operation == "add_note":
        return "Leads" if p.payload["text"].lstrip().startswith("Leads:") else "Notes"
    return "Other"


def _item(p: Proposal, document_source: str) -> list[str]:
    lines = [f"### {p.id}: " + " ".join(describe_operation(p.operation, p.payload).split()), ""]
    if p.operation == "add_note":
        lines += note_text(p.payload["text"], p.payload.get("kind")).splitlines() + [""]
    elif p.operation == "add_event":
        pl = p.payload
        lines.append(f"Type: {pl['type']}")
        for label, value in (("Date", pl.get("date")), ("Place", pl.get("place")),
                             ("Description", event_description(pl))):
            if value:
                lines.append(f"{label}: {value}")
        if pl.get("note"):
            lines += ["Note:", *note_text(pl["note"]).splitlines()]
        lines.append("")
    if p.operation == "add_source_citation":
        page = p.payload.get("page")
        lines.append(f"Citation: {p.payload['source']}" + (f", {page}" if page else ""))
    else:
        lines += [f"Citation: {document_source}, {citation_page(s)}" for s in p.sources]
    lines.append("Why: " + " ".join(p.rationale.split()))
    if p.conflict is not None:
        lines += [f"Existing: {p.conflict.existing}", f"Decision: {p.conflict.decision}"]
        if p.conflict.decision == "replace":
            old = note_text(superseded_text(p.operation, p.payload)).splitlines()
            lines += [f"Old event note: {old[0]}", *old[1:]]
    return lines + [""]


def render_review(analysis: Analysis, document_source: str = "Genea") -> str:
    active = [p for p in analysis.proposals if p.status == "active"]
    out = [f"# Genea review: {analysis.name}", ""]
    for section in SECTIONS:
        items = [p for p in active if _section(p) == section]
        if items:
            out += [f"## {section}", ""]
            for p in items:
                out += _item(p, document_source)
    return "\n".join(out)


def write_review(ctx: ToolContext, name: str, transport: httpx.BaseTransport | None = None) -> Path:
    """Write review.md in the analysis folder and return its path."""
    path = store.analysis_dir(ctx.kb, name) / "review.md"
    analysis = store.load(ctx.kb, name)
    active = [p for p in analysis.proposals if p.status == "active"]
    plain = render_review(analysis, ctx.kb.settings.gramps_document_source)
    try:
        text = build_preview(ctx, analysis, active, transport) if active else plain
    except PreviewUnavailable:
        text = OFFLINE_NOTICE + "\n\n" + plain
    store.write_atomic(path, text)
    return path
