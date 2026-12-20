import pytest

from genea.index.embed import FakeEmbedder
from genea.index.indexer import index_kb
from genea.index.db import open_index


def _xref(kb):
    conn = open_index(kb, FakeEmbedder())
    x = conn.execute("SELECT xref FROM persons").fetchone()[0]
    conn.close()
    return x.strip("@")


def _index(kb, name, body):
    (kb.root / name).write_text(body, encoding="utf-8")
    index_kb(kb, FakeEmbedder())
    return open_index(kb, FakeEmbedder())


def _rows(conn, sql):
    return [tuple(r) for r in conn.execute(sql)]


@pytest.fixture
def seed(kb):
    index_kb(kb, FakeEmbedder())  # persons exist
    return kb


def test_block_creates_facets(seed):
    x = _xref(seed)
    conn = _index(seed, "a.md", f"Doc type: letters\nEvent: birth 1887-03\nPeople: {x} (child, target)\nPlaces: P1 (event)\n\ntext\n")
    assert _rows(conn, "SELECT doc_type FROM doc_tags") == [("letters",)]
    assert _rows(conn, "SELECT xref, role, target FROM doc_people") == [(f"@{x}@", "child", 1)]
    assert _rows(conn, "SELECT kind, date_from, date_to FROM doc_events") == [("birth", "1887-03-01", "1887-03-31")]
    assert _rows(conn, "SELECT ref_norm FROM doc_places") == [("p1",)]


def test_unlinked_name_has_null_xref(seed):
    conn = _index(seed, "a.md", 'Doc type: letters\nPeople: "Jan Novak" (sender)\n')
    assert _rows(conn, "SELECT xref, linked FROM doc_people") == [(None, 0)]


def test_unknown_id_stored_not_crash(seed):
    conn = _index(seed, "a.md", "Doc type: letters\nPeople: I99999 (sender)\n")
    assert _rows(conn, "SELECT xref FROM doc_people") == [("@I99999@",)]


def test_no_block_no_rows(seed):
    conn = _index(seed, "a.md", "plain text\n")
    assert _rows(conn, "SELECT * FROM doc_tags") == []


def test_malformed_block_status_ok_with_message(seed):
    conn = _index(seed, "a.md", "Doc type: letters\nColour: red\n")
    assert _rows(conn, "SELECT status, error_msg FROM files WHERE path = 'a.md'")[0][0] == "ok"
    assert "tag block" in _rows(conn, "SELECT error_msg FROM files WHERE path = 'a.md'")[0][0]


def test_reindex_replaces_rows(seed):
    _index(seed, "a.md", "Doc type: letters\n").close()
    (seed.root / "a.md").write_text("Doc type: census\n", encoding="utf-8")
    conn = _index(seed, "a.md", "Doc type: census\nPeople: \"X\" (sender)\n")
    assert _rows(conn, "SELECT doc_type FROM doc_tags") == [("census",)]
    assert len(_rows(conn, "SELECT * FROM doc_people")) == 1
    (seed.root / "a.md").write_text("no block now\n", encoding="utf-8")
    index_kb(seed, FakeEmbedder())
    conn = open_index(seed, FakeEmbedder())
    assert _rows(conn, "SELECT * FROM doc_tags") == [] and _rows(conn, "SELECT * FROM doc_people") == []
