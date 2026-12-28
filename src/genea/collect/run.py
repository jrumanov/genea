"""`genea analysis collect`: one resumable step over the analysis folder.

Layout of .genea/analyses/<name>/: documents.json (step 1-2), scope.json (the tree as read), jobs/NNN.json (one
per document, for a Claude reader), readings/NNN.json (the validated answers), analysis.json (the proposals).
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

import httpx

from genea.analysis import store
from genea.analysis.models import Analysis, Proposal, ScopeSpec
from genea.analysis.preview import render_preview
from genea.collect.build import ExistingCitations, build_proposals, immich_links, resolve_places
from genea.collect.online import Probe, check_online, default_probe
from genea.collect.preview import collect_preview, doubts_section
from genea.collect.reading import Job, Reading, validate_reading
from genea.collect.scope import TreeScope, read_scope
from genea.collect.select import SelectedDoc, select_documents
from genea.collect.stale import stale_readings
from genea.gramps.client import GrampsError
from genea.gramps.local import LocalTree, TreeReader
from genea.gramps.resolve import Resolver
from genea.gramps.snapshot import Runner, default_runner, pull_main
from genea.kb import KnowledgeBase
from genea.links import CitationLinks
from genea.tools.base import ToolError

_GID = re.compile(r"^[A-Za-z]+\d+$")


@dataclass
class StepResult:
    name: str
    state: str  # "jobs" (steps 1-2 done), "waiting" (readings missing), "preview" (proposals built)
    lines: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)  # job files without a valid reading
    preview: str | None = None


def parse_person(kb: KnowledgeBase, person: str, ged_file: str | None) -> tuple[str, str]:
    """(ged file, Gramps id) from 'I0386' or 'tree.ged#@I0386@' and --tree."""
    if "#" in person:
        ged, xref = person.rsplit("#", 1)
        if ged_file and ged_file != ged:
            raise ToolError(f"{person} is in {ged}, not in --tree {ged_file}.")
        ged_file, person = ged, xref.strip("@")
    if not _GID.match(person):
        raise ToolError(f"Not a person id: {person!r}; give a Gramps id like I0386 or tree.ged#@I0386@.")
    if ged_file is None:
        trees = sorted(kb.settings.gramps_web_trees)
        if len(trees) != 1:
            raise ToolError("Give the tree with --tree; the KB config maps "
                            f"{len(trees)} trees ({', '.join(trees) or 'none'}).")
        ged_file = trees[0]
    return _tree(kb, ged_file), person


def _tree(kb: KnowledgeBase, ged_file: str) -> str:
    """The configured tree: its KB-relative path, or a file name that only one configured tree has."""
    trees = sorted(kb.settings.gramps_web_trees)
    if ged_file in trees:
        return ged_file
    name = ged_file.replace("\\", "/").rsplit("/", 1)[-1]
    hits = [t for t in trees if t.replace("\\", "/").rsplit("/", 1)[-1] == name]
    if len(hits) == 1:
        return hits[0]
    if hits:
        raise ToolError(f"--tree {ged_file} fits several configured trees ({', '.join(hits)}); give the KB-relative path.")
    return ged_file


def run_name(kb: KnowledgeBase, ged_file: str, gid: str) -> str:
    """The open (not yet applied) collect run of this person, else a new name."""
    stem = re.sub(r"[^\w.-]", "_", Path(ged_file).stem)
    base = f"{stem}-collect-{gid}"
    n, name = 1, base
    while store.exists(kb, name) or (store.analysis_dir(kb, name) / "documents.json").is_file():
        if store.exists(kb, name):
            a = store.load(kb, name)
            if a.ged_file == ged_file and a.transaction is None:
                return name
        elif _documents_ged(kb, name) == ged_file:
            return name
        n += 1
        name = f"{base}-{n}"
    return name


def _documents_ged(kb: KnowledgeBase, name: str) -> str | None:
    try:
        return json.loads((store.analysis_dir(kb, name) / "documents.json").read_text(encoding="utf-8"))["ged_file"]
    except (OSError, ValueError, KeyError):
        return None


def _read_scope(tree: LocalTree, gid: str) -> TreeScope:
    try:
        return read_scope(tree, gid)
    except GrampsError as exc:
        raise ToolError(f"{tree.file_name} cannot be read: {exc}") from exc


def _docs(folder: Path) -> list[SelectedDoc]:
    data = json.loads((folder / "documents.json").read_text(encoding="utf-8"))
    return [SelectedDoc(d["path"], d["roles"], d["families"], d["title"], [tuple(i) for i in d["images"]],
                        d["perlite"]) for d in data["documents"]]


def _job_name(i: int) -> str:
    return f"{i:03d}.json"


def _write_job(kb: KnowledgeBase, folder: Path, i: int, doc: SelectedDoc, scope: TreeScope) -> None:
    text = (kb.root / doc.path).read_text(encoding="utf-8", errors="replace")
    job = Job(doc=asdict(doc), text=text, scope=scope)
    store.write_atomic(folder / "jobs" / _job_name(i), job.model_dump_json(indent=2))


def load_job(folder: Path, file_name: str) -> Job:
    return Job.model_validate_json((folder / "jobs" / file_name).read_text(encoding="utf-8"))


def _first_run(kb: KnowledgeBase, folder: Path, name: str, ged_file: str, scope: TreeScope) -> StepResult:
    sel = select_documents(kb, ged_file, scope.person["gramps_id"], scope.families)
    store.write_atomic(folder / "scope.json", scope.model_dump_json(indent=2))
    for i, doc in enumerate(sel.docs, 1):
        _write_job(kb, folder, i, doc, scope)
    store.write_atomic(folder / "documents.json", json.dumps(
        {"ged_file": ged_file, "person": scope.person["gramps_id"], "documents": [asdict(d) for d in sel.docs],
         "other_tree": sel.other_tree, "no_block": sel.no_block, "excluded": sel.excluded, "errors": sel.errors},
        ensure_ascii=False, indent=2))
    lines = [(f"{name}: {len(sel.docs)} selected, {sel.other_tree} other tree, {sel.no_block} no block, "
              f"{sel.excluded} excluded, {len(sel.errors)} errors")]
    lines += [f"  {e}" for e in sel.errors]
    lines.append(f"Jobs: {kb.rel(folder / 'jobs')}")
    lines.append("Read the jobs, then run collect again.")
    return StepResult(name=name, state="jobs", lines=lines)


def _readings(folder: Path, count: int) -> tuple[dict[int, Reading], list[str]]:
    """Valid readings by job number, and the job files without one (an invalid reading file stays on disk and counts as missing)."""
    found, missing = {}, []
    for i in range(1, count + 1):
        path = folder / "readings" / _job_name(i)
        reading = None
        if path.is_file():
            reading, _ = validate_reading(path.read_text(encoding="utf-8"), load_job(folder, _job_name(i)))
        if reading is None:
            missing.append(_job_name(i))
        else:
            found[i] = reading
    return found, missing


def _waiting(name: str, missing: list[str], head: list[str] | None = None) -> StepResult:
    lines = [*(head or []), f"{len(missing)} job(s) without a reading: {', '.join(missing)}",
             "Read them, store each with `genea analysis reading`, then run collect again."]
    return StepResult(name=name, state="waiting", lines=lines, missing=missing)


def _carry_edits(old: list[Proposal], new: list[Proposal]) -> None:
    """Withdrawals and note kinds the user set survive a rebuild of the same proposal."""
    def key(p: Proposal) -> str:
        return json.dumps([p.operation, {k: v for k, v in p.payload.items() if k != "kind"}], sort_keys=True)

    by_key = {key(p): p for p in old}
    for p in new:
        if (prev := by_key.get(key(p))) is not None:
            if prev.status == "withdrawn":
                p.status = "withdrawn"
            if p.operation == "add_note" and "kind" in prev.payload:
                p.payload["kind"] = prev.payload["kind"]


def _person_notes(client: TreeReader, scope: TreeScope) -> list[str]:
    person, _ = client.get("people", scope.person["handle"])
    out = []
    for handle in person.get("note_list") or []:
        note, _ = client.get("notes", handle)
        out.append((note.get("text") or {}).get("string", ""))
    return out


def collect_step(kb: KnowledgeBase, person: str, ged_file: str | None,
                 transport: httpx.BaseTransport | None = None, run: Runner = default_runner,
                 probe: Probe = default_probe) -> StepResult:
    """One step. The tree always comes from the tree repo's .gramps file (pulled first when possible); only the
    build step needs the Pi: Gramps Web in step with the repo, Immich and Perlite answering."""
    ged_file, gid = parse_person(kb, person, ged_file)
    if not kb.settings.gramps_web_xml_snapshot:
        raise ToolError("collect reads the tree repo's .gramps copy, which is only kept up to date with "
                        "gramps_web_xml_snapshot = true; set it in the KB config, run `genea snapshot "
                        f"{ged_file}`, merge that PR, `git pull`, then run collect again.")
    name = run_name(kb, ged_file, gid)
    folder = store.analysis_dir(kb, name)
    warning = pull_main(kb.resolve_inside(ged_file), run)
    tree = LocalTree.open(kb, ged_file)
    head = [*([warning] if warning else []), f"Tree read from {tree.file_name} (local copy)"]
    result = _step(kb, folder, name, ged_file, gid, tree, transport, run, probe)
    result.lines = [*head, *result.lines]
    return result


def _step(kb: KnowledgeBase, folder: Path, name: str, ged_file: str, gid: str, tree: LocalTree,
          transport: httpx.BaseTransport | None, run: Runner, probe: Probe) -> StepResult:
    now = _read_scope(tree, gid)
    if not (folder / "documents.json").is_file():
        return _first_run(kb, folder, name, ged_file, now)
    docs = _docs(folder)
    found, missing = _readings(folder, len(docs))
    if missing:
        return _waiting(name, missing)
    old = TreeScope.model_validate_json((folder / "scope.json").read_text(encoding="utf-8"))
    stale = set(stale_readings(old, now, list(found.values())))
    store.write_atomic(folder / "scope.json", now.model_dump_json(indent=2))
    for i, doc in enumerate(docs, 1):  # the jobs carry the tree as it is now
        _write_job(kb, folder, i, doc, now)
    if stale:
        redo = [_job_name(i) for i, r in found.items() if r.doc in stale]
        for file_name in redo:
            (folder / "readings" / file_name).unlink()
        return _waiting(name, redo, [(f"The tree changed since {len(redo)} reading(s) were made; they were "
                                      "deleted and must be read again.")])
    check_online(kb, ged_file, transport, run, probe)
    readings = [found[i] for i in sorted(found)]
    try:
        existing = ExistingCitations.from_tree(tree)
        notes = _person_notes(tree, now)
        proposals = build_proposals(now, docs, readings, existing, notes, CitationLinks(kb.settings, kb.root))
        resolve_places(proposals, Resolver(tree, kb.settings.gramps_document_source))
    except GrampsError as exc:
        raise ToolError(f"{tree.file_name} cannot be read: {exc}") from exc
    stamp = store.now()
    prev = store.load(kb, name) if store.exists(kb, name) else None
    if prev is not None:
        _carry_edits(prev.proposals, proposals)
    analysis = Analysis(name=name, scope=ScopeSpec(kind="person", id=f"{ged_file}#@{gid}@"), ged_file=ged_file,
                        base_hash="", index_state="collect", created=prev.created if prev else stamp, updated=stamp,
                        people=[f"{ged_file}#@{gid}@"], proposals=proposals, kind="collect", person=gid)
    store.save(kb, analysis)
    return StepResult(name=name, state="preview", preview=preview_text(kb, name, existing))


def preview_text(kb: KnowledgeBase, name: str, existing: ExistingCitations | None = None) -> str:
    """The grouped preview of the active proposals of a collect run."""
    from genea.collect.apply import (
        load_scope,  # apply imports the analysis helpers; keep this module light
    )

    analysis = store.load(kb, name)
    scope = load_scope(kb, name)
    active = [p for p in analysis.proposals if p.status == "active"]
    text = render_preview(name, collect_preview(scope, active, existing or ExistingCitations({})))
    folder = store.analysis_dir(kb, name)
    if not (folder / "documents.json").is_file():
        return text
    docs = _docs(folder)
    found, _ = _readings(folder, len(docs))
    links = CitationLinks(kb.settings, kb.root)
    doubts = [(docs[i - 1].path, found[i].doubts) for i in sorted(found) if found[i].doubts]
    section = doubts_section(doubts, {d.path: immich_links(d, links) for d in docs if d.path in dict(doubts)},
                             {d.path: d.perlite for d in docs})
    return "\n".join([text.rstrip("\n"), "", *section]) if section else text


def store_reading(kb: KnowledgeBase, name: str, raw: str, file_name: str | None = None) -> tuple[str | None, list[str]]:
    """Validate a reader's JSON against its job and store it as readings/NNN.json. (job file, errors)."""
    folder = store.analysis_dir(kb, name)
    if not (folder / "documents.json").is_file():
        raise ToolError(f"{name} has no documents.json; run `genea analysis collect` first.")
    docs = _docs(folder)
    job_file = None
    try:
        doc = json.loads(raw).get("doc")
    except (ValueError, AttributeError):
        doc = None
    for i, d in enumerate(docs, 1):
        if d.path == doc:
            job_file = _job_name(i)
    if job_file is None and file_name and (folder / "jobs" / file_name).is_file():
        job_file = file_name
    if job_file is None:
        return None, [f"doc: {doc!r} is not a document of {name}; copy `doc.path` from the job file."]
    job = load_job(folder, job_file)
    reading, errors = validate_reading(raw, job)
    if reading is not None and reading.doc != job.doc["path"]:
        reading, errors = None, [f"doc: {reading.doc!r} is not the document of job {job_file} ({job.doc['path']})"]
    if reading is None:
        return job_file, errors
    store.write_atomic(folder / "readings" / job_file, reading.model_dump_json(indent=2))
    return job_file, []


