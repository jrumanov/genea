import json
import subprocess
from dataclasses import replace

import httpx
import pytest
from fixtures.analysis_tree import DOCS, TREE
from fixtures.fake_gramps import FakeGramps

from genea.analysis import api, store
from genea.gramps.write import write_proposal
from genea.analysis.apply import apply_analysis, prepare, snapshot_only, undo_proposal, written_but_missing
from genea.analysis.preview import PreviewUnavailable, build_preview
from genea.gramps import snapshot
from genea.gramps.dates import to_gramps_date
from genea.index.embed import FakeEmbedder
from genea.index.indexer import index_kb
from genea.kb import KnowledgeBase, init_kb
from genea.tools.base import ToolError, open_tools

GED = "fam/tree.ged"
CITE = ["[docs/zapis.txt]"]
PR_URL = "https://github.com/x/fam/pull/1"


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          check=True).stdout


def _repo(root):
    origin = root.parent / "origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(origin)], check=True, capture_output=True)
    work = root / "fam"
    work.mkdir(parents=True)
    git(work, "init", "-b", "main")
    git(work, "config", "user.name", "Test")
    git(work, "config", "user.email", "t@example.com")
    git(work, "config", "core.autocrlf", "false")
    (work / "tree.ged").write_bytes(TREE.encode("utf-8"))
    (work / "tree.gramps").write_bytes(b"<database/>")  # what the fake exports as the Gramps XML
    git(work, "add", "-A")
    git(work, "commit", "-m", "init")
    git(work, "remote", "add", "origin", str(origin))
    git(work, "push", "-u", "origin", "main")
    return work, origin


@pytest.fixture
def setup(tmp_path, monkeypatch):
    root = tmp_path / "kb"
    repo, origin = _repo(root)
    for rel, text in DOCS.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    base = init_kb(root)
    kb = KnowledgeBase(root, replace(base.settings, gramps_web_url="https://gw.test",
                                     gramps_web_trees={GED: "me"}))
    index_kb(kb, FakeEmbedder())
    monkeypatch.setenv("GENEA_GRAMPS_PASSWORD_ME", "pw")
    ctx = open_tools(kb, FakeEmbedder())
    yield ctx, repo, origin
    ctx.conn.close()


@pytest.fixture
def ctx(setup):
    return setup[0]


@pytest.fixture
def repo(setup):
    return setup[1]


_KINDS = {"people": "INDI", "families": "FAM", "notes": "NOTE"}


class _LiveExports(dict):
    """GED exports that follow the fake's objects.

    Records the fake has not changed since the start are the lines of TREE (so main equals the first export);
    a changed, new or removed object changes its record. `extra` replaces or adds records (xref -> text) from the
    `extra_from`-th GED export on, to simulate a change the proposals do not explain.
    """

    def __init__(self, fake):
        super().__init__()
        self.fake = fake
        self.ged_calls = 0
        self.extra: dict[str, str] = {}
        self.extra_from = 2
        self.blocks: dict[str, list[str]] = {}
        self.order: list[str] = []
        key = None
        for line in TREE.splitlines():
            if line.startswith("0 "):
                key = line.split("@")[1] if "@" in line else line.split()[1]
                self.order.append(key)
            self.blocks.setdefault(key, []).append(line)
        self.initial = self._signatures()

    def accept(self):
        """Treat what the fake holds now as what main has, without touching main's file (the tree hash stays)."""
        self.initial = self._signatures()

    def _state(self, kind, obj):
        data = {"obj": obj}
        data["events"] = [self.fake.objects["events"].get(r["ref"]) for r in obj.get("event_ref_list", [])]
        return json.dumps(data, sort_keys=True)

    def _signatures(self):
        sigs = {}
        for kind in _KINDS:
            for obj in self.fake.objects[kind].values():
                sigs[obj["gramps_id"]] = (kind, self._state(kind, obj))
        return sigs

    def get(self, key, default=None):
        if key != "ged":
            return b"<database/>"
        self.ged_calls += 1
        now = self._signatures()
        records = {x: list(lines) for x, lines in self.blocks.items()}
        records["HEAD"] = ["0 HEAD", "1 SOUR GENEA_TEST", f"1 NOTE export {self.ged_calls}"]  # differs per export
        order = list(self.order)
        for xref, (kind, state) in now.items():
            if self.initial.get(xref) != (kind, state):
                records[xref] = [f"0 @{xref}@ {_KINDS[kind]}", f"1 NAME {json.dumps(state)[:60]}", f"1 _STATE {state}"]
                if xref not in order:
                    order.insert(len(order) - 1, xref)
        for xref in self.initial.keys() - now.keys():
            if xref in order:
                order.remove(xref)
        if self.ged_calls >= self.extra_from:
            for xref, text in self.extra.items():
                records[xref] = text.split("\n")
                if xref not in order:
                    order.insert(len(order) - 1, xref)
        return ("\n".join(line for x in order for line in records[x]) + "\n").encode("utf-8")


