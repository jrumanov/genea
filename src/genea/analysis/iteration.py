"""Build an iteration: a copy of the real tree with every active proposal applied and marked by a GENEA note.

Always built from the real .ged, never from a previous iteration: proposals point at lines of the real tree.
"""

from __future__ import annotations

import difflib
import hashlib
from datetime import date

from genea.analysis import store
from genea.analysis.gedwrite import GedEditor, GedWriteError, text_lines
from genea.analysis.models import Analysis, BuildResult, Finding, LastBuild, Proposal
from genea.analysis.report import render_report
from genea.analysis.sourcenote import citation_page, event_description, superseded, with_source
from genea.changes.export import describe_operation
from genea.ingest.gedcom.parser import GedLine, parse_gedcom
from genea.kb import KnowledgeBase
from genea.tools.base import ToolError


def _date_of(line) -> str:
    child = next((c for c in line.children if c.tag == "DATE"), None)
    return " ".join((child.value or "").upper().split()) if child is not None else ""


class Stale(Exception):
    """The proposal no longer fits the tree."""


def _xref(ref: str) -> str:
    return ref.split("#", 1)[-1]


def _value(line: GedLine, tag: str) -> str | None:
    child = line.first(tag)
    return child.value if child is not None and child.value else None


def _description(line: GedLine) -> str | None:
    """The event's value as the index stores it (events.description, see the GEDCOM mapper)."""
    type_line = line.first("TYPE")
    return (line.text() if line.value else (type_line.value if type_line else None)) or None


def _plain(text: str) -> str:
    return text.replace("→", "->")  # describe_operation uses arrows; CP1250 has none


