from pathlib import Path

import pytest
from fixtures.analysis_tree import make_analysis_kb

from genea.index.db import open_index
from genea.index.embed import FakeEmbedder
from genea.tags import parse_block
from genea.tags_link import propose_links


@pytest.fixture
def conn(tmp_path):
    kb = make_analysis_kb(tmp_path / "akb")
    c = open_index(kb, FakeEmbedder())
    yield c
    c.close()


def _propose(conn, text):
    return propose_links(conn, Path("x.md"), parse_block(text))


def test_unique_name_and_date_chosen(conn):
    (p,) = _propose(conn, 'Doc type: birth certificate\nEvent: birth 1878-01-01\nPeople: "Ján Weiss" (child, target)\n')
    assert p.chosen is not None and p.chosen.xref == "I3"


def test_two_equal_candidates_nothing_chosen(conn):
    (p,) = _propose(conn, 'Doc type: birth certificate\nEvent: birth 1878\nPeople: "Weiss" (child, target)\n')
    assert p.chosen is None and {c.xref for c in p.candidates} >= {"I3", "I4"}


def test_name_match_wrong_decade_not_chosen(conn):
    (p,) = _propose(conn, 'Doc type: birth certificate\nEvent: birth 1920\nPeople: "Ján Weiss" (child, target)\n')
    assert p.chosen is None and p.candidates


def test_name_alone_is_not_enough(conn):
    (p,) = _propose(conn, 'Doc type: letters\nPeople: "Ján Weiss" (sender)\n')
    assert p.chosen is None


def test_parent_must_be_parent_of_target(conn):
    props = _propose(conn, 'Doc type: birth certificate\nEvent: birth 1878-01-01\n'
                           'People: "Ján Weiss" (child, target), "Karol Weiss" (father), "Peter Bielik" (father)\n')
    by_ref = {p.ref: p for p in props}
    assert by_ref["Karol Weiss"].chosen.xref == "I1"
    assert by_ref["Peter Bielik"].chosen is None


def test_already_linked_person_skipped(conn):
    assert _propose(conn, "Doc type: birth certificate\nPeople: I3 (child, target)\n") == []
