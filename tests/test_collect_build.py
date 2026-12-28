import json

import pytest

from fixtures.fake_gramps import FakeGramps
from genea.analysis.sourcenote import NOTE_FOOTER, note_text
from genea.collect.build import ExistingCitations, build_proposals, normalise_perlite
from genea.collect.reading import ConflictOut, Lead, NewEvent, Proof, Reading
from genea.collect.scope import ScopeEvent, TreeScope
from genea.collect.select import SelectedDoc
from genea.config import Settings
from genea.gramps.client import GrampsClient
from genea.links import CitationLinks

DOC = "Deni/03 documents/1881/1881_01_02-weiss_jan-krst.md"
PERLITE = "https://perlite.ts.net/Deni/03-documents/1881/1881_01_02~weiss_jan~krst"


def links(tmp_path):
    s = Settings(immich_url_remote="https://immich.ts.net", perlite_url_remote="https://perlite.ts.net",
                 immich_path_prefix="/mnt/photos")
    return CitationLinks(s, tmp_path, lookup=lambda p: "id-" + p.rsplit("/", 1)[-1])


def scope(**cites):
    events = [ScopeEvent(key="person:ed", handle="ed", type="Death", date="1950", place="", change=1,
                         citations=cites.get("ed", [])),
              ScopeEvent(key="person:eb", handle="eb", type="Birth", date="2 JAN 1881", place="Brno", change=1,
                         citations=cites.get("eb", [])),
              ScopeEvent(key="family:F1:em", handle="em", type="Marriage", date="1905", place="", change=1,
                         citations=cites.get("em", []))]
    return TreeScope(person={"gramps_id": "I1", "handle": "i1"}, families=["F1"], events=events)


def doc(path=DOC, perlite=PERLITE, images=(("", "Deni/03 documents/1881/a.jpg"),)):
    return SelectedDoc(path, ["child"], [], "Krstný list", list(images), perlite)


def reading(path=DOC, proves=(), new_events=(), conflicts=(), leads=(), todos=()):
    return Reading(doc=path, proves=list(proves), new_events=list(new_events), conflicts=list(conflicts),
                   leads=list(leads), todos=list(todos))


def build(tmp_path, readings, docs=None, existing=None, notes=(), sc=None):
    return build_proposals(sc or scope(), docs or [doc()], readings, existing or ExistingCitations({}),
                           list(notes), links(tmp_path))


def test_proves_become_cite_event_on_that_event(tmp_path):
    [p] = build(tmp_path, [reading(proves=[Proof(key="person:eb", quote="narodil sa")])])
    assert p.operation == "cite_event" and p.author == "claude" and p.rationale == "narodil sa"
    assert p.payload["event_key"] == "person:eb" and p.payload["citation"] == "new"
    assert p.payload["page"] == "Krstný list" and p.payload["doc"] == DOC
    assert p.sources[0].file == DOC


def test_one_citation_shared_by_two_events(tmp_path):
    ps = build(tmp_path, [reading(proves=[Proof(key="family:F1:em", quote="b"), Proof(key="person:eb", quote="a")])])
    assert [p.payload["event_key"] for p in ps] == ["person:eb", "family:F1:em"]  # person events first
    assert ps[0].payload["citation"] == "new" and ps[0].payload["note"]
    assert ps[1].payload["citation"] == f"new:{DOC}" and ps[1].payload["note"] is None


def test_existing_citation_on_event_is_skipped(tmp_path):
    ex = ExistingCitations({normalise_perlite(PERLITE): ("c9", "C0009")})
    assert build(tmp_path, [reading(proves=[Proof(key="person:eb", quote="a")])], existing=ex,
                 sc=scope(eb=["c9"])) == []


def test_existing_citation_elsewhere_is_reused(tmp_path):
    ex = ExistingCitations({normalise_perlite(PERLITE): ("c9", "C0009")})
    [p] = build(tmp_path, [reading(proves=[Proof(key="person:eb", quote="a")])], existing=ex)
    assert p.payload["citation"] == "c9" and p.payload["note"] is None


def test_existing_citation_matched_across_spellings(tmp_path):
    f = FakeGramps()
    f.add("notes", {"handle": "n1", "gramps_id": "N1", "text": {"string": (
        "immich: x\nperlite: HTTPS://Perlite.ts.net/Deni/03 documents/1881/1881_01_02-weiss_jan-krst/")}})
    f.add("notes", {"handle": "n2", "gramps_id": "N2", "text": {"string": "perlite: " + PERLITE}})
    f.add("citations", {"handle": "c7", "gramps_id": "C0007", "note_list": ["n1"]})
    f.add("citations", {"handle": "c3", "gramps_id": "C0003", "note_list": ["n2"]})
    c = GrampsClient("https://gw.test", "me", "pw", tmp_path / "gw.json", f.transport)
    c.login()
    ex = ExistingCitations.from_tree(c)
    assert ex.find(PERLITE) == ("c3", "C0003")  # oldest wins
    assert normalise_perlite("HTTPS://P.net/a/03 documents/x-y/") == "https://p.net/a/03-documents/x-y"


