import pytest

from fixtures.fake_gramps import FakeGramps
from genea.gramps.client import GrampsClient
from genea.gramps.dates import to_gramps_date
from genea.gramps.resolve import TAG_TO_GRAMPS, Resolver, _show_date
from genea.ingest.gedcom.mapper import INDIVIDUAL_EVENT_TAGS


@pytest.fixture
def fake():
    f = FakeGramps()
    f.add("places", {"handle": "pl1", "gramps_id": "P0", "profile": {"name": "Brno"}})
    f.add("sources", {"handle": "s1", "gramps_id": "S0", "title": "Matrika Brno"})
    f.add("sources", {"handle": "sg", "gramps_id": "S9", "title": "Genea"})
    f.add("events", {"handle": "e1", "gramps_id": "E1", "type": "Birth", "date": to_gramps_date("1881"),
                     "place": "pl1", "description": ""})
    f.add("people", {"handle": "i1", "gramps_id": "I1", "event_ref_list": [{"ref": "e1"}],
                     "parent_family_list": [], "profile": {"name_given": "Jan", "name_surname": "Weiss",
                                                           "birth": {"date": "1881-00-00"}}})
    f.add("people", {"handle": "i2", "gramps_id": "I2", "event_ref_list": [], "parent_family_list": [],
                     "profile": {"name_given": "Anna", "name_surname": "Weiss", "birth": {}}})
    f.add("families", {"handle": "f1", "gramps_id": "F1", "child_ref_list": [{"ref": "i1"}]})
    return f


@pytest.fixture
def resolver(tmp_path, fake):
    c = GrampsClient("https://gw.test", "me", "pw", tmp_path / "gw.json", fake.transport)
    c.login()
    return Resolver(c)


def test_tag_map_covers_individual_events():
    assert set(INDIVIDUAL_EVENT_TAGS) <= set(TAG_TO_GRAMPS)


def test_unknown_place_is_new_when_creatable(resolver):
    assert resolver.place_handle("Bratislava", creatable=True) is None
    with pytest.raises(ValueError, match="not in Gramps"):
        resolver.place_handle("Bratislava")


def test_ambiguous_place_not_created(resolver, fake):
    fake.add("places", {"handle": "pl2", "gramps_id": "P2", "profile": {"name": "Brno"}})
    with pytest.raises(ValueError, match="not unique"):
        resolver.place_handle("Brno", creatable=True)


def test_place_by_name_or_gramps_id(resolver):
    assert resolver.place_handle("Brno") == "pl1" and resolver.place_handle("P0") == "pl1"
    with pytest.raises(ValueError, match="not in Gramps"):
        resolver.place_handle("P9", creatable=True)  # a Gramps id is never created


def test_document_source(resolver):
    assert resolver.document_source_handle() == "sg"
    assert resolver.source_handle("S0") == "s1"


def test_missing_document_source_is_value_error(tmp_path, fake):
    del fake.objects["sources"]["sg"]
    c = GrampsClient("https://gw.test", "me", "pw", tmp_path / "gw.json", fake.transport)
    c.login()
    with pytest.raises(ValueError, match="source 'Genea' not in Gramps"):
        Resolver(c).document_source_handle()


def test_show_date():
    assert _show_date(to_gramps_date("ABT 12 MAR 1881")) == "ABT 12 MAR 1881"
    assert _show_date(None) == "no date"
