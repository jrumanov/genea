import pytest

from fixtures.fake_gramps import FakeGramps
from genea.collect.scope import read_scope
from genea.gramps.client import GrampsClient
from genea.gramps.dates import to_gramps_date


@pytest.fixture
def client(tmp_path):
    f = FakeGramps()
    f.add("places", {"handle": "pl1", "gramps_id": "P0", "profile": {"name": "Brno"}})
    f.add("events", {"handle": "eb", "gramps_id": "E1", "type": "Birth", "date": to_gramps_date("1881"),
                     "place": "pl1", "change": 5, "citation_list": ["c1"]})
    f.add("events", {"handle": "em", "gramps_id": "E2", "type": "Marriage", "date": to_gramps_date("1905"),
                     "place": "", "change": 6, "citation_list": []})
    f.add("events", {"handle": "ep", "gramps_id": "E3", "type": "Marriage", "date": to_gramps_date("1850"),
                     "place": "", "change": 7, "citation_list": []})
    f.add("families", {"handle": "f1", "gramps_id": "F0001", "event_ref_list": [{"ref": "em"}]})
    f.add("families", {"handle": "f2", "gramps_id": "F0002", "event_ref_list": [{"ref": "ep"}]})
    f.add("people", {"handle": "i1", "gramps_id": "I1", "event_ref_list": [{"ref": "eb"}],
                     "family_list": ["f1"], "parent_family_list": ["f2"],
                     "profile": {"name_given": "Jan", "name_surname": "Weiss"}})
    c = GrampsClient("https://gw.test", "me", "pw", tmp_path / "gw.json", f.transport)
    c.login()
    return c


def test_scope_has_spouse_family_events_only(client):
    scope = read_scope(client, "I1")
    assert scope.families == ["F0001"]
    assert [e.key for e in scope.events] == ["person:eb", "family:F0001:em"]
    assert scope.events[0].place == "Brno" and scope.events[0].citations == ["c1"]
    assert scope.person["gramps_id"] == "I1"


def test_dict_type_and_date_qualifiers():
    from genea.collect.scope import date_text
    assert date_text({**to_gramps_date("EST 1881"), "calendar": 0}) == "EST 1881"
    assert date_text(to_gramps_date("CAL 1881")) == "CAL 1881"
    assert date_text(to_gramps_date("ABT 1 JAN 1881")) == "ABT 1 JAN 1881"
    assert date_text(to_gramps_date("@#DJULIAN@ 1 JAN 1700")) == "@#DJULIAN@ 1 JAN 1700"
    assert date_text(None) == ""


def test_scope_reads_dict_event_type(client):
    from fixtures.fake_gramps import FakeGramps  # noqa: F401
    c = client
    ev, _ = c.get("events", "eb")
    c.update("events", "eb", {**ev, "type": {"_class": "EventType", "string": "Birth"}}, c.get("events", "eb")[1])
    assert read_scope(c, "I1").events[0].type == "Birth"


def test_scope_person_header_from_profile(client):
    # the fake, like Gramps Web, leaves the profile out unless profile=self is asked for
    person = read_scope(client, "I1").person
    assert person["name"] == "Jan Weiss"


def test_fake_leaves_profile_out_unless_asked(client):
    assert "profile" not in client.get("people", "i1")[0]
    assert client.get("people", "i1", profile=True)[0]["profile"]["name_given"] == "Jan"
