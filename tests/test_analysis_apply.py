import json
import subprocess
from dataclasses import replace

import pytest
from fixtures.analysis_tree import DOCS, TREE
from fixtures.fake_gramps import FakeGramps

from genea.analysis import api, store
from genea.analysis.apply import snapshot_only, written_but_missing
from genea.analysis.models import Proposal, WriteRecord
from genea.gramps import snapshot
from genea.gramps.dates import to_gramps_date
from genea.index.embed import FakeEmbedder
from genea.index.indexer import index_kb
from genea.kb import KnowledgeBase, init_kb
from genea.tools.base import open_tools
from genea.tools.models import SourceRef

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


def _proposal(ctx, name, pid):
    return next(p for p in store.load(ctx.kb, name).proposals if p.id == pid)


def _body(prs):
    return prs[-1][prs[-1].index("--body") + 1]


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


def _no_writes(fake):
    return [r for r in fake.requests if r[0] in ("POST", "PUT") and r[1] != "/api/token/"]


def _no_writes_since(fake, start):
    return [r for r in fake.requests[start:] if r[0] in ("POST", "PUT") and r[1] != "/api/token/"]


def test_snapshot_pr_body_is_neutral(ctx, fake, run, prs):
    fake.exports.extra = {"I6": "0 @I6@ INDI\n1 NAME Peter /Bielik/ edited"}
    fake.exports.extra_from = 1
    snapshot_only(ctx, GED, fake.transport, run)
    assert "The tree as it is in Gramps Web, changes not yet in main." in _body(prs)
    assert "no genea writes" not in _body(prs)


def _written(ctx, name, operation, payload):
    """A proposal written to Gramps by the old per-proposal path, as analyses on disk still hold them."""
    analysis = store.load(ctx.kb, name)
    p = Proposal(id=f"p-{len(analysis.proposals) + 1}", author="user", operation=operation, payload=payload,
                 sources=[SourceRef(file="docs/zapis.txt")], rationale="why", created="now", status="written",
                 anchor={"type": "BIRT", "description": None, "date": "1 JAN 1878", "place": "Brno"},
                 written=WriteRecord(at="now", objects=[]))
    analysis.proposals.append(p)
    store.save(ctx.kb, analysis)
    return p.id


def test_written_but_missing(ctx, repo):
    name = _analysis(ctx)
    pid = _written(ctx, name, "update_event", {"person_id": f"{GED}#@I3@", "line": _line(ctx, "@I3@"),
                                               "date": "2 JAN 1878"})
    analysis = store.load(ctx.kb, name)
    p = next(x for x in analysis.proposals if x.id == pid)
    assert written_but_missing(ctx, analysis, p)
    assert api.read_analysis(ctx, name).not_in_tree == [pid]
    (repo / "tree.ged").write_bytes(TREE.replace("2 DATE 1 JAN 1878", "2 DATE 2 JAN 1878").encode("utf-8"))
    index_kb(ctx.kb, FakeEmbedder())
    assert not written_but_missing(ctx, analysis, p)


def test_family_proposal_cannot_be_checked_in_the_index(ctx):
    name = _analysis(ctx)
    pid = _written(ctx, name, "add_note", {"family_id": f"{GED}#@F1@", "text": "Rodina"})
    analysis = store.load(ctx.kb, name)
    assert not written_but_missing(ctx, analysis, next(x for x in analysis.proposals if x.id == pid))