def test_conflict_becomes_todo_and_no_citation(tmp_path):
    ps = build(tmp_path, [reading(proves=[Proof(key="person:eb", quote="a")],
                                  conflicts=[ConflictOut(key="person:eb", field="date", document_value="3 JAN 1881")])])
    assert [p.operation for p in ps] == ["add_note"]
    assert ps[0].payload == {"kind": "todo",
                             "text": note_text(f"Narodenie: v strome 2 JAN 1881, v dokumente 3 JAN 1881 ({DOC})", "todo")}


def test_leads_and_todos_already_in_notes_are_skipped(tmp_path):
    old = note_text(f"Leads:\nAnna Weiss (I5) – krstná matka – {DOC}")
    old_todo = note_text("Chýba otec", "todo")
    ps = build(tmp_path, [reading(leads=[Lead(name="Anna Weiss", id="I5", fact="krstná matka"),
                                         Lead(name="Ján Novák", fact="svedok")],
                                  todos=["Chýba  otec", "Chýba miesto"])], notes=[old, old_todo])
    assert [(p.payload["kind"], p.payload["text"]) for p in ps] == [
        ("note", note_text(f"Leads:\nJán Novák – svedok – {DOC}")), ("todo", note_text("Chýba miesto", "todo"))]


def test_no_proves_no_proposal(tmp_path):
    assert build(tmp_path, [reading()]) == []


def test_note_has_all_page_links_then_perlite(tmp_path):
    d = doc(images=[(" a1", "Deni/x/a1.jpg"), (" a2", "Deni/x/a2.jpg")])
    ps = build(tmp_path, [reading(new_events=[NewEvent(owner="person", tag="RESI", date="1900", place="Brno",
                                                       address="Hlavná 1", note="bydlisko")])], docs=[d])
    [p] = ps
    assert p.operation == "add_event" and p.payload["citation"] == "new"
    assert p.payload["note_links"] == ("immich a1: https://immich.ts.net/photos/id-a1.jpg\n"
                                       "immich a2: https://immich.ts.net/photos/id-a2.jpg\n"
                                       f"perlite: {PERLITE}\n\n{NOTE_FOOTER}")
    assert p.payload["note"] == "bydlisko" and p.payload["owner"] == "person"


def test_second_run_with_first_run_notes_adds_nothing(tmp_path):
    r = reading(leads=[Lead(name="Anna Weiss", id="I5", fact="krstná matka")], todos=["Chýba otec"],
                conflicts=[ConflictOut(key="person:eb", field="place", document_value="Praha")])
    first = build(tmp_path, [r])
    assert all(p.payload["text"].endswith(NOTE_FOOTER) for p in first)
    assert [p.payload["text"].startswith("TODO: ") for p in first] == [False, True, True]
    assert build(tmp_path, [r], notes=[p.payload["text"] for p in first]) == []


def test_oldest_citation_by_number(tmp_path):
    f = FakeGramps()
    f.add("notes", {"handle": "n1", "gramps_id": "N1", "text": {"string": "perlite: " + PERLITE}})
    f.add("citations", {"handle": "c10000", "gramps_id": "C10000", "note_list": ["n1"]})
    f.add("citations", {"handle": "c9999", "gramps_id": "C9999", "note_list": ["n1"]})
    c = GrampsClient("https://gw.test", "me", "pw", tmp_path / "gw.json", f.transport)
    c.login()
    assert ExistingCitations.from_tree(c).find(PERLITE) == ("c9999", "C9999")


def test_resolve_places_records_match(tmp_path):
    from genea.collect.build import resolve_places
    from genea.gramps.resolve import Resolver
    f = FakeGramps()
    f.add("places", {"handle": "ph", "gramps_id": "P1", "title": "Olomouc - Hodolany",
                     "name": {"value": "Olomouc - Hodolany"}, "profile": {"name": "Olomouc - Hodolany"}})
    c = GrampsClient("https://gw.test", "me", "pw", tmp_path / "gw.json", f.transport)
    c.login()
    ps = build(tmp_path, [reading(new_events=[NewEvent(owner="person", tag="BAPM", date="1881", place="Hodolany",
                                                       note="Krst."),
                                              NewEvent(owner="person", tag="RESI", date="1881", place="Brno",
                                                       note="Býval.")])])
    resolve_places(ps, Resolver(c))
    assert ps[0].payload["place_match"] == {"handle": "ph", "title": "Olomouc - Hodolany", "candidates": [],
                                         "suffix": True}
    assert ps[1].payload["place_match"]["handle"] is None


def test_doubts_never_become_proposals(tmp_path):
    from genea.collect.reading import Doubt
    r = reading(todos=["Zistiť dátum úmrtia."])
    r.doubts = [Doubt(page=None, text="Strojový prepis (NOT REVIEWED).")]
    ps = build(tmp_path, [r])
    assert len(ps) == 1 and "Zistiť dátum úmrtia." in ps[0].payload["text"]
    assert all("NOT REVIEWED" not in json.dumps(p.payload, ensure_ascii=False) for p in ps)