class _Builder:
    def __init__(self, editor: GedEditor, ged_file: str, version: int, day: str, tree_hash: str) -> None:
        self.editor, self.ged_file, self.version, self.day = editor, ged_file, version, day
        self.tree_hash = tree_hash  # sha256 of the real tree being built from
        self.lines = editor.doc.lines
        self.new_ids: dict[str, str] = {}  # add_person proposal id -> @GENEA<n>@
        self.updated: dict[tuple[int, str], str] = {}  # (event line index, DATE/PLAC) -> proposal that changed it

    def record(self, ref: str) -> int:
        try:
            return self.editor.record_index(_xref(ref))
        except KeyError:
            raise Stale(f"{ref} is no longer in the tree") from None

    def marker(self, p: Proposal, base: str | None = None) -> str:
        finding = f", finding {p.finding_id}" if p.finding_id else ""
        cites = ", ".join(s.cite() for s in p.sources)
        text = (f"GENEA v{self.version} {self.day} {p.id} ({p.author}{finding}): "
                f"{describe_operation(p.operation, p.payload)}. Why: {p.rationale} Evidence: {cites}.")
        if base:
            text += f" Base value: {base}."
        if base or any(s.line is not None for s in p.sources):
            text += " Line numbers refer to the base file."
        return _plain(text)

    def mark_replaced(self, rec: int, p: Proposal) -> None:
        """A replace decision: the old event gets a note naming the new value; it is otherwise untouched.
        Done before the new lines go in, so both land in the right place when they share an insertion point."""
        if p.conflict is None or p.conflict.decision != "replace":
            return
        event = self._find_event(rec, p, p.anchor or {}, p.conflict.line)
        self.editor.insert_after(self.editor.subtree_end(event), text_lines(
            self.lines[event].level + 1, "NOTE", superseded(p.operation, p.payload, p.id, p.sources)))

    def add_event(self, p: Proposal) -> None:
        pl = p.payload
        rec = self.record(pl.get("person_id") or pl["family_id"])
        self.mark_replaced(rec, p)
        description = event_description(pl)
        lines = [f"1 {pl['type']} {description}" if description else f"1 {pl['type']}"]
        if pl.get("date"):
            lines.append(f"2 DATE {pl['date']}")
        if pl.get("place"):
            lines.append(f"2 PLAC {pl['place']}")
        if pl.get("note"):
            lines += text_lines(2, "NOTE", with_source(pl["note"], p.sources))
        self.editor.insert_after(self.editor.subtree_end(rec), lines + text_lines(2, "NOTE", self.marker(p)))

    def _find_event(self, rec: int, p: Proposal, anchor: dict, line: int | None = None) -> int:
        """The event the proposal was made for. Its recorded line is trusted only if the event is unique in the
        record, or the tree is exactly the one the proposal was made against; otherwise the proposal is stale."""
        end, guess = self.editor.subtree_end(rec), int(line if line is not None else p.payload["line"]) - 1

        def fits(i: int) -> bool:
            line = self.lines[i]
            return (line.level == 1 and line.tag == anchor.get("type") and _value(line, "DATE") == anchor.get("date")
                    and _value(line, "PLAC") == anchor.get("place")
                    and ("description" not in anchor or _description(line) == anchor["description"]))

        matches = [i for i in range(rec + 1, end + 1) if fits(i)]
        if guess in matches and (len(matches) == 1 or p.base_hash == self.tree_hash):
            return guess
        if len(matches) == 1:
            return matches[0]
        what = f"the {anchor.get('type')} event ({anchor.get('date') or 'no date'})"
        raise Stale(f"{what} is no longer in the record" if not matches else f"{what} is in the record more than once")

    def update_event(self, p: Proposal) -> None:
        rec = self.record(p.payload["person_id"])
        anchor = p.anchor or {}
        event = self._find_event(rec, p, anchor)
        fields = [(field, tag) for field, tag in (("date", "DATE"), ("place", "PLAC")) if p.payload.get(field)]
        for field, tag in fields:  # two proposals for one value: the first one recorded wins
            if (event, tag) in self.updated:
                raise Stale(f"the {field} of the {anchor.get('type')} event is already changed by "
                            f"{self.updated[(event, tag)]} in this iteration; withdraw one of them")
        line = self.lines[event]
        for field, tag in fields:
            value = p.payload[field]
            child = line.first(tag)
            text = f"{line.level + 1} {tag} {value}"
            if child is None:
                self.editor.insert_after(event, [text])
            else:
                self.editor.replace(child.line_no - 1, text)
        base = (f"{anchor.get('date') or '-'}, {anchor.get('place') or '-'} "
                f"[{self.ged_file}:L{p.payload['line']}, base file]")
        self.editor.insert_after(self.editor.subtree_end(event), text_lines(line.level + 1, "NOTE", self.marker(p, base)))
        for _, tag in fields:
            self.updated[(event, tag)] = p.id

    def add_note(self, p: Proposal) -> None:
        rec = self.record(p.payload.get("person_id") or p.payload["family_id"])
        self.mark_replaced(rec, p)
        lines = text_lines(1, "NOTE", with_source(p.payload["text"], p.sources)) + text_lines(1, "NOTE", self.marker(p))
        self.editor.insert_after(self.editor.subtree_end(rec), lines)

    def add_source_citation(self, p: Proposal) -> None:
        rec = self.record(p.payload.get("person_id") or p.payload["family_id"])
        owner, level = rec, 1
        event_type = p.payload.get("event_type")
        if event_type:
            end = self.editor.subtree_end(rec)
            events = [i for i in range(rec + 1, end + 1) if self.lines[i].level == 1 and self.lines[i].tag == event_type]
            if p.payload.get("date"):  # picks one of several events of this type
                events = [i for i in events if _date_of(self.lines[i]) == " ".join(p.payload["date"].upper().split())]
            if len(events) != 1:
                raise Stale(f"the {'family' if p.payload.get('family_id') else 'person'} has {len(events)} {event_type} events"
                            f"{' on ' + p.payload['date'] if p.payload.get('date') else ''}, not exactly one")
            owner, level = events[0], 2
        lines = text_lines(level, "SOUR", p.payload["source"])
        page = p.payload.get("page") or (citation_page(p.sources[0]) if p.sources else None)
        if page:
            lines.append(f"{level + 1} PAGE {page}")
        self.editor.insert_after(self.editor.subtree_end(owner), lines + text_lines(level, "NOTE", self.marker(p)))

    def link_child(self, p: Proposal) -> None:
        fam = self.record(p.payload["family_id"])
        fam_xref = _xref(p.payload["family_id"])
        child = p.payload["child_id"]
        new = child.startswith("proposal:")
        if new:
            child_xref = self.new_ids.get(child.split(":", 1)[1])
            if child_xref is None:
                raise Stale(f"{child} was not added to this iteration")
        else:
            child_xref, child_rec = _xref(child), self.record(child)
        if any(c.tag == "CHIL" and c.value == child_xref for c in self.lines[fam].children):
            raise Stale(f"{child} is already a child of this family")
        self.editor.insert_after(self.editor.subtree_end(fam), [f"1 CHIL {child_xref}"] + text_lines(1, "NOTE", self.marker(p)))
        if new:  # both sides under this proposal's snapshot, so a failure leaves neither CHIL nor FAMC
            self.editor.append_to_new(child_xref, [f"1 FAMC {fam_xref}"])
        else:
            self.editor.insert_after(self.editor.subtree_end(child_rec), [f"1 FAMC {fam_xref}"])

    def add_person(self, p: Proposal) -> None:
        xref, pl = self.new_ids[p.id], p.payload
        lines = [f"0 {xref} INDI", f"1 NAME {pl['given']} /{pl['surname']}/"]
        if pl.get("sex"):
            lines.append(f"1 SEX {pl['sex']}")
        if pl.get("birth_date") or pl.get("birth_place"):
            lines.append("1 BIRT")
            if pl.get("birth_date"):
                lines.append(f"2 DATE {pl['birth_date']}")
            if pl.get("birth_place"):
                lines.append(f"2 PLAC {pl['birth_place']}")
        self.editor.add_record(lines + text_lines(1, "NOTE", self.marker(p)))

    def check(self, f: Finding) -> bool:
        target = f.person_ids[0] if f.person_ids else f.family_id
        if not target:
            return False
        try:
            rec = self.record(target)
        except Stale:
            return False
        cites = ", ".join(s.cite() for s in f.sources)
        text = (f"GENEA CHECK v{self.version} {self.day} {f.id} ({f.severity}): {f.message} Evidence: {cites}. "
                "Line numbers refer to the base file.")
        try:
            self.editor.insert_after(self.editor.subtree_end(rec), text_lines(1, "NOTE", _plain(text)))
        except GedWriteError:
            return False
        return True


