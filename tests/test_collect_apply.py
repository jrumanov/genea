import re
import copy
import json
import subprocess
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fixtures.fake_gramps import FakeGramps
from fixtures.gramps_xml import to_gramps_xml

from genea.analysis import store
from genea.analysis.models import Analysis, Proposal, ScopeSpec
from genea.collect.apply import apply_collect, undo_collect
from genea.collect.scope import ScopeEvent, TreeScope
from genea.gramps import snapshot
from genea.kb import KnowledgeBase, init_kb
from genea.tools.base import ToolError
from genea.tools.models import SourceRef

GED = "fam/tree.ged"
NAME = "tree-collect-I1"
PR_URL = "https://github.com/x/fam/pull/1"
DOC = "docs/a.md"


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          check=True).stdout


class _Exports(dict):
    """A GED export that follows the fake's objects: one line per object."""

    def __init__(self, fake):
        super().__init__()
        self.fake = fake

    def get(self, key, default=None):
        if key == "gramps":
            return to_gramps_xml(self.fake.objects)
        if key != "ged":
            return b"<database/>"
        lines = ["0 HEAD", "1 SOUR GENEA_TEST"]
        for kind in sorted(self.fake.objects):
            for h in sorted(self.fake.objects[kind]):
                lines.append(f"0 @{h}@ _OBJ {json.dumps(self.fake.objects[kind][h], sort_keys=True)}")
        lines.append("0 TRLR")
        return ("\n".join(lines) + "\n").encode("utf-8")


def _fake():
    f = FakeGramps()
    f.add("sources", {"handle": "sgenea", "gramps_id": "S0001", "title": "Genea"})
    f.add("places", {"handle": "pbrno", "gramps_id": "P0001", "profile": {"name": "Brno"}})
    f.add("notes", {"handle": "nold", "gramps_id": "N0001",
                    "text": {"_class": "StyledText", "string": "perlite: https://p.test/old"}})
    f.add("citations", {"handle": "cold", "gramps_id": "C0001", "source_handle": "sgenea", "page": "old",
                        "note_list": ["nold"]})
    f.add("events", {"handle": "eb", "gramps_id": "E0001", "type": "Birth", "place": "pbrno", "change": 3,
                     "citation_list": []})
    f.add("events", {"handle": "em", "gramps_id": "E0002", "type": "Marriage", "place": "", "change": 4,
                     "citation_list": []})
    f.add("families", {"handle": "f1", "gramps_id": "F1", "change": 20,
                       "event_ref_list": [{"_class": "EventRef", "ref": "em", "role": "Family"}]})
    f.add("people", {"handle": "i1", "gramps_id": "I1", "change": 10, "note_list": [], "family_list": ["f1"],
                     "event_ref_list": [{"_class": "EventRef", "ref": "eb", "role": "Primary"}],
                     "birth_ref_index": 0, "death_ref_index": -1})
    f.exports = _Exports(f)
    return f


def _scope():
    return TreeScope(
        person={"gramps_id": "I1", "handle": "i1", "name": "Ján Weiss"}, families=["F1"],
        events=[ScopeEvent(key="person:eb", handle="eb", type="Birth", date="", place="Brno", change=3, citations=[]),
                ScopeEvent(key="family:F1:em", handle="em", type="Marriage", date="", place="", change=4,
                           citations=[])],
        changes={"person": 10, "F1": 20})


def _p(pid, operation, payload, status="active"):
    return Proposal(id=pid, author="claude", operation=operation, payload=payload, sources=[SourceRef(file=DOC)],
                    rationale="quote", created="2026-12-25T10:00:00", status=status)