def reread(kb: KnowledgeBase, name: str, target: str) -> tuple[str, bool]:
    """After a correction of a document's .md: rebuild its job (same number, the current text and the scope as last
    read) and delete its reading, so the next collect asks for it again. (job file, whether a reading was deleted)."""
    folder = store.analysis_dir(kb, name)
    if not (folder / "documents.json").is_file():
        raise ToolError(f"{name} has no documents.json; run `genea analysis collect` first.")
    docs = _docs(folder)
    wanted = target.replace("\\", "/")
    number = None
    for i, d in enumerate(docs, 1):
        if wanted in (d.path, _job_name(i), _job_name(i)[:-5]) or (wanted.isdigit() and int(wanted) == i):
            number = i
    if number is None:
        raise ToolError(f"{target!r} is neither a document nor a job of {name}; give a job number like 001 or "
                        "the document path from the job file.")
    doc = docs[number - 1]
    if not (kb.root / doc.path).is_file():
        raise ToolError(f"{doc.path} does not exist any more.")
    scope = TreeScope.model_validate_json((folder / "scope.json").read_text(encoding="utf-8"))
    _write_job(kb, folder, number, doc, scope)
    reading = folder / "readings" / _job_name(number)
    deleted = reading.is_file()
    if deleted:
        reading.unlink()
    return _job_name(number), deleted
