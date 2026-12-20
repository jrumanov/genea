import pytest

from genea.index.embed import FakeEmbedder
from genea.index.indexer import index_kb
from genea.tools.base import open_tools
from genea.tools.search import search_documents


@pytest.fixture
def ctx(kb):
    index_kb(kb, FakeEmbedder())
    c = open_tools(kb, FakeEmbedder())
    row = c.conn.execute("SELECT ged_file, xref FROM persons LIMIT 1").fetchone()
    c.pid, c.xref = f"{row['ged_file']}#{row['xref']}", row["xref"].strip("@")
    c.conn.close()
    (kb.root / "a.md").write_text(f"Doc type: birth certificate\nPeople: {c.xref} (child)\nPlaces: \"Zilina\" (event)\n\nzebra in the garden\n", encoding="utf-8")
    (kb.root / "b.md").write_text("Doc type: letters\nPlaces: \"Brno\" (event)\n\nzebra at the market\n", encoding="utf-8")
    (kb.root / "c.md").write_text("zebra without any block\n", encoding="utf-8")
    index_kb(kb, FakeEmbedder())
    out = open_tools(kb, FakeEmbedder())
    out.pid = c.pid
    return out


def _files(result):
    return sorted({h.file for h in result.hits})


def test_no_filters_unchanged(ctx):
    assert {"a.md", "b.md", "c.md"} <= set(_files(search_documents(ctx, "zebra")))


def test_filter_doc_type(ctx):
    assert _files(search_documents(ctx, "zebra", doc_type="Birth Certificate")) == ["a.md"]


def test_filter_person(ctx):
    assert _files(search_documents(ctx, "zebra", person_id=ctx.pid)) == ["a.md"]


def test_filter_place_normalized(ctx):
    assert _files(search_documents(ctx, "zebra", place="BRNO")) == ["b.md"]


def test_filters_combine_with_and(ctx):
    assert _files(search_documents(ctx, "zebra", doc_type="letters", place="Zilina")) == []


def test_filter_with_no_match_is_empty_not_error(ctx):
    result = search_documents(ctx, "zebra", doc_type="census")
    assert result.hits == []