def _proposals():
    return [
        _p("p-1", "cite_event", {"event_key": "person:eb", "doc": DOC, "citation": "new", "page": "Krst",
                                 "note": "perlite: https://p.test/a"}),
        _p("p-2", "cite_event", {"event_key": "family:F1:em", "doc": DOC, "citation": f"new:{DOC}", "page": "Krst",
                                 "note": None}),
        _p("p-3", "cite_event", {"event_key": "family:F1:em", "doc": "docs/old.md", "citation": "cold",
                                 "page": "old", "note": None}),
        _p("p-4", "add_event", {"owner": "person", "tag": "RESI", "date": "1900", "place": "Košice",
                                "address": "Hlavná 1", "note": "Býval tam.", "doc": DOC, "citation": f"new:{DOC}",
                                "page": "Krst", "note_links": None,
                                "place_match": {"handle": None, "title": None, "candidates": []}}),
        _p("p-5", "add_note", {"text": "TODO: find the death", "kind": "todo"}),
        _p("p-6", "add_note", {"text": "withdrawn text", "kind": "note"}, status="withdrawn"),
    ]


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = tmp_path / "kb"
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(origin)], check=True, capture_output=True)
    work = root / "fam"
    work.mkdir(parents=True)
    git(work, "init", "-b", "main")
    git(work, "config", "user.name", "Test")
    git(work, "config", "user.email", "t@example.com")
    git(work, "config", "core.autocrlf", "false")
    fake = _fake()
    (work / "tree.ged").write_bytes(fake.exports.get("ged"))
    (work / "tree.gramps").write_bytes(fake.exports.get("gramps"))
    git(work, "add", "-A")
    git(work, "commit", "-m", "init")
    git(work, "remote", "add", "origin", str(origin))
    git(work, "push", "-u", "origin", "main")
    base = init_kb(root)
    kb = KnowledgeBase(root, replace(base.settings, gramps_web_url="https://gw.test", gramps_web_trees={GED: "me"}))
    monkeypatch.setenv("GENEA_GRAMPS_PASSWORD_ME", "pw")
    ctx = SimpleNamespace(kb=kb)
    analysis = Analysis(name=NAME, scope=ScopeSpec(kind="person", id=f"{GED}#@I1@"), ged_file=GED, base_hash="x",
                        index_state="complete", created="2026-12-25T10:00:00", updated="2026-12-25T10:00:00",
                        kind="collect", person="I1", proposals=_proposals())
    store.save(kb, analysis)
    (store.analysis_dir(kb, NAME) / "scope.json").write_text(_scope().model_dump_json(), encoding="utf-8")
    prs = []

    def run(args, cwd):
        if args[0] == "gh":
            if args[1] == "--version":
                return subprocess.CompletedProcess(args, 0, "gh version 2\n", "")
            prs.append(args)
            return subprocess.CompletedProcess(args, 0, f"Creating pull request\n{PR_URL}\n", "")
        return snapshot.default_runner(args, cwd)

    return SimpleNamespace(ctx=ctx, fake=fake, run=run, prs=prs, kb=kb, repo=work)


def _apply(env, **kw):
    return apply_collect(env.ctx, NAME, env.fake.transport, env.run, **kw)


def _posts(fake):
    return [r for r in fake.requests if r[0] in ("POST", "PUT") and r[1] != "/api/token/"]


def test_whole_run_is_one_transaction(env):
    before = len(env.fake.history)
    result = _apply(env)
    assert len(env.fake.history) == before + 1
    assert _posts(env.fake) == [("POST", "/api/transactions/")]
    analysis = store.load(env.kb, NAME)
    tid = env.fake.history[-1]["id"]
    assert analysis.transaction == tid
    written = [p for p in analysis.proposals if p.status == "written"]
    assert [p.id for p in written] == ["p-1", "p-2", "p-3", "p-4", "p-5"]
    assert all(o.transaction == tid for p in written for o in p.written.objects)
    tx_handles = {c["obj_handle"] for c in env.fake.history[-1]["changes"]}
    assert tx_handles == {o.handle for p in written for o in p.written.objects}
    o = env.fake.objects
    birth_cites = o["events"]["eb"]["citation_list"]
    assert len(birth_cites) == 1
    new_cite = o["citations"][birth_cites[0]]
    assert new_cite["source_handle"] == "sgenea" and new_cite["page"] == "Krst"
    assert new_cite["gramps_id"] == "C0002"
    assert o["notes"][new_cite["note_list"][0]]["text"]["string"] == "perlite: https://p.test/a"
    assert o["events"]["em"]["citation_list"] == [birth_cites[0], "cold"]  # one new citation per document
    person = o["people"]["i1"]
    new_event = o["events"][person["event_ref_list"][1]["ref"]]
    assert new_event["type"] == "Residence" and new_event["citation_list"] == [birth_cites[0]]
    assert new_event["description"] == "Adresa: Hlavná 1"
    place = o["places"][new_event["place"]]
    assert place["name"]["value"] == "Košice" and place["gramps_id"] == "P0002"
    assert o["notes"][new_event["note_list"][0]]["text"]["string"] == "Býval tam."
    assert [o["notes"][n]["text"]["string"] for n in person["note_list"]] == ["TODO: find the death"]
    assert "Snapshot PR" in result.message and result.pr == PR_URL