def sync_main(fake, repo):
    """Make main hold what Gramps Web has now, as merging the snapshot PR would."""
    (repo / "tree.ged").write_bytes(fake.exports.get("ged"))
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "merged snapshot")
    git(repo, "push", "origin", "main")


def _handle(xref):
    return "h" + xref.strip("@")


def _event_handle(xref, tag):
    return "e" + xref.strip("@") + tag


@pytest.fixture
def fake(ctx):
    f = FakeGramps()
    f.add("sources", {"handle": "sgenea", "gramps_id": "S99", "title": "Genea"})
    places = {}
    for row in ctx.conn.execute("SELECT DISTINCT place FROM events WHERE place IS NOT NULL AND place != ''"):
        places[row["place"]] = f.add("places", {"handle": f"pl{len(places)}", "gramps_id": f"P{len(places)}",
                                                "profile": {"name": row["place"]}})
    parents: dict[str, list[str]] = {}
    for fam in ctx.conn.execute("SELECT xref FROM families WHERE ged_file = ?", (GED,)).fetchall():
        kids = [r["child_xref"] for r in ctx.conn.execute(
            "SELECT child_xref FROM family_children WHERE ged_file = ? AND family_xref = ?", (GED, fam["xref"]))]
        f.add("families", {"handle": _handle(fam["xref"]), "gramps_id": fam["xref"].strip("@"),
                           "child_ref_list": [{"ref": _handle(k)} for k in kids]})
        for k in kids:
            parents.setdefault(k, []).append(_handle(fam["xref"]))
    for person in ctx.conn.execute("SELECT xref, given, surname FROM persons WHERE ged_file = ?", (GED,)).fetchall():
        refs = []
        for ev in ctx.conn.execute("SELECT type, date_raw, place FROM events WHERE ged_file = ? AND owner_xref = ? "
                                   "AND type = 'BIRT'", (GED, person["xref"])):
            h = f.add("events", {"handle": _event_handle(person["xref"], "BIRT"), "type": "Birth",
                                 "date": to_gramps_date(ev["date_raw"]), "place": places.get(ev["place"], ""),
                                 "description": ""})
            refs.append({"ref": h})
        f.add("people", {"handle": _handle(person["xref"]), "gramps_id": person["xref"].strip("@"),
                         "event_ref_list": refs, "birth_ref_index": 0 if refs else -1, "death_ref_index": -1,
                         "parent_family_list": parents.get(person["xref"], []), "note_list": [],
                         "citation_list": [], "profile": {"name_given": person["given"],
                                                          "name_surname": person["surname"]}})
    f.exports = _LiveExports(f)
    return f


@pytest.fixture
def prs():
    return []


@pytest.fixture
def run(prs):
    def runner(args, cwd):
        if args[0] == "gh":
            if args[1] == "--version":
                return subprocess.CompletedProcess(args, 0, "gh version 2\n", "")
            prs.append(args)
            return subprocess.CompletedProcess(args, 0, f"Creating pull request\n{PR_URL}\n", "")
        return snapshot.default_runner(args, cwd)

    return runner


def _line(ctx, xref, tag="BIRT"):
    return ctx.conn.execute("SELECT line_no FROM events WHERE ged_file = ? AND owner_xref = ? AND type = ?",
                            (GED, xref, tag)).fetchone()["line_no"]


def _analysis(ctx):
    return api.analyze(ctx, "family", f"{GED}#@F1@").name


def _update(ctx, name, xref, new_date):
    return api.propose(ctx, name, "update_event", {"person_id": f"{GED}#{xref}", "line": _line(ctx, xref),
                                                   "date": new_date}, CITE, "the register says so").proposal_id


def _apply(ctx, name, fake, run, transport=None):
    plan = prepare(ctx, name, run=run)
    return apply_analysis(ctx, plan, transport or fake.transport, run)


def _proposal(ctx, name, pid):
    return next(p for p in store.load(ctx.kb, name).proposals if p.id == pid)


def _body(prs):
    return prs[-1][prs[-1].index("--body") + 1]


