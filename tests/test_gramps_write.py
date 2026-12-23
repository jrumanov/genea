import json

import pytest

from fixtures.fake_gramps import FakeGramps
from genea.analysis.models import Conflict as Disagreement, Proposal, WrittenObject
from genea.links import Cite
from genea.tools.models import SourceRef
from genea.gramps.client import Conflict, GrampsClient, GrampsError
from genea.gramps.dates import to_gramps_date
from genea.gramps.resolve import Resolver
from genea.gramps.write import WriteLog, write_proposal

GED = "tree.ged"


@pytest.fixture
def fake():
    f = FakeGramps()
    f.add("places", {"handle": "pl1", "gramps_id": "P0", "profile": {"name": "Brno"}})
    f.add("sources", {"handle": "s1", "gramps_id": "S0", "title": "Matrika Brno"})
    f.add("sources", {"handle": "sg", "gramps_id": "S9", "title": "Genea"})
    f.add("events", {"handle": "e1", "gramps_id": "E1", "type": "Birth", "date": to_gramps_date("1881"),
                     "place": "pl1", "description": ""})
    f.add("people", {"handle": "i1", "gramps_id": "I1", "event_ref_list": [{"ref": "e1"}],
                     "birth_ref_index": 0, "death_ref_index": -1, "parent_family_list": [], "note_list": [],
                     "citation_list": [], "profile": {"name_given": "Jan", "name_surname": "Weiss"}})
    f.add("people", {"handle": "i2", "gramps_id": "I2", "event_ref_list": [], "birth_ref_index": -1,
                     "death_ref_index": -1, "parent_family_list": [], "note_list": [], "citation_list": [],
                     "profile": {"name_given": "Anna", "name_surname": "Weiss"}})
    f.add("families", {"handle": "f1", "gramps_id": "F1", "child_ref_list": []})
    return f


@pytest.fixture
def client(tmp_path, fake):
    c = GrampsClient("https://gw.test", "me", "pw", tmp_path / "gw.json", fake.transport)
    c.login()
    return c


@pytest.fixture
def log(tmp_path):
    return WriteLog(tmp_path / "writes.jsonl")


def lines(log):
    return [json.loads(x) for x in log.path.read_text(encoding="utf-8").splitlines()]


def proposal(operation, payload, anchor=None, pid="p-1"):
    return Proposal(id=pid, author="claude", operation=operation, payload=payload, anchor=anchor, sources=[],
                    rationale="r", created="2026-11-05")


def write(client, p, log, new_people=None):
    target = Resolver(client).resolve(p, new_people or {})
    return write_proposal(client, target, log)


def update_birth():
    return proposal("update_event", {"person_id": f"{GED}#@I1@", "line": 10, "date": "1883"},
                    anchor={"type": "BIRT", "description": None, "date": "1881", "place": "Brno"})


def add_death():
    return proposal("add_event", {"person_id": f"{GED}#@I2@", "type": "DEAT", "date": "1950", "place": "Brno"})


def link():
    return proposal("link_child", {"family_id": f"{GED}#@F1@", "child_id": f"{GED}#@I2@"})


def writes_since(fake, start):
    return [r for r in fake.requests[start:] if r[0] in ("POST", "PUT", "DELETE") and "/token" not in r[1]
            and "/transactions" not in r[1]]


def test_update_event_writes_and_logs(client, fake, log):
    record = write(client, update_birth(), log)
    assert fake.objects["events"]["e1"]["date"]["dateval"][2] == 1883
    tid = fake.history[-1]["id"]
    assert record.objects == [WrittenObject(kind="events", handle="e1", gramps_id="E1", created=False,
                                            transaction=tid)]
    rows = lines(log)
    assert [(r["method"], r["status"]) for r in rows] == [("PUT", 200)]
    assert rows[0]["proposal_id"] == "p-1" and rows[0]["transaction"] == tid and rows[0]["ts"]