def test_existing_citation_untouched(env):
    cite, note = copy.deepcopy(env.fake.objects["citations"]["cold"]), copy.deepcopy(env.fake.objects["notes"]["nold"])
    _apply(env)
    assert env.fake.objects["citations"]["cold"] == cite and env.fake.objects["notes"]["nold"] == note
    handles = {c["obj_handle"] for c in env.fake.history[-1]["changes"]}
    assert "cold" not in handles and "nold" not in handles


def test_reused_citation_only_added_to_event_list(env):
    analysis = store.load(env.kb, NAME)
    for p in analysis.proposals:
        if p.id != "p-3":
            p.status = "withdrawn"
    store.save(env.kb, analysis)
    _apply(env)
    changes = env.fake.history[-1]["changes"]
    assert [(c["obj_class"], c["obj_handle"]) for c in changes] == [("Event", "em")]
    assert env.fake.objects["events"]["em"]["citation_list"] == ["cold"]
    assert len(env.fake.objects["citations"]) == 1


def test_apply_refuses_when_reused_citation_deleted(env):
    del env.fake.objects["citations"]["cold"]
    (env.repo / "tree.ged").write_bytes(env.fake.exports.get("ged"))  # main has the deletion
    (env.repo / "tree.gramps").write_bytes(env.fake.exports.get("gramps"))
    git(env.repo, "commit", "-am", "delete citation")
    git(env.repo, "push", "origin", "main")
    with pytest.raises(ToolError, match="Gramps changed since the preview: citation cold.*genea analysis collect I1"):
        _apply(env)
    assert _posts(env.fake) == [] and env.prs == []


def test_apply_stops_when_object_changed(env):
    env.fake.objects["events"]["em"]["change"] = 99
    (env.repo / "tree.ged").write_bytes(env.fake.exports.get("ged"))  # main has the user's edit
    (env.repo / "tree.gramps").write_bytes(env.fake.exports.get("gramps"))
    git(env.repo, "commit", "-am", "edit")
    git(env.repo, "push", "origin", "main")
    with pytest.raises(ToolError, match="Gramps changed since the preview: .*E0002.*genea analysis collect I1"):
        _apply(env)
    assert _posts(env.fake) == [] and env.prs == []
    assert all(p.status != "written" for p in store.load(env.kb, NAME).proposals)


def test_apply_refuses_when_gramps_differs_from_main(env):
    env.fake.objects["people"]["i1"]["note_list"] = ["nold"]  # an edit main does not have
    with pytest.raises(ToolError, match="Nothing was written.*not in main"):
        _apply(env)
    assert _posts(env.fake) == [] and env.prs == []


def test_apply_opens_one_snapshot_pr(env):
    _apply(env)
    assert len(env.prs) == 1
    pr = env.prs[0]
    assert pr[pr.index("--title") + 1] == f"[tree] genea: {NAME} (5 changes)"
    body = pr[pr.index("--body") + 1]
    assert "p-1" in body and "p-5" in body and "p-6" not in body
    assert git(env.repo, "branch", "--show-current").strip() == "main"
    assert all(p.written.pr == PR_URL for p in store.load(env.kb, NAME).proposals if p.status == "written")


