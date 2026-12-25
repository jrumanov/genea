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