def test_add_event_creates_then_links(client, fake, log):
    start = len(fake.requests)
    record = write(client, add_death(), log)
    assert writes_since(fake, start) == [("POST", "/api/events/"), ("PUT", "/api/people/i2")]
    person = fake.objects["people"]["i2"]
    ref = person["event_ref_list"][0]
    event = fake.objects["events"][ref["ref"]]
    assert event["type"] == "Death" and event["place"] == "pl1"
    assert ref["role"] == "Primary"
    assert person["death_ref_index"] == 0 and person["birth_ref_index"] == -1
    assert [(o.kind, o.created) for o in record.objects] == [("events", True), ("people", False)]


def test_add_person_with_birth(client, fake, log):
    p = proposal("add_person", {"ref": "n1", "given": "Eva", "surname": "Weiss", "sex": "F",
                                "birth_date": "1900", "birth_place": "Brno"})
    record = write(client, p, log)
    handle = record.objects[0].handle
    person = fake.objects["people"][handle]
    assert person["gender"] == 0
    assert person["primary_name"]["first_name"] == "Eva"
    assert person["primary_name"]["surname_list"][0]["surname"] == "Weiss"
    birth = fake.objects["events"][person["event_ref_list"][0]["ref"]]
    assert birth["type"] == "Birth" and birth["date"]["dateval"][2] == 1900
    assert person["birth_ref_index"] == 0
    assert [(o.kind, o.created) for o in record.objects] == [("people", True), ("events", True), ("people", False)]


def test_link_child_sets_both_sides(client, fake, log):
    write(client, link(), log)
    assert fake.objects["families"]["f1"]["child_ref_list"] == [{"_class": "ChildRef", "ref": "i2"}]
    assert fake.objects["people"]["i2"]["parent_family_list"] == ["f1"]


def test_link_child_cites_the_family_once_per_source(client, fake, log):
    p = link()
    p.sources = [SourceRef(file="docs/a.pdf"), SourceRef(file="docs/b.pdf")]
    write(client, p, log)
    cites = fake.objects["families"]["f1"]["citation_list"]
    assert len(cites) == 2
    assert {fake.objects["citations"][h]["source_handle"] for h in cites} == {"sg"}
    assert fake.objects["families"]["f1"]["child_ref_list"] == [{"_class": "ChildRef", "ref": "i2"}]


def test_link_child_citation_is_not_duplicated_on_rerun(client, fake, log):
    p = link()
    p.sources = [SourceRef(file="docs/a.pdf")]
    write(client, p, log)
    fake.objects["families"]["f1"]["child_ref_list"] = []
    fake.objects["people"]["i2"]["parent_family_list"] = []
    write(client, p, log)
    assert len(fake.objects["families"]["f1"]["citation_list"]) == 1


def test_add_note_and_citation(client, fake, log):
    p = proposal("add_note", {"person_id": f"{GED}#@I1@", "text": "hello"})
    p.sources = [SourceRef(file="docs/a.pdf")]
    write(client, p, log)
    note = next(iter(fake.objects["notes"].values()))
    assert note["text"] == {"_class": "StyledText", "string": "hello\n\nGenerated by genea from the knowledge base."}
    assert fake.objects["people"]["i1"]["note_list"] == [note["handle"]]
    write(client, proposal("add_source_citation", {"person_id": f"{GED}#@I1@", "source": "S0", "page": "f. 3",
                                                   "event_type": "BIRT"}, pid="p-2"), log)
    citation = next(c for c in fake.objects["citations"].values() if c["source_handle"] == "s1")
    assert citation["source_handle"] == "s1" and citation["page"] == "f. 3"
    assert fake.objects["events"]["e1"]["citation_list"] == [citation["handle"]]