def test_withdrawn_proposals_not_written(env):
    _apply(env)
    analysis = store.load(env.kb, NAME)
    assert next(p for p in analysis.proposals if p.id == "p-6").status == "withdrawn"
    texts = [n["text"]["string"] for n in env.fake.objects["notes"].values()]
    assert "withdrawn text" not in texts


def test_dry_run_posts_nothing(env):
    result = _apply(env, dry_run=True)
    assert _posts(env.fake) == [] and env.prs == []
    assert "changes" in result.message


def test_event_already_citing_is_not_recorded(env):
    env.fake.objects["events"]["em"]["citation_list"] = ["cold"]
    (env.repo / "tree.ged").write_bytes(env.fake.exports.get("ged"))
    (env.repo / "tree.gramps").write_bytes(env.fake.exports.get("gramps"))
    git(env.repo, "commit", "-am", "cited")
    git(env.repo, "push", "origin", "main")
    analysis = store.load(env.kb, NAME)
    for p in analysis.proposals:
        if p.id not in ("p-3", "p-5"):
            p.status = "withdrawn"
    store.save(env.kb, analysis)
    _apply(env)
    handles = {c["obj_handle"] for c in env.fake.history[-1]["changes"]}
    assert "em" not in handles
    p3 = next(p for p in store.load(env.kb, NAME).proposals if p.id == "p-3")
    assert p3.written.objects == []
    assert all(o.handle in handles for p in store.load(env.kb, NAME).proposals if p.written
               for o in p.written.objects)


def test_old_scope_without_changes_refused(env):
    scope = _scope()
    scope.changes = {}
    (store.analysis_dir(env.kb, NAME) / "scope.json").write_text(scope.model_dump_json(), encoding="utf-8")
    with pytest.raises(ToolError, match="scope.json is from an older run; run `genea analysis collect I1` again"):
        _apply(env)
    assert _posts(env.fake) == []


def _merge_to_main(env):
    (env.repo / "tree.ged").write_bytes(env.fake.exports.get("ged"))
    (env.repo / "tree.gramps").write_bytes(env.fake.exports.get("gramps"))
    git(env.repo, "commit", "-am", "merge run")
    git(env.repo, "push", "origin", "main")


def _undo(env):
    return undo_collect(env.ctx, NAME, env.fake.transport, env.run)


def test_undo_run_reverts_everything(env):
    before = copy.deepcopy(env.fake.objects)
    _apply(env)
    _merge_to_main(env)
    tid = store.load(env.kb, NAME).transaction
    prs = len(env.prs)
    result = _undo(env)
    assert env.fake.undone == [tid]
    assert env.fake.objects == before
    analysis = store.load(env.kb, NAME)
    assert analysis.transaction is None
    assert [p.status for p in analysis.proposals] == ["active"] * 5 + ["withdrawn"]
    assert all(p.written is None for p in analysis.proposals)
    assert len(env.prs) == prs + 1 and result.pr == PR_URL


def test_undo_before_merge_names_own_pr(env):
    _apply(env)
    with pytest.raises(ToolError, match=re.escape(PR_URL) + ".*not merged"):
        _undo(env)
    assert env.fake.undone == []


def test_undo_run_refuses_foreign_transaction(env):
    _apply(env)
    _merge_to_main(env)
    tid = store.load(env.kb, NAME).transaction
    env.fake.history[tid - 1]["changes"].append(
        {"id": 99, "obj_class": "Person", "obj_handle": "stranger", "trans_type": "update",
         "transaction_id": tid, "kind": None, "old": None, "new": None})
    with pytest.raises(ToolError, match=rf"Transaction {tid} .*is not genea's own.*Nothing was undone"):
        _undo(env)
    assert env.fake.undone == []
    assert store.load(env.kb, NAME).transaction == tid


def test_undo_run_without_transaction_refused(env):
    with pytest.raises(ToolError, match="not written"):
        _undo(env)
    assert env.fake.undone == []