def test_apply_writes_and_opens_pr(ctx, fake, run, prs, repo):
    name = _analysis(ctx)
    pid = _update(ctx, name, "@I3@", "2 JAN 1878")
    api.build_iteration(ctx, name)
    result = _apply(ctx, name, fake, run)
    assert result.written == [pid] and result.stale == {} and result.failed == {}
    assert result.pr == PR_URL
    assert fake.objects["events"][_event_handle("@I3@", "BIRT")]["date"] == to_gramps_date("2 JAN 1878")
    p = _proposal(ctx, name, pid)
    assert p.status == "written" and p.written.pr == PR_URL
    assert _event_handle("@I3@", "BIRT") in [o.handle for o in p.written.objects]
    assert prs[-1][prs[-1].index("--title") + 1] == f"[tree] genea: {name} (1 changes)"
    body = _body(prs)
    assert f"- {pid}: Update the event" in body and "Why: the register says so" in body
    assert "Evidence: [docs/zapis.txt]" in body
    assert git(repo, "branch", "--show-current").strip() == "main"
    lines = (store.analysis_dir(ctx.kb, name) / "writes.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[-1])["method"] == "PUT"


def test_prepare_chooses_proposals(ctx, run):
    name = _analysis(ctx)
    _update(ctx, name, "@I3@", "2 JAN 1878")
    p2 = _update(ctx, name, "@I6@", "1821")
    assert [p.id for p in prepare(ctx, name, only=[p2], run=run).proposals] == [p2]
    with pytest.raises(ToolError, match="p-9"):
        prepare(ctx, name, only=["p-9"], run=run)


def test_apply_refuses_changed_tree(ctx, fake, run, repo):
    name = _analysis(ctx)
    _update(ctx, name, "@I3@", "2 JAN 1878")
    (repo / "tree.ged").write_bytes(TREE.replace("2 DATE 1910", "2 DATE 1911").encode("utf-8"))
    with pytest.raises(ToolError, match="tree changed after this analysis was made. Run `genea analysis build"):
        prepare(ctx, name, run=run)
    assert fake.requests == []


def test_apply_needs_no_build(ctx, fake, run):
    name = _analysis(ctx)
    pid = _update(ctx, name, "@I3@", "2 JAN 1878")
    assert store.load(ctx.kb, name).last_build is None
    assert _apply(ctx, name, fake, run).written == [pid]


def test_apply_refuses_dirty_or_behind_clone(ctx, fake, run, repo, setup, tmp_path):
    name = _analysis(ctx)
    _update(ctx, name, "@I3@", "2 JAN 1878")
    api.build_iteration(ctx, name)

    (repo / "stray.txt").write_text("x", encoding="utf-8")
    with pytest.raises(ToolError, match="not clean"):
        prepare(ctx, name, run=run)
    (repo / "stray.txt").unlink()

    other = tmp_path / "other"
    git(tmp_path, "clone", str(setup[2]), str(other))
    git(other, "config", "user.name", "Test")
    git(other, "config", "user.email", "t@example.com")
    (other / "README").write_text("x", encoding="utf-8")
    git(other, "add", "-A")
    git(other, "commit", "-m", "elsewhere")
    git(other, "push", "origin", "main")
    with pytest.raises(ToolError, match="behind"):
        prepare(ctx, name, run=run)
    git(repo, "pull")

    def no_gh(args, cwd):
        if args[0] == "gh":
            raise OSError("not found")
        return run(args, cwd)

    with pytest.raises(ToolError, match="gh"):
        prepare(ctx, name, run=no_gh)
    plan = prepare(ctx, name, run=run)
    with pytest.raises(ToolError, match="gh"):
        apply_analysis(ctx, plan, fake.transport, no_gh)  # checked again before writing
    assert fake.requests == []


def test_stale_and_written_mixed(ctx, fake, run, prs, repo):
    name = _analysis(ctx)
    p1 = _update(ctx, name, "@I3@", "2 JAN 1878")
    p2 = _update(ctx, name, "@I4@", "2 JUN 1878")
    api.build_iteration(ctx, name)
    fake.objects["events"][_event_handle("@I3@", "BIRT")]["date"] = to_gramps_date("5 JAN 1878")
    fake.exports.accept()  # an edit made in Gramps Web that main already has
    result = _apply(ctx, name, fake, run)
    assert result.written == [p2] and list(result.stale) == [p1]
    assert "5 JAN 1878" in result.stale[p1]
    body = _body(prs)
    assert "Not written:" in body and f"- {p1} (stale): Gramps has" in body
    assert _proposal(ctx, name, p1).status == "stale"


def test_nothing_written_no_pr(ctx, fake, run, prs, repo):
    name = _analysis(ctx)
    p1 = _update(ctx, name, "@I3@", "2 JAN 1878")
    api.build_iteration(ctx, name)
    fake.objects["events"][_event_handle("@I3@", "BIRT")]["date"] = to_gramps_date("5 JAN 1878")
    fake.exports.accept()  # an edit made in Gramps Web that main already has
    result = _apply(ctx, name, fake, run)
    assert result.pr is None and result.written == [] and p1 in result.stale
    assert prs == []
    assert git(repo, "branch", "--list").split() == ["*", "main"]


def _new_child(ctx, name):
    person = api.propose(ctx, name, "add_person", {"given": "Mária", "surname": "Weiss", "sex": "F",
                                                   "birth_date": "1883"}, CITE, "why").proposal_id
    link = api.propose(ctx, name, "link_child", {"family_id": f"{GED}#@F1@", "child_id": f"proposal:{person}"},
                       CITE, "why").proposal_id
    return person, link


def test_link_child_to_new_person_in_same_apply(ctx, fake, run):
    name = _analysis(ctx)
    person, link = _new_child(ctx, name)
    api.build_iteration(ctx, name)
    result = _apply(ctx, name, fake, run)
    assert result.written == [person, link]
    handle = next(o.handle for o in _proposal(ctx, name, person).written.objects if o.kind == "people")
    assert {"_class": "ChildRef", "ref": handle} in fake.objects["families"][_handle("@F1@")]["child_ref_list"]


def test_link_child_goes_stale_with_its_person(ctx, fake, run, repo):
    name = _analysis(ctx)
    person, link = _new_child(ctx, name)
    api.build_iteration(ctx, name)
    fake.add("people", {"handle": "dup", "gramps_id": "I99", "profile": {
        "name_given": "Mária", "name_surname": "Weiss", "birth": {"date": "1883"}}})
    fake.exports.accept()  # an edit made in Gramps Web that main already has
    result = _apply(ctx, name, fake, run)
    assert result.written == [] and set(result.stale) == {person, link}
    assert "was not written" in result.stale[link]


def test_saved_after_each_proposal(ctx, fake, run, monkeypatch):
    name = _analysis(ctx)
    p1 = _update(ctx, name, "@I3@", "2 JAN 1878")
    p2 = _update(ctx, name, "@I4@", "2 JUN 1878")
    api.build_iteration(ctx, name)

    real = write_proposal

    def crashing(client, target, log, links=None):
        if target.proposal.id == p2:
            raise RuntimeError("crash")
        return real(client, target, log, links)

    monkeypatch.setattr("genea.analysis.apply.write_proposal", crashing)
    with pytest.raises(ToolError, match=f"after {p1} were written.*genea snapshot {GED}"):
        _apply(ctx, name, fake, run)
    assert _proposal(ctx, name, p1).status == "written"
    assert _proposal(ctx, name, p2).status == "active"


def test_undo_restores_and_reactivates(ctx, fake, run, prs, repo):
    name = _analysis(ctx)
    pid = _update(ctx, name, "@I3@", "2 JAN 1878")
    api.build_iteration(ctx, name)
    _apply(ctx, name, fake, run)
    sync_main(fake, repo)
    result = undo_proposal(ctx, name, pid, fake.transport, run)
    assert result.failed == {} and result.pr == PR_URL
    assert fake.objects["events"][_event_handle("@I3@", "BIRT")]["date"] == to_gramps_date("1 JAN 1878")
    p = _proposal(ctx, name, pid)
    assert p.status == "active" and p.written is None
    assert prs[-1][prs[-1].index("--title") + 1] == f"[tree] genea: undo {name} {pid}"


def test_undo_new_person_newest_first(ctx, fake, run, repo, prs):
    name = _analysis(ctx)
    person, link = _new_child(ctx, name)
    api.build_iteration(ctx, name)
    people = set(fake.objects["people"])
    _apply(ctx, name, fake, run)
    sync_main(fake, repo)
    with pytest.raises(ToolError, match=f"undo {link} first"):
        undo_proposal(ctx, name, person, fake.transport, run)
    assert undo_proposal(ctx, name, link, fake.transport, run).failed == {}
    assert "Changed but not written" not in _body(prs)
    sync_main(fake, repo)
    assert fake.objects["families"][_handle("@F1@")]["child_ref_list"] == [
        {"ref": _handle(x)} for x in ("@I3@", "@I4@", "@I5@")]
    assert undo_proposal(ctx, name, person, fake.transport, run).failed == {}
    assert "Check: every changed record is explained by a proposal." in _body(prs)
    assert "Written but missing" not in _body(prs)
    assert set(fake.objects["people"]) == people and len(fake.objects["events"]) == 6


def test_undo_conflict_leaves_written(ctx, fake, run, repo):
    name = _analysis(ctx)
    pid = _update(ctx, name, "@I3@", "2 JAN 1878")
    api.build_iteration(ctx, name)
    _apply(ctx, name, fake, run)
    fake.objects["events"][_event_handle("@I3@", "BIRT")]["description"] = "edited by hand"
    sync_main(fake, repo)
    result = undo_proposal(ctx, name, pid, fake.transport, run)
    assert f"undo event {_event_handle('@I3@', 'BIRT')}" in result.failed[pid]
    assert result.pr is None
    assert _proposal(ctx, name, pid).status == "written"


def test_undo_refuses_foreign_transaction(ctx, fake, run, repo):
    name = _analysis(ctx)
    pid = _update(ctx, name, "@I3@", "2 JAN 1878")
    api.build_iteration(ctx, name)
    _apply(ctx, name, fake, run)
    foreign = fake.seed_transaction("Remove Family", [("Family", "fOTHER")] * 3)
    analysis = store.load(ctx.kb, name)
    next(p for p in analysis.proposals if p.id == pid).written.objects[0].transaction = foreign
    store.save(ctx.kb, analysis)
    sync_main(fake, repo)
    with pytest.raises(ToolError, match="not genea's own"):
        undo_proposal(ctx, name, pid, fake.transport, run)
    assert fake.undone == []
    assert _proposal(ctx, name, pid).status == "written"


def test_undo_unknown_transaction_is_refused(ctx, fake, run):
    name = _analysis(ctx)
    pid = _update(ctx, name, "@I3@", "2 JAN 1878")
    api.build_iteration(ctx, name)
    _apply(ctx, name, fake, run)
    analysis = store.load(ctx.kb, name)
    next(p for p in analysis.proposals if p.id == pid).written.objects[0].transaction = 0
    store.save(ctx.kb, analysis)
    start = len(fake.requests)
    with pytest.raises(ToolError, match="by hand"):
        undo_proposal(ctx, name, pid, fake.transport, run)
    assert fake.requests[start:] == []
    assert _proposal(ctx, name, pid).status == "written"


def test_build_skips_written(ctx, fake, run):
    name = _analysis(ctx)
    pid = _update(ctx, name, "@I3@", "2 JAN 1878")
    api.build_iteration(ctx, name)
    _apply(ctx, name, fake, run)
    result = api.build_iteration(ctx, name)
    assert pid not in result.applied and pid not in result.stale
    assert store.load(ctx.kb, name).last_build.proposals == []


def test_written_but_missing(ctx, fake, run, repo):
    name = _analysis(ctx)
    pid = _update(ctx, name, "@I3@", "2 JAN 1878")
    api.build_iteration(ctx, name)
    _apply(ctx, name, fake, run)
    analysis = store.load(ctx.kb, name)
    p = next(x for x in analysis.proposals if x.id == pid)
    assert written_but_missing(ctx, analysis, p)
    assert api.read_analysis(ctx, name).not_in_tree == [pid]
    report = (store.analysis_dir(ctx.kb, name) / "report.md").read_text(encoding="utf-8")
    assert f"**{pid}** (user, written, not in the current tree)" in report
    (repo / "tree.ged").write_bytes(TREE.replace("2 DATE 1 JAN 1878", "2 DATE 2 JAN 1878").encode("utf-8"))
    index_kb(ctx.kb, FakeEmbedder())
    assert not written_but_missing(ctx, analysis, p)


def test_family_proposal_cannot_be_checked_in_the_index(ctx, fake, run):
    name = _analysis(ctx)
    pid = api.propose(ctx, name, "add_note", {"family_id": f"{GED}#@F1@", "text": "Rodina"}, CITE, "why").proposal_id
    api.build_iteration(ctx, name)
    _apply(ctx, name, fake, run)
    analysis = store.load(ctx.kb, name)
    assert not written_but_missing(ctx, analysis, next(x for x in analysis.proposals if x.id == pid))


def test_snapshot_only(ctx, fake, run, prs, repo):
    assert "matches main" in snapshot_only(ctx, GED, fake.transport, run)
    fake.add("people", {"handle": "hnew", "gramps_id": "I99", "profile": {}})
    assert snapshot_only(ctx, GED, fake.transport, run).endswith(PR_URL)
    assert prs[-1][prs[-1].index("--title") + 1] == f"[tree] Snapshot {snapshot._today()} from Gramps Web"
    assert "changes not yet in main" in _body(prs)
    assert git(repo, "log", "--format=%s", "-1", f"genea/{snapshot._today()}-snapshot").strip().endswith(
        "from Gramps Web")
    git(repo, "merge", f"genea/{snapshot._today()}-snapshot")
    git(repo, "push", "origin", "main")
    prs.clear()
    assert "matches main" in snapshot_only(ctx, GED, fake.transport, run)
    assert prs == []


def test_crash_before_anything_written_is_raised_as_is(ctx, fake, run, monkeypatch):
    name = _analysis(ctx)
    _update(ctx, name, "@I3@", "2 JAN 1878")
    api.build_iteration(ctx, name)

    def handler(request):
        if request.method == "PUT":
            raise RuntimeError("crash")
        return fake._handle(request)

    def crashing(client, target, log, links=None):
        raise RuntimeError("crash")

    monkeypatch.setattr("genea.analysis.apply.write_proposal", crashing)
    with pytest.raises(RuntimeError):
        _apply(ctx, name, fake, run)


def test_failed_proposal_is_retried_after_rebuild(ctx, fake, run):
    name = _analysis(ctx)
    pid = _update(ctx, name, "@I3@", "2 JAN 1878")
    api.build_iteration(ctx, name)
    fake.fail_on[("PUT", "/api/events/")] = 500
    result = _apply(ctx, name, fake, run)
    assert pid in result.failed and _proposal(ctx, name, pid).status == "failed"
    built = api.build_iteration(ctx, name)
    assert pid in built.applied
    p = _proposal(ctx, name, pid)
    assert p.status == "active" and p.error is None
    assert store.load(ctx.kb, name).last_build.proposals == [pid]
    assert _apply(ctx, name, fake, run).written == [pid]
    assert _proposal(ctx, name, pid).status == "written"


def test_conflict_after_a_restored_update_is_stale(ctx, fake, run):
    name = _analysis(ctx)
    link = api.propose(ctx, name, "link_child", {"family_id": f"{GED}#@F1@", "child_id": f"{GED}#@I7@"},
                       CITE, "why").proposal_id
    api.build_iteration(ctx, name)
    fake.fail_on[("PUT", "/api/people/")] = 412  # the child's PUT, after the family PUT went through
    before = list(fake.objects["families"]["hF1"]["child_ref_list"])
    result = _apply(ctx, name, fake, run)
    assert result.written == [] and link in result.stale and result.failed == {}
    assert _proposal(ctx, name, link).status == "stale"
    assert fake.objects["families"]["hF1"]["child_ref_list"] == before


def test_pure_conflict_is_stale(ctx, fake, run):
    name = _analysis(ctx)
    pid = _update(ctx, name, "@I3@", "2 JAN 1878")
    api.build_iteration(ctx, name)
    fake.fail_on[("PUT", "/api/events/")] = 412
    result = _apply(ctx, name, fake, run)
    assert "changed in Gramps while writing" in result.stale[pid]


def test_failed_new_person_makes_its_link_stale(ctx, fake, run):
    name = _analysis(ctx)
    person, link = _new_child(ctx, name)
    api.build_iteration(ctx, name)
    fake.fail_on[("POST", "/api/people/")] = 500
    result = _apply(ctx, name, fake, run)
    assert person in result.failed
    assert result.stale[link] == f"{person} was not written"


def test_partial_undo_says_how_many(ctx, fake, run, repo):
    name = _analysis(ctx)
    person, _ = _new_child(ctx, name)
    api.withdraw(ctx, name, "p-2")
    api.build_iteration(ctx, name)
    _apply(ctx, name, fake, run)
    sync_main(fake, repo)
    p = _proposal(ctx, name, person)
    created = next(o.handle for o in p.written.objects if o.kind == "people")
    newest = max(o.transaction for o in p.written.objects)
    oldest = next(o.transaction for o in p.written.objects if o.kind == "people" and o.created)
    count = len({o.transaction for o in p.written.objects})
    real = fake._undo

    def undo(tid):  # the oldest transaction (the person's creation) no longer applies
        if tid == oldest:
            return fake._json(409, {"error": {"message": "Object changed"}})
        return real(tid)

    fake._undo = undo
    result = undo_proposal(ctx, name, person, fake.transport, run)
    undone = len({o.transaction for o in p.written.objects if o.transaction > oldest})
    assert f"{undone} of {count} transaction(s) were undone in Gramps, the rest stay" in result.failed[person]
    assert "fix person" in result.failed[person]
    assert _proposal(ctx, name, person).status == "written"
    assert {o.transaction for o in _proposal(ctx, name, person).written.objects} == {oldest, min(o.transaction for o in p.written.objects)}  # the citation made before the person, and the person
    assert created in fake.objects["people"] and newest != oldest


def test_second_resi_same_place_reuses(ctx, fake, run):
    name = _analysis(ctx)
    for address in ("Hlavná 5, Nitra", "Dlhá 2, Nitra"):
        api.propose(ctx, name, "add_event", {"person_id": f"{GED}#@I7@", "type": "RESI", "address": address,
                                             "place": "Nitra"}, CITE, "why")
    api.build_iteration(ctx, name)
    start = len(fake.requests)
    result = _apply(ctx, name, fake, run)
    assert result.written == ["p-1", "p-2"] and result.stale == {} and result.failed == {}
    assert [r for r in fake.requests[start:] if r == ("POST", "/api/places/")] == [("POST", "/api/places/")]


def test_prepare_refuses_undecided(ctx, fake, run):
    name = _analysis(ctx)
    pid = api.propose(ctx, name, "add_event", {"person_id": f"{GED}#@I3@", "type": "BIRT", "date": "2 JAN 1878"},
                      CITE, "why", conflict_line=_line(ctx, "@I3@")).proposal_id
    api.build_iteration(ctx, name)
    with pytest.raises(ToolError, match=f"{pid} have an undecided conflict"):
        prepare(ctx, name, run=run)
    analysis = store.load(ctx.kb, name)
    next(p for p in analysis.proposals if p.id == pid).conflict.decision = "both"
    store.save(ctx.kb, analysis)
    api.build_iteration(ctx, name)
    assert [p.id for p in prepare(ctx, name, run=run).proposals] == [pid]


def _no_writes(fake):
    return [r for r in fake.requests if r[0] in ("POST", "PUT") and r[1] != "/api/token/"]


def _no_writes_since(fake, start):
    return [r for r in fake.requests[start:] if r[0] in ("POST", "PUT") and r[1] != "/api/token/"]


def test_apply_refuses_when_gramps_differs_from_main(ctx, fake, run, prs):
    name = _analysis(ctx)
    _update(ctx, name, "@I3@", "2 JAN 1878")
    fake.exports.extra = {"I6": "0 @I6@ INDI\n1 NAME Peter /Bielik/ edited"}
    fake.exports.extra_from = 1  # a user edit in Gramps Web that main does not have
    plan = prepare(ctx, name, run=run)
    with pytest.raises(ToolError, match=f"Nothing was written.*not in main.*open, merge it.*genea snapshot {GED}.*git pull.*try again"):
        apply_analysis(ctx, plan, fake.transport, run)
    assert _no_writes(fake) == [] and prs == []
    assert _proposal(ctx, name, "p-1").status == "active"


def test_apply_refuses_when_document_source_missing(ctx, fake, run, prs):
    name = _analysis(ctx)
    _update(ctx, name, "@I3@", "2 JAN 1878")
    del fake.objects["sources"]["sgenea"]
    with pytest.raises(ToolError, match="Nothing was written to Gramps Web: source 'Genea' not in Gramps"):
        _apply(ctx, name, fake, run)
    assert _no_writes(fake) == [] and prs == []


def test_apply_opens_one_commit_pr_without_head_noise(ctx, fake, run, repo, prs):
    name = _analysis(ctx)
    _update(ctx, name, "@I3@", "2 JAN 1878")
    _apply(ctx, name, fake, run)
    branch = git(repo, "branch", "--list", "genea/*", "--format=%(refname:short)").split()[0]
    assert len(git(repo, "log", "--format=%H", f"main..{branch}").split()) == 1
    committed = git(repo, "show", f"{branch}:tree.ged").split("0 @")[0]
    assert "export 2" not in committed  # the export's own HEAD is not in the PR
    assert committed == git(repo, "show", "main:tree.ged").split("0 @")[0]  # main's HEAD record
    assert git(repo, "diff", "--name-only", "main", branch).split() == ["tree.ged"]


def test_apply_pr_body_has_check_section(ctx, fake, run, prs):
    name = _analysis(ctx)
    _update(ctx, name, "@I3@", "2 JAN 1878")
    _apply(ctx, name, fake, run)
    assert "Check: every changed record is explained by a proposal." in _body(prs)
    assert "Changed but not written" not in _body(prs)


def test_apply_pr_body_names_the_records_of_each_proposal(ctx, fake, run, prs):
    name = _analysis(ctx)
    p1 = _update(ctx, name, "@I3@", "2 JAN 1878")
    p2 = _update(ctx, name, "@I4@", "2 JUN 1878")
    _apply(ctx, name, fake, run)
    body = _body(prs)
    assert f"- {p1}:" in body and f"- {p2}:" in body
    assert body.count("  Records: ") == 2
    assert f"event {_event_handle('@I3@', 'BIRT')}" in body and f"event {_event_handle('@I4@', 'BIRT')}" in body


def test_apply_pr_body_lists_unexpected_record(ctx, fake, run, prs):
    name = _analysis(ctx)
    pid = _update(ctx, name, "@I3@", "2 JAN 1878")
    fake.exports.extra = {"I6": "0 @I6@ INDI\n1 NAME Peter /Bielik/ edited"}  # only the second export has it
    result = _apply(ctx, name, fake, run)
    assert result.pr == PR_URL and result.written == [pid]
    assert "Changed but not written by genea:\n- I6" in _body(prs)
    assert "Changed but not written by genea:\n- I6" in result.message


def test_undo_refuses_when_gramps_differs_from_main(ctx, fake, run, prs):
    name = _analysis(ctx)
    pid = _update(ctx, name, "@I3@", "2 JAN 1878")
    _apply(ctx, name, fake, run)  # the PR is not merged: main lacks the write
    start = len(fake.requests)
    prs.clear()
    with pytest.raises(ToolError, match=f"Nothing was undone.*not in main.*open, merge it.*genea snapshot {GED}.*git pull.*try again"):
        undo_proposal(ctx, name, pid, fake.transport, run)
    assert _no_writes_since(fake, start) == [] and prs == []
    assert not [r for r in fake.requests[start:] if "undo" in r[1]]
    assert _proposal(ctx, name, pid).status == "written"


def test_undo_pr_has_check_section(ctx, fake, run, prs, repo):
    name = _analysis(ctx)
    pid = _update(ctx, name, "@I3@", "2 JAN 1878")
    _apply(ctx, name, fake, run)
    sync_main(fake, repo)
    undo_proposal(ctx, name, pid, fake.transport, run)
    assert "Check: every changed record is explained by a proposal." in _body(prs)


def test_prepare_follows_the_last_build_after_the_tree_changes(ctx, run, repo):
    name = _analysis(ctx)
    _update(ctx, name, "@I3@", "2 JAN 1878")
    changed = TREE.replace("2 DATE 1910", "2 DATE 1911").encode("utf-8")
    (repo / "tree.ged").write_bytes(changed)
    with pytest.raises(ToolError, match=f"genea analysis build {name}"):  # never built: analysis.base_hash
        prepare(ctx, name, run=run)
    (repo / "tree.ged").write_bytes(TREE.encode("utf-8"))
    api.build_iteration(ctx, name)
    assert prepare(ctx, name, run=run).proposals
    (repo / "tree.ged").write_bytes(changed)
    with pytest.raises(ToolError, match="tree changed"):
        prepare(ctx, name, run=run)
    git(repo, "commit", "-am", "tree changed")
    git(repo, "push", "origin", "main")
    index_kb(ctx.kb, FakeEmbedder())
    api.build_iteration(ctx, name)  # refreshes last_build
    assert prepare(ctx, name, run=run).proposals


def test_link_to_a_person_written_in_an_earlier_run_has_a_clean_check(ctx, fake, run, prs):
    name = _analysis(ctx)
    person, link = _new_child(ctx, name)
    plan = prepare(ctx, name, only=[person], run=run)
    apply_analysis(ctx, plan, fake.transport, run)
    fake.exports.accept()  # the first PR was merged
    result = apply_analysis(ctx, prepare(ctx, name, only=[link], run=run), fake.transport, run)
    assert result.written == [link]
    assert "Check: every changed record is explained by a proposal." in _body(prs)
    assert "Changed but not written" not in result.message


def test_failed_proposal_owner_is_not_listed_as_unexpected(ctx, fake, run, prs):
    name = _analysis(ctx)
    failing = _update(ctx, name, "@I3@", "2 JAN 1878")
    ok = _update(ctx, name, "@I4@", "2 JUN 1878")
    fake.fail_on[("PUT", "/api/events/")] = 500
    fake.exports.extra = {"I3": "0 @I3@ INDI\n1 NAME x\n1 CHAN\n2 DATE 1 JAN 2027"}  # the cleanup's new CHAN date
    result = _apply(ctx, name, fake, run)
    assert failing in result.failed and result.written == [ok]
    assert "Check: every changed record is explained by a proposal." in _body(prs)


def test_snapshot_pr_body_is_neutral(ctx, fake, run, prs):
    fake.exports.extra = {"I6": "0 @I6@ INDI\n1 NAME Peter /Bielik/ edited"}
    fake.exports.extra_from = 1
    snapshot_only(ctx, GED, fake.transport, run)
    assert "The tree as it is in Gramps Web, changes not yet in main." in _body(prs)
    assert "no genea writes" not in _body(prs)


def test_build_preview_reads_gramps_and_writes_nothing(ctx, fake):
    name = _analysis(ctx)
    _update(ctx, name, "@I3@", "2 JAN 1878")
    analysis = store.load(ctx.kb, name)
    text = build_preview(ctx, analysis, analysis.proposals, fake.transport)
    assert text.startswith(f"# Genea preview: {name}")
    assert "(in Gramps)" in text and "~ change on EVENT BIRT" in text
    assert [r for r in fake.requests if r[0] in ("POST", "PUT") and "/api/token" not in str(r[1])] == []


def test_build_preview_unreachable_raises_preview_unavailable(ctx):
    name = _analysis(ctx)
    _update(ctx, name, "@I3@", "2 JAN 1878")
    analysis = store.load(ctx.kb, name)

    def down(request):
        raise httpx.ConnectError("down")

    with pytest.raises(PreviewUnavailable):
        build_preview(ctx, analysis, analysis.proposals, httpx.MockTransport(down))


def test_apply_says_when_immich_links_were_left_out(ctx, fake, run, monkeypatch):
    from dataclasses import replace as _replace
    from genea.links import CitationLinks as _Links
    root = ctx.kb.root
    (root / "docs" / "zapis.md").write_text("# Zápis\n", encoding="utf-8")
    (root / "docs" / "zapis.jpg").write_bytes(b"x")
    object.__setattr__(ctx.kb, "settings", _replace(ctx.kb.settings, immich_url_remote="https://immich.ts.net",
                                                    perlite_url_remote="https://perlite.ts.net"))

    def down(self, path):
        raise OSError("down")

    monkeypatch.setattr(_Links, "_immich_lookup", down)
    name = _analysis(ctx)
    api.propose(ctx, name, "add_note", {"person_id": f"{GED}#@I3@", "text": "Poznámka"}, CITE, "why")
    api.build_iteration(ctx, name)
    result = _apply(ctx, name, fake, run)
    assert result.written == ["p-1"]
    assert "could not be reached" in result.message and "docs/zapis" in result.message
