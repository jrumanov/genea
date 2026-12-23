import pytest

from fixtures.fake_gramps import FakeGramps
from genea.analysis.models import Conflict, Proposal
from genea.analysis.preview import EventBlock, Group, Item, plan_preview, render_preview
from genea.analysis.sourcenote import note_text
from genea.gramps.client import GrampsClient
from genea.gramps.dates import to_gramps_date
from genea.gramps.resolve import Resolver
from genea.links import Cite
from genea.tools.models import SourceRef

GED = "tree.ged"
I1 = f"{GED}#@I1@"
DOC = SourceRef(file="docs/matrika.md")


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


def proposal(operation, payload, anchor=None, pid="p-1", sources=(DOC,), conflict=None):
    return Proposal(id=pid, author="claude", operation=operation, payload=payload, anchor=anchor, sources=list(sources),
                    rationale="r", created="2026-12-23", conflict=conflict)


def one_group(resolver, *proposals, links=None):
    groups = plan_preview(resolver, list(proposals), links)
    assert len(groups) == 1
    return groups[0]


def test_citation_with_event_type_sits_under_the_existing_event(resolver):
    p = proposal("add_source_citation", {"person_id": I1, "source": "Genea", "event_type": "BIRT", "date": "1881"})
    g = one_group(resolver, p)
    assert (g.kind, g.gramps_id, g.own) == ("PERSON", "I1", [])
    (block,) = g.events
    assert block.existing is True
    (item,) = block.items
    assert (item.kind, item.on, item.text) == ("citation", "EVENT BIRT", "Genea: docs/matrika.md")


def test_new_event_carries_its_own_citation_and_note(resolver):
    p = proposal("add_event", {"person_id": I1, "type": "CENS", "date": "1930", "place": "Brno", "note": "x"})
    (block,) = one_group(resolver, p).events
    assert block.existing is False
    assert [i.kind for i in block.items] == ["event", "note", "citation"]
    assert {i.on for i in block.items} == {"EVENT CENS"}


def test_note_sits_on_person_and_its_citation_is_marked_from_note(resolver):
    g = one_group(resolver, proposal("add_note", {"person_id": I1, "text": "t"}))
    assert [(i.kind, i.on) for i in g.own] == [("note", "PERSON"), ("citation", "PERSON (from note)")]


def test_note_is_shown_as_stored(resolver):
    g = one_group(resolver, proposal("add_note", {"person_id": I1, "text": "t", "kind": "todo"}))
    assert g.own[0].text == note_text("t", "todo")
    assert g.own[0].text.startswith("TODO: t")


def test_genea_citation_is_followed_by_its_link_note(resolver):
    class Links:
        def cite(self, ref):
            return Cite("Matrika Brno 1881", "http://perlite.home/a\nhttp://immich.home/b")

    p = proposal("add_source_citation", {"person_id": I1, "source": "Genea", "event_type": "BIRT"})
    (block,) = one_group(resolver, p, links=Links()).events
    first, second = block.items
    assert first.text == "Genea: Matrika Brno 1881"
    assert (second.kind, second.on, second.text) == ("note", "CITATION", "http://perlite.home/a\nhttp://immich.home/b")
    (plain,) = one_group(resolver, p).events[0].items
    assert plain.on == "EVENT BIRT"


def test_new_place_gets_its_own_row(resolver):
    p = proposal("add_event", {"person_id": I1, "type": "CENS", "date": "1930", "place": "Nitra"})
    (block,) = one_group(resolver, p).events
    (place,) = [i for i in block.items if i.kind == "place"]
    assert (place.on, place.text, place.flags) == ("EVENT CENS", "Nitra (new, will be created in Gramps)", [])


def test_new_place_similar_to_existing_is_flagged(resolver, fake):
    fake.add("places", {"handle": "pl5", "gramps_id": "P5", "profile": {"name": "Trenčín"}})
    p = proposal("add_event", {"person_id": I1, "type": "CENS", "date": "1930", "place": "Trencin"})
    (block,) = one_group(resolver, p).events
    (place,) = [i for i in block.items if i.kind == "place"]
    assert place.flags[0].startswith("similar place exists:") and "Trenčín (P5)" in place.flags[0]


def test_existing_place_is_labelled_with_its_id(resolver):
    p = proposal("add_event", {"person_id": I1, "type": "CENS", "date": "1930", "place": "Brno"})
    (block,) = one_group(resolver, p).events
    assert "Brno (P0)" in block.items[0].text
    assert all(i.kind != "place" for i in block.items)


def test_ambiguous_place_is_flagged_as_will_fail(resolver, fake):
    fake.add("places", {"handle": "pl2", "gramps_id": "P2", "profile": {"name": "Brno"}})
    p = proposal("add_event", {"person_id": I1, "type": "CENS", "date": "1930", "place": "Brno"})
    (item,) = one_group(resolver, p).own
    assert item.kind == "other" and item.flags[0].startswith("will fail:") and "not unique" in item.flags[0]