def _diff(base: bytes, new: bytes, editor: GedEditor, ged_file: str) -> str:
    skip = len(editor.doc.bom)
    old_lines = base[skip:].decode(editor.codec, errors="replace").splitlines()
    new_lines = new[skip:].decode(editor.codec, errors="replace").splitlines()
    return "\n".join(difflib.unified_diff(old_lines, new_lines, f"a/{ged_file}", f"b/{ged_file}", lineterm="")) + "\n"


def build(kb: KnowledgeBase, analysis: Analysis) -> BuildResult:
    path = kb.resolve_inside(analysis.ged_file)
    base = path.read_bytes()
    try:
        editor = GedEditor(parse_gedcom(path))
    except GedWriteError as exc:
        raise ToolError(str(exc)) from exc
    version = analysis.iterations + 1
    digest = hashlib.sha256(base).hexdigest()
    b = _Builder(editor, analysis.ged_file, version, date.today().isoformat(), digest)
    for p in analysis.proposals:
        if p.conflict is not None and p.conflict.decision == "keep" and p.status in ("active", "stale", "failed"):
            p.status, p.stale_reason, p.error = "withdrawn", None, None  # the tree's value stays
    candidates = [p for p in analysis.proposals if p.status in ("active", "stale", "failed")]  # failed: retried

    taken, n = editor.xrefs(), 0
    for p in candidates:
        if p.operation == "add_person":
            n += 1
            while f"@GENEA{n}@" in taken:
                n += 1
            b.new_ids[p.id] = f"@GENEA{n}@"

    applied, stale = [], []
    for p in sorted(candidates, key=lambda p: p.operation != "add_person"):  # new people first
        snap = editor.snapshot()
        editor.owner = p.id
        try:
            getattr(b, p.operation)(p)
        except (Stale, GedWriteError) as exc:
            editor.restore(snap)
            p.status, p.stale_reason, p.error = "stale", str(exc), None
            stale.append(p.id)
            b.new_ids.pop(p.id, None)
        else:
            p.status, p.stale_reason, p.error = "active", None, None
            applied.append(p.id)
    editor.owner = None
    answered = {p.finding_id for p in analysis.proposals if p.status == "active"}
    checks = sum(b.check(f) for f in analysis.findings
                 if f.severity != "info" and f.id not in analysis.dismissed and f.id not in answered)

    data = editor.serialize()
    folder = store.analysis_dir(kb, analysis.name)
    ged_out, diff_out, md_out = (folder / f"v{version}.{ext}" for ext in ("ged", "diff", "md"))
    store.write_atomic(ged_out, data)
    store.write_atomic(diff_out, _diff(base, data, editor, analysis.ged_file))
    analysis.iterations = version
    analysis.last_build = LastBuild(version=version, base_hash=digest, proposals=applied)
    store.write_atomic(md_out, render_report(analysis, version, editor.log))
    message = (f"Wrote v{version}: {len(applied)} proposal(s) applied, {len(stale)} stale, {checks} CHECK note(s). "
               "The real tree is unchanged.")
    if digest != analysis.base_hash:
        message += " The tree changed since the analysis; run analyze again to refresh the findings."
    return BuildResult(name=analysis.name, version=version, iteration=kb.rel(ged_out), diff=kb.rel(diff_out),
                       report=kb.rel(md_out), applied=applied, stale=stale, checks=checks, message=message)