def test_citation_on_family_event(client, fake, log):
    fake.add("events", {"handle": "em", "gramps_id": "E9", "type": "Marriage", "date": to_gramps_date("1900"),
                        "place": "pl1", "description": "", "citation_list": []})
    fake.objects["families"]["f1"]["event_ref_list"] = [{"ref": "em"}]
    write(client, proposal("add_source_citation", {"family_id": f"{GED}#@F1@", "source": "S0", "page": "s. 2",
                                                   "event_type": "MARR"}), log)
    citation = next(c for c in fake.objects["citations"].values() if c["source_handle"] == "s1")
    assert citation["page"] == "s. 2"
    assert fake.objects["events"]["em"]["citation_list"] == [citation["handle"]]

def test_412_marks_stale_and_cleans_up(client, fake, log):
    fake.fail_on[("PUT", "/api/people/")] = 412
    with pytest.raises(Conflict, match=r"\(cleaned up\)"):
        write(client, add_death(), log)
    assert set(fake.objects["events"]) == {"e1"}
    rows = lines(log)
    assert [(r["method"], r["status"]) for r in rows] == [("POST", 201), ("PUT", 412), ("DELETE", 200)]
    assert rows[0]["handle"] == rows[2]["handle"] and rows[1]["path"] == "/api/people/i2"
    assert fake.objects["people"]["i2"]["event_ref_list"] == []


def test_cleanup_failure_names_orphan(client, fake, log):
    fake.fail_on[("PUT", "/api/people/")] = 500
    fake.fail_on[("DELETE", "/api/events/")] = 500
    with pytest.raises(GrampsError, match="orphan events E"):
        write(client, add_death(), log)


def test_no_note_written_into_gramps(client, fake, log):
    write(client, update_birth(), log)
    write(client, add_death(), log)
    write(client, link(), log)
    assert fake.objects["notes"] == {}


def test_failure_log_has_post_put_delete(client, fake, log):
    fake.fail_on[("PUT", "/api/people/")] = 500
    with pytest.raises(GrampsError, match=r"500.*\(cleaned up\)"):
        write(client, add_death(), log)
    assert [(r["method"], r["path"].split("/")[2], r["status"]) for r in lines(log)] == [
        ("POST", "events", 201), ("PUT", "people", 500), ("DELETE", "events", 200)]


def test_failed_proposal_restores_updated_family(client, fake, log):
    fake.fail_on[("PUT", "/api/people/")] = 500  # the child's PUT, after the family PUT went through
    with pytest.raises(GrampsError, match=r"500.*\(cleaned up\)"):
        write(client, link(), log)
    assert fake.objects["families"]["f1"]["child_ref_list"] == []
    assert [(r["method"], r["path"].split("/")[2]) for r in lines(log)][-1] == ("PUT", "families")


def _failing_restore(fake, log):
    import httpx

    puts = []

    def handler(request):
        if request.method == "PUT" and request.url.path == "/api/families/f1":
            puts.append(1)
            if len(puts) == 2:  # the first PUT is the write, the second the restore
                return httpx.Response(500, json={"error": {"message": "boom"}})
        return fake._handle(request)

    c = GrampsClient("https://gw.test", "me", "pw", log.path.parent / "gw3.json", httpx.MockTransport(handler))
    c.login()
    return c


def test_restore_failure_named(client, fake, log):
    fake.fail_on[("PUT", "/api/people/")] = 500
    with pytest.raises(GrampsError, match=r"family F1 could not be restored; check it in Gramps") as exc:
        write(_failing_restore(fake, log), link(), log)
    assert "cleaned up" not in str(exc.value)
    assert fake.objects["families"]["f1"]["child_ref_list"] == [{"_class": "ChildRef", "ref": "i2"}]


def test_add_person_update_fails_deletes_both_newest_first(client, fake, log):
    p = proposal("add_person", {"given": "Eva", "surname": "Weiss", "birth_date": "1900"})
    fake.fail_on[("PUT", "/api/people/")] = 500
    with pytest.raises(GrampsError, match=r"\(cleaned up\)$"):
        write(client, p, log)
    assert [(r["method"], r["path"].split("/")[2]) for r in lines(log)] == [
        ("POST", "people"), ("POST", "events"), ("PUT", "people"), ("DELETE", "events"), ("DELETE", "people")]
    assert set(fake.objects["people"]) == {"i1", "i2"} and set(fake.objects["events"]) == {"e1"}


