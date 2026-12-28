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


def _places(fake, *names):
    for n, name in enumerate(names, 10):
        fake.add("places", {"handle": f"pp{n}", "gramps_id": f"P{n}", "title": name,
                            "name": {"_class": "PlaceName", "value": name}, "profile": {"name": name}})


def test_place_part_of_a_longer_name_matches(resolver, fake):
    _places(fake, "Olomouc - Hodolany", "Košice - Staré Mesto")
    m = resolver.match_place("Hodolany")
    assert m.handle == "pp10" and m.title == "Olomouc - Hodolany" and not m.new and m.suffix
    assert resolver.match_place("STARE MESTO").handle == "pp11"  # case and accents ignored
    assert resolver.place_handle("Hodolany", creatable=True) == "pp10"


def test_parent_name_never_matches_a_child_place(resolver, fake):
    _places(fake, "Olomouc - Hodolany")
    assert resolver.match_place("Olomouc").new
    assert resolver.match_place("olomouc - hodolany").handle == "pp10"


def test_exact_match_ignores_case_and_accents(resolver, fake):
    _places(fake, "Košice")
    m = resolver.match_place("KOSICE")
    assert m.handle == "pp10" and not m.suffix


def test_exact_place_name_wins_over_a_longer_one(resolver, fake):
    _places(fake, "Brno - Židenice")
    assert resolver.match_place("Brno").handle == "pl1"


def test_several_longer_names_are_candidates_not_a_guess(resolver, fake):
    _places(fake, "Olomouc - Hodolany", "Prostějov - Hodolany")
    m = resolver.match_place("Hodolany")
    assert m.handle is None and not m.new and len(m.candidates) == 2
    with pytest.raises(ValueError, match="not unique"):
        resolver.place_handle("Hodolany", creatable=True)


def test_no_match_is_a_new_place(resolver, fake):
    _places(fake, "Olomouc - Hodolanyx")
    assert resolver.match_place("Hodolany").new


def test_places_found_by_profile_name_on_a_real_server(resolver):
    # Gramps Web sends the profile only when asked (profile=self), even if `keys` names it
    assert resolver.match_place("Brno").handle == "pl1"
