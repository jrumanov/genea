import gzip

import pytest
from fixtures.fake_gramps import FakeGramps
from fixtures.gramps_xml import to_gramps_xml

from genea.collect.build import ExistingCitations
from genea.collect.scope import date_text, read_scope
from genea.gramps.client import GrampsClient, GrampsError
from genea.gramps.dates import to_gramps_date
from genea.gramps.local import LocalTree
from genea.gramps.resolve import Resolver
from genea.kb import init_kb
from genea.tools.base import ToolError


def _fake() -> FakeGramps:
    f = FakeGramps()
    f.add("places", {"handle": "pl1", "gramps_id": "P0", "title": "Brno", "profile": {"name": "Brno"}})
    f.add("sources", {"handle": "s1", "gramps_id": "S0001", "title": "Genea"})
    f.add("notes", {"handle": "n1", "gramps_id": "N0001",
                    "text": {"string": "immich: https://i.test/photos/1\nperlite: https://p.test/a.md"}})
    f.add("notes", {"handle": "n2", "gramps_id": "N0002", "text": {"string": "Person note & more"}})
    f.add("citations", {"handle": "c1", "gramps_id": "C0001", "source_handle": "s1", "page": "Krst",
                        "note_list": ["n1"]})
    f.add("events", {"handle": "eb", "gramps_id": "E1", "type": "Birth", "date": to_gramps_date("1881"),
                     "place": "pl1", "change": 5, "citation_list": ["c1"]})
    f.add("events", {"handle": "em", "gramps_id": "E2", "type": "Marriage", "date": to_gramps_date("1905"),
                     "place": "", "change": 6, "citation_list": []})
    f.add("events", {"handle": "ep", "gramps_id": "E3", "type": "Marriage", "date": to_gramps_date("1850"),
                     "place": "", "change": 7, "citation_list": []})
    f.add("families", {"handle": "f1", "gramps_id": "F0001", "change": 20,
                       "event_ref_list": [{"ref": "em", "role": "Family"}]})
    f.add("families", {"handle": "f2", "gramps_id": "F0002", "event_ref_list": [{"ref": "ep", "role": "Family"}]})
    f.add("people", {"handle": "i1", "gramps_id": "I1", "change": 10, "event_ref_list": [{"ref": "eb"}],
                     "family_list": ["f1"], "parent_family_list": ["f2"], "note_list": ["n2"],
                     "profile": {"name_given": "Jan", "name_surname": "Weiss", "birth": {"date": "1881"},
                                 "death": {"date": ""}}})
    return f


@pytest.fixture
def fake_and_client(tmp_path):
    f = _fake()
    c = GrampsClient("https://gw.test", "me", "pw", tmp_path / "gw.json", f.transport)
    c.login()
    return f, c


def _local(f: FakeGramps, gz: bool = True) -> LocalTree:
    return LocalTree.from_bytes(to_gramps_xml(f.objects, gz=gz), "t.gramps")


def test_scope_same_as_gramps_web(fake_and_client):
    f, client = fake_and_client
    assert read_scope(_local(f), "I1") == read_scope(client, "I1")


def test_plain_xml_loads():
    tree = _local(_fake(), gz=False)
    person, etag = tree.get("people", "i1")
    assert person["gramps_id"] == "I1" and etag == ""


def test_file_name_kept():
    assert _local(_fake()).file_name == "t.gramps"


def test_handle_prefix_stripped_once():
    f = _fake()
    f.add("events", {"handle": "09620456-b433-44c7", "gramps_id": "E9", "type": "Residence", "change": 1})
    ev, _ = _local(f).get("events", "09620456-b433-44c7")
    assert ev["handle"] == "09620456-b433-44c7" and ev["type"] == {"string": "Residence"}


@pytest.mark.parametrize("date, text", [
    (to_gramps_date("1 SEP 1895"), "1 SEP 1895"),
    (to_gramps_date("BEF 1895"), "BEF 1895"),
    (to_gramps_date("AFT SEP 1895"), "AFT SEP 1895"),
    (to_gramps_date("ABT 1895"), "ABT 1895"),
    (to_gramps_date("EST 1881"), "EST 1881"),
    (to_gramps_date("CAL 1881"), "CAL 1881"),
    (to_gramps_date("BET 1880 AND 1890"), "BET 1880 AND 1890"),
    (to_gramps_date("FROM 1880 TO 1890"), "FROM 1880 TO 1890"),
    (to_gramps_date("@#DJULIAN@ 1 JAN 1700"), "@#DJULIAN@ 1 JAN 1700"),
    ({"modifier": 6, "text": "okolo vojny", "dateval": [0, 0, 0, False]}, ""),
    (None, ""),
])
def test_dates(date, text):
    f = _fake()
    f.add("events", {"handle": "ex", "gramps_id": "E8", "type": "Birth", "date": date, "change": 1})
    ev, _ = _local(f).get("events", "ex")
    assert date_text(ev["date"]) == text


def test_enclosed_place_profile_name():
    f = _fake()
    f.add("places", {"handle": "cz", "gramps_id": "P1", "title": "", "name": {"value": "Česko"}})
    f.add("places", {"handle": "ol", "gramps_id": "P2", "title": "", "name": {"value": "Olomouc"},
                     "enclosed_by": ["cz"]})
    f.add("places", {"handle": "ho", "gramps_id": "P3", "title": "", "name": {"value": "Hodolany"},
                     "enclosed_by": ["ol"]})
    place, _ = _local(f).get("places", "ho", profile=True)
    assert place["profile"]["name"] == "Hodolany, Olomouc, Česko"
    assert place["name"]["value"] == "Hodolany"


def test_missing_place_gives_empty():
    f = _fake()
    f.objects["events"]["eb"]["place"] = "gone"
    assert read_scope(_local(f), "I1").events[0].place == ""


def test_unknown_handle_raises_gramps_error():
    with pytest.raises(GrampsError):
        _local(_fake()).get("events", "nope")


def test_find_by_gramps_id():
    tree = _local(_fake())
    assert tree.find_by_gramps_id("people", "I1")["handle"] == "i1"
    assert tree.find_by_gramps_id("people", "I404") is None


def test_note_text_and_person_notes():
    tree = _local(_fake())
    person, _ = tree.get("people", "i1")
    note, _ = tree.get("notes", person["note_list"][0])
    assert note["text"]["string"] == "Person note & more"


def test_existing_citations_and_resolver_run_on_local():
    tree = _local(_fake())
    assert ExistingCitations.from_tree(tree).find("https://p.test/a.md") == ("c1", "C0001")
    assert Resolver(tree).match_place("Brno").handle == "pl1"
    assert Resolver(tree).document_source_handle() == "s1"


def test_open_reads_gramps_next_to_ged(tmp_path):
    kb = init_kb(tmp_path / "kb")
    (kb.root / "fam").mkdir()
    (kb.root / "fam" / "latest_x.gramps").write_bytes(to_gramps_xml(_fake().objects))
    tree = LocalTree.open(kb, "fam/latest_x.ged")
    assert tree.file_name == "latest_x.gramps" and tree.find_by_gramps_id("people", "I1")


def test_open_missing_file(tmp_path):
    kb = init_kb(tmp_path / "kb")
    with pytest.raises(ToolError) as exc:
        LocalTree.open(kb, "fam/latest_x.ged")
    assert "latest_x.gramps" in str(exc.value) and "genea snapshot fam/latest_x.ged" in str(exc.value)


def test_writer_output_is_gzip():
    assert gzip.decompress(to_gramps_xml(_fake().objects)).startswith(b"<?xml")