def test_add_person_without_birth(client, fake, log):
    record = write(client, proposal("add_person", {"given": "Eva", "surname": "Weiss"}), log)
    assert [(o.kind, o.created) for o in record.objects] == [("people", True)]
    person = fake.objects["people"][record.objects[0].handle]
    assert person["gender"] == 2 and not person.get("event_ref_list")
    assert set(fake.objects["events"]) == {"e1"}


def test_get_after_post_fails_object_cleaned_up(client, fake, log):
    fake.fail_on[("GET", "/api/events/")] = 500  # the gramps_id read right after the POST
    fake.fail_on[("PUT", "/api/people/")] = 500
    with pytest.raises(GrampsError, match=r"\(cleaned up\)"):
        write(client, add_death(), log)
    assert set(fake.objects["events"]) == {"e1"}
    assert lines(log)[0]["method"] == "POST" and lines(log)[0]["handle"]


def test_orphan_named_by_handle_when_gramps_id_unknown(client, fake, log):
    fake.fail_on[("GET", "/api/events/")] = 500
    fake.fail_on[("PUT", "/api/people/")] = 500
    fake.fail_on[("DELETE", "/api/events/")] = 500
    with pytest.raises(GrampsError, match=r"orphan events [0-9a-f]{32}"):
        write(client, add_death(), log)


def test_transaction_lookup_fails_after_put(client, fake, log):
    fake.fail_on[("GET", "/api/transactions/history/objects/Event/")] = 500
    record = write(client, update_birth(), log)
    assert fake.objects["events"]["e1"]["date"]["dateval"][2] == 1883
    assert record.objects[0].transaction == 0
    assert [(r["method"], r["transaction"]) for r in lines(log)] == [("PUT", None)]


def test_non_json_2xx_body_cleans_up_and_names_error(client, fake, log):
    fake.html_on.add(("PUT", "/api/people/"))  # the PUT is answered 200 with an HTML page
    with pytest.raises(GrampsError, match=r"not JSON.*\(cleaned up\)"):
        write(client, add_death(), log)
    assert set(fake.objects["events"]) == {"e1"}


def test_post_response_without_object_is_grampserror(client, fake, log):
    fake.empty_post_response = True
    with pytest.raises(GrampsError, match="StopIteration"):
        write(client, add_death(), log)


def test_non_gramps_error_after_put_names_updated_object(client, fake, log):
    import httpx

    def handler(request):
        if request.method == "GET" and request.url.path == "/api/people/i2" and ("PUT", "/api/families/f1") in fake.requests:
            raise RuntimeError("boom")
        return fake._handle(request)

    c = GrampsClient("https://gw.test", "me", "pw", log.path.parent / "gw2.json", httpx.MockTransport(handler))
    c.login()
    with pytest.raises(GrampsError, match=r"RuntimeError: boom.*\(cleaned up\)"):
        write(c, link(), log)
    assert fake.objects["families"]["f1"]["child_ref_list"] == []