def test_update_event_shows_before_and_after(resolver, fake):
    fake.add("places", {"handle": "pl2", "gramps_id": "P2", "profile": {"name": "Nitra"}})
    p = proposal("update_event", {"person_id": I1, "line": 10, "date": "1882", "place": "Nitra"},
                 anchor={"type": "BIRT", "description": None, "date": "1881", "place": "Brno"})
    (block,) = one_group(resolver, p).events
    assert block.existing is True
    assert [(i.kind, i.on, i.text) for i in block.items] == [
        ("change", "EVENT BIRT", "date: 1881 → 1882"),
        ("change", "EVENT BIRT", "place: Brno (P0) → Nitra (P2)")]


def test_link_child_is_a_change_on_the_family(resolver):
    g = one_group(resolver, proposal("link_child", {"family_id": f"{GED}#@F1@", "child_id": f"{GED}#@I2@"}))
    assert g.kind == "FAMILY"
    assert [(i.kind, i.on, i.text) for i in g.own] == [("change", "FAMILY", "+ child Anna Weiss (I2)")]


def test_add_person_shows_the_person_and_its_birth_event(resolver):
    p = proposal("add_person", {"given": "A", "surname": "B", "birth_date": "1900", "birth_place": "Brno"})
    g = one_group(resolver, p)
    assert g.gramps_id is None and g.title.startswith("new person")
    (block,) = g.events
    assert block.existing is False and "Brno (P0)" in block.items[0].text


def test_add_person_without_birth_does_not_crash(resolver):
    g = one_group(resolver, proposal("add_person", {"given": "A", "surname": "B"}))
    assert g.gramps_id is None and g.title.startswith("new person") and g.events == []


def test_family_event_citation_label(resolver, fake):
    fake.add("events", {"handle": "em", "gramps_id": "E9", "type": "Marriage", "date": to_gramps_date("1900"),
                        "place": "pl1", "description": ""})
    fake.objects["families"]["f1"]["event_ref_list"] = [{"ref": "em"}]
    p = proposal("add_source_citation", {"family_id": f"{GED}#@F1@", "source": "Genea", "event_type": "MARR"})
    g = one_group(resolver, p)
    assert (g.kind, g.gramps_id) == ("FAMILY", "F1")
    assert g.events[0].items[0].on == "FAMILY EVENT MARR"


def test_replaced_event_gets_a_note_item(resolver):
    p = proposal("add_event", {"person_id": I1, "type": "BIRT", "date": "1882"},
                 anchor={"type": "BIRT", "description": None, "date": "1881", "place": "Brno"},
                 conflict=Conflict(line=10, existing="BIRT 1881", decision="replace"))
    g = one_group(resolver, p)
    notes = [i for b in g.events for i in b.items if i.kind == "note"]
    assert [n.on for n in notes] == ["EVENT BIRT (replaced event)"]


def test_citation_without_event_type_is_flagged(resolver):
    g = one_group(resolver, proposal("add_source_citation", {"person_id": I1, "source": "Genea"}))
    (item,) = [i for i in g.own if i.kind == "citation"]
    assert item.flags[0].startswith("lands on the person")


def test_tree_reference_in_evidence_is_flagged(resolver):
    p = proposal("add_source_citation", {"person_id": I1, "source": "Genea", "event_type": "BIRT"},
                 sources=[SourceRef(file="tree.ged", line=10)])
    (item,) = one_group(resolver, p).events[0].items
    assert item.flags[0].startswith("tree reference")


def test_unwritable_proposal_is_flagged_not_raised(resolver):
    p = proposal("add_source_citation", {"person_id": I1, "source": "Moja matrika", "event_type": "BIRT"})
    (item,) = one_group(resolver, p).own
    assert item.kind == "other" and item.flags[0].startswith("will fail:") and "not in Gramps" in item.flags[0]


def test_stale_proposal_is_flagged(resolver):
    p = proposal("add_event", {"person_id": I1, "type": "BIRT", "date": "1881"})
    (item,) = one_group(resolver, p).own
    assert item.flags[0].startswith("stale:")


def _cited(fake, kind, handle):
    fake.add("citations", {"handle": "c1", "gramps_id": "C1", "source_handle": "sg", "page": "docs/matrika.md",
                           "note_list": []})
    fake.objects[kind][handle]["citation_list"] = ["c1"]


def test_citation_already_on_the_record_is_marked_skipped(resolver, fake):
    _cited(fake, "events", "e1")
    p = proposal("add_source_citation", {"person_id": I1, "source": "Genea", "event_type": "BIRT"})
    (item,) = one_group(resolver, p).events[0].items
    assert item.kind == "reuse" and item.text.endswith("(already on this record, nothing is written)")


def test_citation_already_cited_elsewhere_is_marked_reused(resolver, fake):
    _cited(fake, "people", "i2")
    p = proposal("add_source_citation", {"person_id": I1, "source": "Genea", "event_type": "BIRT"})
    (item,) = one_group(resolver, p).events[0].items
    assert item.kind == "reuse" and item.text.endswith("→ reuses citation C1")


