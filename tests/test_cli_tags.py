import pytest
from typer.testing import CliRunner

from genea.cli.main import app
from genea.index.embed import FakeEmbedder
from genea.index.indexer import index_kb

runner = CliRunner()


@pytest.fixture
def cli(kb, monkeypatch):
    index_kb(kb, FakeEmbedder())
    monkeypatch.setattr("genea.cli.common.get_embedder", lambda k: FakeEmbedder())
    return lambda *a: runner.invoke(app, ["--kb", str(kb.root), *a])


def _md(kb, body, name="t.md"):
    path = kb.root / name
    path.write_text(body, encoding="utf-8")
    return str(path)


def _xref(kb):
    from genea.index.db import open_index
    conn = open_index(kb, FakeEmbedder())
    rows = [r[0].strip("@") for r in conn.execute("SELECT xref FROM persons")]
    conn.close()
    return rows[0]


def test_unknown_doc_type_exits_1(cli, kb):
    r = cli("tags", "check", _md(kb, "Doc type: nonsense\n"))
    assert r.exit_code == 1 and "vocabulary" in r.output


def test_unknown_person_id_is_error(cli, kb):
    r = cli("tags", "check", _md(kb, "Doc type: letter\nPeople: I9999 (sender)\n"))
    assert r.exit_code == 1 and "not in the tree" in r.output


def test_known_id_ok(cli, kb):
    r = cli("tags", "check", _md(kb, f"Doc type: letter\nPeople: {_xref(kb)} (sender)\n"))
    assert r.exit_code == 0, r.output


def test_file_without_block_is_not_an_error(cli, kb):
    r = cli("tags", "check", _md(kb, "just text\n"))
    assert r.exit_code == 0 and "0 with a block" in r.output


def test_malformed_block_is_error(cli, kb):
    r = cli("tags", "check", _md(kb, "Doc type: letter\nColour: red\n"))
    assert r.exit_code == 1