def test_keyboard_interrupt_is_not_swallowed(client, fake, log, monkeypatch):
    monkeypatch.setattr(client, "update", lambda *a: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        write(client, add_death(), log)


def test_write_event_with_note(client, fake, log):
    p = proposal("add_event", {"person_id": f"{GED}#@I2@", "type": "DEAT", "date": "1950", "note": "Zomrela v Brne."})
    p.sources = [SourceRef(file="docs/matrika.pdf", page=3)]
    write(client, p, log)
    [note] = fake.objects["notes"].values()
    assert note["text"]["string"] == "Zomrela v Brne.\n\nGenerated by genea from the knowledge base."
    [event] = [e for e in fake.objects["events"].values() if e["handle"] != "e1"]
    assert event["note_list"] == [note["handle"]]


def test_write_family_marriage_and_note(client, fake, log):
    marriage = proposal("add_event", {"family_id": f"{GED}#@F1@", "type": "MARR", "date": "1900"})
    write(client, marriage, log)
    write(client, proposal("add_note", {"family_id": f"{GED}#@F1@", "text": "Rodina"}, pid="p-2"), log)
    family = fake.objects["families"]["f1"]
    [ref] = family["event_ref_list"]
    assert fake.objects["events"][ref["ref"]]["type"] == "Marriage"
    assert ref["role"] == "Family" and len(family["note_list"]) == 1


def resi(address, pid="p-1"):
    return proposal("add_event", {"person_id": f"{GED}#@I2@", "type": "RESI", "address": address,
                                  "place": "Nitra"}, pid=pid)


def test_write_resi_new_place(client, fake, log):
    start = len(fake.requests)
    write(client, resi("Hlavná 5, Nitra"), log)
    assert writes_since(fake, start) == [("POST", "/api/places/"), ("POST", "/api/events/"),
                                         ("PUT", "/api/people/i2")]
    [place] = [pl for pl in fake.objects["places"].values() if pl["handle"] != "pl1"]
    assert place["title"] == "Nitra" and place["name"] == {"_class": "PlaceName", "value": "Nitra"}
    [event] = [e for e in fake.objects["events"].values() if e["handle"] != "e1"]
    assert event["place"] == place["handle"] and event["description"] == "Adresa: Hlavná 5, Nitra"


def test_failed_resi_deletes_the_new_place(client, fake, log):
    fake.fail_on[("PUT", "/api/people/")] = 500
    with pytest.raises(GrampsError, match=r"\(cleaned up\)"):
        write(client, resi("Hlavná 5, Nitra"), log)
    assert set(fake.objects["places"]) == {"pl1"}


def conflicting_birth(decision):
    p = proposal("add_event", {"person_id": f"{GED}#@I1@", "type": "BIRT", "date": "1883", "place": "Brno"},
                 anchor={"type": "BIRT", "description": None, "date": "1881", "place": "Brno"})
    p.conflict = Disagreement(line=10, existing="BIRT 1881 in Brno", decision=decision)
    p.sources = [SourceRef(file="docs/a.pdf", page=2)]
    return p


def test_write_replace_marks_old(client, fake, log):
    write(client, conflicting_birth("replace"), log)
    old = fake.objects["events"]["e1"]
    assert old["date"] == to_gramps_date("1881") and len(old["note_list"]) == 1
    note = fake.objects["notes"][old["note_list"][0]]
    assert note["text"]["string"] == ("Nahradené: BIRT 1883 in Brno.\n\n"
                                      "Generated by genea from the knowledge base.")
    assert len(fake.objects["people"]["i1"]["event_ref_list"]) == 2


def test_write_both_leaves_old_alone(client, fake, log):
    write(client, conflicting_birth("both"), log)
    assert "note_list" not in fake.objects["events"]["e1"] and fake.objects["notes"] == {}
    assert len(fake.objects["people"]["i1"]["event_ref_list"]) == 2


def test_failed_replace_restores_old_event(client, fake, log):
    fake.fail_on[("PUT", "/api/events/")] = 500
    with pytest.raises(GrampsError, match=r"\(cleaned up\)"):
        write(client, conflicting_birth("replace"), log)
    assert "note_list" not in fake.objects["events"]["e1"]
    assert fake.objects["people"]["i1"]["event_ref_list"] == [{"ref": "e1"}]
    assert fake.objects["notes"] == {}


FOOT = "Generated by genea from the knowledge base."


def note_prop(payload, sources=(), pid="p-1"):
    p = proposal("add_note", {"person_id": f"{GED}#@I1@", **payload}, pid=pid)
    p.sources = list(sources)
    return p


def test_add_note_general_ends_with_footer_and_has_no_source_line(client, fake, log):
    write(client, note_prop({"text": "hello"}, [SourceRef(file="docs/a.pdf")]), log)
    [note] = fake.objects["notes"].values()
    assert note["text"]["string"] == f"hello\n\n{FOOT}" and "Source:" not in note["text"]["string"]


def test_add_note_todo_prefix(client, fake, log):
    write(client, note_prop({"text": "hello", "kind": "todo"}), log)
    [note] = fake.objects["notes"].values()
    assert note["text"]["string"] == f"TODO: hello\n\n{FOOT}"


def test_add_note_without_kind_is_general(client, fake, log):
    write(client, note_prop({"text": "hello", "kind": "note"}), log)
    [note] = fake.objects["notes"].values()
    assert note["text"]["string"] == f"hello\n\n{FOOT}"


def citations(fake, obj):
    return [fake.objects["citations"][h] for h in obj.get("citation_list") or []]


def test_add_event_creates_citation_with_page(client, fake, log):
    p = proposal("add_event", {"person_id": f"{GED}#@I2@", "type": "DEAT", "date": "1950"})
    p.sources = [SourceRef(file="docs/zapis.txt")]
    write(client, p, log)
    [event] = [e for e in fake.objects["events"].values() if e["handle"] != "e1"]
    [c] = citations(fake, event)
    assert c["source_handle"] == "sg" and c["page"] == "docs/zapis.txt"


def test_two_sources_make_two_citations(client, fake, log):
    p = proposal("add_event", {"person_id": f"{GED}#@I2@", "type": "DEAT", "date": "1950"})
    p.sources = [SourceRef(file="docs/a.txt"), SourceRef(file="docs/b.pdf", page=2)]
    write(client, p, log)
    [event] = [e for e in fake.objects["events"].values() if e["handle"] != "e1"]
    assert [c["page"] for c in citations(fake, event)] == ["docs/a.txt", "docs/b.pdf p.2"]


def test_existing_citation_is_not_added_twice(client, fake, log):
    fake.add("citations", {"handle": "c1", "gramps_id": "C1", "source_handle": "sg", "page": "docs/a.pdf"})
    fake.objects["people"]["i1"]["citation_list"] = ["c1"]
    write(client, note_prop({"text": "hello"}, [SourceRef(file="docs/a.pdf"), SourceRef(file="docs/b.pdf")]), log)
    pages = [c["page"] for c in citations(fake, fake.objects["people"]["i1"])]
    assert pages == ["docs/a.pdf", "docs/b.pdf"]


def test_update_event_gets_citation(client, fake, log):
    p = update_birth()
    p.sources = [SourceRef(file="docs/a.pdf", page=1)]
    write(client, p, log)
    [c] = citations(fake, fake.objects["events"]["e1"])
    assert c["source_handle"] == "sg" and c["page"] == "docs/a.pdf p.1"


def test_add_person_gets_citation(client, fake, log):
    p = proposal("add_person", {"given": "Eva", "surname": "Novak"})
    p.sources = [SourceRef(file="docs/a.pdf")]
    write(client, p, log)
    [person] = [x for x in fake.objects["people"].values() if x["handle"] not in ("i1", "i2")]
    assert [c["page"] for c in citations(fake, person)] == ["docs/a.pdf"]


def test_replaced_event_note_has_no_proposal_id(client, fake, log):
    write(client, conflicting_birth("replace"), log)
    text = fake.objects["notes"][fake.objects["events"]["e1"]["note_list"][0]]["text"]["string"]
    assert "p-1" not in text and "Source:" not in text


def test_owner_put_failure_leaves_no_orphan_citation(client, fake, log):
    fake.fail_on[("PUT", "/api/people/")] = 412
    with pytest.raises(Conflict, match=r"\(cleaned up\)"):
        write(client, note_prop({"text": "hello"}, [SourceRef(file="docs/a.pdf")]), log)
    assert fake.objects["citations"] == {} and fake.objects["notes"] == {}
    assert fake.objects["people"]["i1"]["note_list"] == []


class _Links:
    def cite(self, ref):
        return Cite(f"Title of {ref.file}", f"perlite: https://p/{ref.file}")


def _link_with(client, p, log, links):
    target = Resolver(client).resolve(p, {})
    return write_proposal(client, target, log, links=links)


def test_citation_has_the_title_as_page_and_the_links_in_a_note(client, fake, log):
    p = link()
    p.sources = [SourceRef(file="docs/a.md")]
    _link_with(client, p, log, _Links())
    [c] = fake.objects["citations"].values()
    assert c["page"] == "Title of docs/a.md"
    [note] = c["note_list"]
    assert fake.objects["notes"][note]["text"]["string"] == "perlite: https://p/docs/a.md"


def test_plain_citation_from_an_earlier_run_is_not_cited_again(client, fake, log):
    p = link()
    p.sources = [SourceRef(file="docs/a.md")]
    write(client, p, log)  # an earlier run, before links existed
    fake.objects["families"]["f1"]["child_ref_list"] = []
    fake.objects["people"]["i2"]["parent_family_list"] = []
    _link_with(client, p, log, _Links())
    assert len(fake.objects["families"]["f1"]["citation_list"]) == 1


def test_citation_with_the_same_links_in_its_note_is_not_cited_again(client, fake, log):
    p = link()
    p.sources = [SourceRef(file="docs/a.md")]
    _link_with(client, p, log, _Links())
    fake.objects["families"]["f1"]["child_ref_list"] = []
    fake.objects["people"]["i2"]["parent_family_list"] = []
    _link_with(client, p, log, _Links())
    assert len(fake.objects["families"]["f1"]["citation_list"]) == 1
    assert len(fake.objects["notes"]) == 1


def test_genea_citation_goes_on_the_dated_event_with_the_document_as_page(client, fake, log):
    for handle, gid, date in (("r1", "E20", "1900"), ("r2", "E21", "1950")):
        fake.add("events", {"handle": handle, "gramps_id": gid, "type": "Residence", "date": to_gramps_date(date),
                            "place": "pl1", "description": "", "citation_list": []})
    fake.objects["people"]["i2"]["event_ref_list"] = [{"ref": "r1"}, {"ref": "r2"}]
    p = proposal("add_source_citation", {"person_id": f"{GED}#@I2@", "source": "Genea", "event_type": "RESI",
                                         "date": "1950"})
    p.sources = [SourceRef(file="docs/a.md")]
    write(client, p, log)
    assert fake.objects["events"]["r1"]["citation_list"] == []
    [handle] = fake.objects["events"]["r2"]["citation_list"]
    assert fake.objects["citations"][handle]["page"] == "docs/a.md"
    assert fake.objects["citations"][handle]["source_handle"] == "sg"


def test_a_document_cited_on_two_objects_shares_one_citation_and_note(client, fake, log):
    first = link()
    first.sources = [SourceRef(file="docs/a.md")]
    _link_with(client, first, log, _Links())  # cites docs/a.md on the family
    second = update_birth()
    second.id = "p-2"
    second.sources = [SourceRef(file="docs/a.md")]
    _link_with(client, second, log, _Links())  # the same document on the birth event
    [handle] = fake.objects["citations"]
    assert fake.objects["families"]["f1"]["citation_list"] == [handle]
    assert fake.objects["events"]["e1"]["citation_list"] == [handle]
    assert len(fake.objects["notes"]) == 1


def test_a_different_document_still_gets_its_own_citation(client, fake, log):
    first = link()
    first.sources = [SourceRef(file="docs/a.md")]
    _link_with(client, first, log, _Links())
    second = update_birth()
    second.id = "p-2"
    second.sources = [SourceRef(file="docs/b.md")]
    _link_with(client, second, log, _Links())
    assert len(fake.objects["citations"]) == 2 and len(fake.objects["notes"]) == 2