def test_document_cited_twice_in_one_run_is_new_once_then_reused(resolver):
    first = proposal("add_source_citation", {"person_id": I1, "source": "Genea", "event_type": "BIRT"}, pid="p-1")
    second = proposal("add_source_citation", {"person_id": I1, "source": "Genea"}, pid="p-2")
    g = one_group(resolver, first, second)
    (a,) = g.events[0].items
    (b,) = g.own
    assert a.kind == "citation"
    assert b.kind == "reuse" and b.text.endswith("→ reuses the citation p-1 creates")


def test_reused_citation_has_no_link_note_row(resolver, fake):
    _cited(fake, "people", "i2")
    class Links:
        def cite(self, ref):
            return Cite("docs/matrika.md", "http://perlite.home/a")
    p = proposal("add_source_citation", {"person_id": I1, "source": "Genea", "event_type": "BIRT"})
    (item,) = one_group(resolver, p, links=Links()).events[0].items
    assert item.kind == "reuse"


# --- render_preview -------------------------------------------------------------------------------------------


def _group():
    existing = EventBlock("BIRT 1881 in Brno (P0)", True, [
        Item("citation", "EVENT BIRT", "Genea: docs/matrika.md", "p-1"),
        Item("note", "CITATION", "http://perlite.home/a\nhttp://immich.home/b", "p-1")])
    new = EventBlock("CENS 1930, Nitra", False, [
        Item("event", "EVENT CENS", "CENS 1930, Nitra", "p-2"),
        Item("place", "EVENT CENS", "Nitra (new, will be created in Gramps)", "p-2",
             ["similar place exists: Nitra (P7)"])])
    own = [Item("note", "PERSON", "TODO: t\n\nGenerated by genea", "p-3"),
           Item("citation", "PERSON (from note)", "Genea: docs/matrika.md", "p-3"),
           Item("change", "EVENT BIRT", "date: 1881 → 1882", "p-4"),
           Item("reuse", "EVENT BIRT", "Genea: docs/old.md → reuses citation C7", "p-5")]
    return Group("PERSON", "I1", "Jan Weiss (I1)", [existing, new], own)


def test_render_header_has_run_totals():
    lines = render_preview("analysis-1", [_group()]).splitlines()
    assert lines[0] == "# Genea preview: analysis-1"
    assert lines[1] == "+1 events, +1 places, +2 citations, +2 notes, =1 reused, ~1 changes in 1 records"


def test_render_nests_citations_and_link_notes_under_their_event():
    text = render_preview("a", [_group()])
    assert "## PERSON Jan Weiss (I1): +1 events, +1 places, +2 citations, +2 notes, =1 reused, ~1 changes" in text
    assert ("- BIRT 1881 in Brno (P0) (in Gramps)\n"
            "  - + citation on EVENT BIRT: Genea: docs/matrika.md [p-1]\n"
            "    - + note on CITATION: http://perlite.home/a / http://immich.home/b [p-1]\n") in text


def test_render_new_event_is_a_plus_row_with_its_place_row():
    text = render_preview("a", [_group()])
    assert ("- + CENS 1930, Nitra\n"
            "  - + place on EVENT CENS: Nitra (new, will be created in Gramps) [p-2] "
            "WARNING: similar place exists: Nitra (P7)\n") in text


def test_render_owner_level_items_come_after_the_events():
    text = render_preview("a", [_group()])
    tail = text[text.index("- + CENS 1930"):]
    assert tail.index("- + note on PERSON: TODO: t") < tail.index("- + citation on PERSON (from note)")
    assert "- ~ change on EVENT BIRT: date: 1881 → 1882 [p-4]" in tail


def test_render_lists_warnings_once_at_top():
    text = render_preview("a", [_group()])
    assert text.index("## Problems") < text.index("## PERSON")
    assert text.count("similar place exists") == 2  # once in Problems, once inline
    assert "- p-2: similar place exists: Nitra (P7)" in text


def test_render_has_no_problems_section_without_flags():
    group = Group("PERSON", "I1", "Jan Weiss (I1)", [], [Item("note", "PERSON", "t", "p-1")])
    assert "## Problems" not in render_preview("a", [group])


def test_link_child_to_a_person_apply_will_create_is_not_flagged_stale(resolver):
    p = proposal("link_child", {"family_id": f"{GED}#@F1@", "child_id": "proposal:p-9"})
    g = one_group(resolver, p)
    assert [(i.kind, i.text, i.flags) for i in g.own] == [("change", "+ child (new person of p-9)", [])]


def test_new_family_event_is_labelled_as_a_family_event(resolver):
    p = proposal("add_event", {"family_id": f"{GED}#@F1@", "type": "MARR", "date": "1900", "place": "Brno"})
    g = one_group(resolver, p)
    assert g.kind == "FAMILY"
    assert {i.on for i in g.events[0].items} == {"FAMILY EVENT MARR"}


def test_reused_citation_without_event_type_is_still_flagged(resolver, fake):
    _cited(fake, "people", "i2")
    g = one_group(resolver, proposal("add_source_citation", {"person_id": I1, "source": "Genea"}))
    (item,) = [i for i in g.own if i.kind == "reuse"]
    assert item.flags[0].startswith("lands on the person")