def _hodolany(env, *names):
    for n, name in enumerate(names, 50):
        env.fake.add("places", {"handle": f"ph{n}", "gramps_id": f"P00{n}", "title": name,
                                "name": {"_class": "PlaceName", "value": name}, "profile": {"name": name}})
    _merge_to_main(env)  # the places are in main too
    if len(names) == 1:  # what the preview stored (see resolve_places)
        match = {"handle": "ph50", "title": names[0], "candidates": [], "suffix": True}
    else:
        match = {"handle": None, "title": None, "candidates": [f"{x} (P00{n})" for n, x in enumerate(names, 50)]}
    analysis = store.load(env.kb, NAME)
    for p in analysis.proposals:
        if p.operation == "add_event":
            p.payload["place"] = "Hodolany"
            p.payload["place_match"] = match
    store.save(env.kb, analysis)


def test_apply_uses_existing_place_with_longer_name(env):
    _hodolany(env, "Olomouc - Hodolany")
    before = set(env.fake.objects["places"])
    _apply(env)
    o = env.fake.objects
    assert set(o["places"]) == before  # no duplicate place
    person = o["people"]["i1"]
    assert o["events"][person["event_ref_list"][1]["ref"]]["place"] == "ph50"


def test_apply_refuses_place_matching_several(env):
    _hodolany(env, "Olomouc - Hodolany", "Prostějov - Hodolany")
    with pytest.raises(ToolError, match="several places"):
        _apply(env)
    assert len(env.fake.history) == 0


def test_apply_uses_the_stored_place_not_a_new_lookup(env):
    _hodolany(env, "Olomouc - Hodolany")
    env.fake.add("places", {"handle": "phx", "gramps_id": "P0099", "title": "Hodolany",
                            "name": {"_class": "PlaceName", "value": "Hodolany"}, "profile": {"name": "Hodolany"}})
    _merge_to_main(env)  # an exact match now exists, but the preview showed ph50
    _apply(env)
    o = env.fake.objects
    assert o["events"][o["people"]["i1"]["event_ref_list"][1]["ref"]]["place"] == "ph50"


def test_apply_refuses_when_stored_place_is_gone(env):
    _hodolany(env, "Olomouc - Hodolany")
    del env.fake.objects["places"]["ph50"]
    _merge_to_main(env)
    with pytest.raises(ToolError, match="Gramps changed since the preview"):
        _apply(env)
    assert len(env.fake.history) == 0


def test_transaction_payload_is_raw_gramps(env):
    # gramps-webapi builds `new` straight from raw Gramps JSON and diffs `old` against the stored raw object
    _apply(env)
    payload = env.fake.posted[-1]
    event = next(c["new"] for c in payload if c["_class"] == "Event" and c["type"] == "add")
    person = next(c for c in payload if c["_class"] == "Person")
    assert event["type"] == {"_class": "EventType", "value": 42, "string": ""}  # Residence
    assert person["new"]["event_ref_list"][-1]["role"] == {"_class": "EventRoleType", "value": 1, "string": ""}
    assert person["old"]["event_ref_list"][0]["role"]["_class"] == "EventRoleType"
    assert all(c["new"]["_class"] == c["_class"] for c in payload)
    note = next(c["new"] for c in payload if c["_class"] == "Note")
    assert note["type"] == {"_class": "NoteType", "value": 1, "string": ""}


def test_fake_refuses_simplified_objects(env):
    from genea.gramps.client import open_client
    with open_client(env.kb, GED, env.fake.transport) as client:
        old, _ = client.get("events", "eb")
        bad_new = [{"type": "add", "_class": "Event", "handle": "x1", "old": None,
                    "new": {"_class": "Event", "handle": "x1", "gramps_id": "E9", "type": "Baptism"}}]
        with pytest.raises(Exception, match="500"):
            client.post_transaction(bad_new)
        bad_old = [{"type": "update", "_class": "Event", "handle": "eb", "old": old,
                    "new": {**old, "_class": "Event", "description": "x"}}]
        with pytest.raises(Exception, match="400"):
            client.post_transaction(bad_old)
    assert len(env.fake.history) == 0
