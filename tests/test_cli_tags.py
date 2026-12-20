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
    r = cli("tags", "check", _md(kb, "Doc type: letters\nPeople: I9999 (sender)\n"))
    assert r.exit_code == 1 and "not in the tree" in r.output


def test_known_id_ok(cli, kb):
    r = cli("tags", "check", _md(kb, f"Doc type: letters\nPeople: {_xref(kb)} (sender)\n"))
    assert r.exit_code == 0, r.output


def test_file_without_block_is_not_an_error(cli, kb):
    r = cli("tags", "check", _md(kb, "just text\n"))
    assert r.exit_code == 0 and "0 with a block" in r.output


def test_malformed_block_is_error(cli, kb):
    r = cli("tags", "check", _md(kb, "Doc type: letters\nColour: red\n"))
    assert r.exit_code == 1


def _set_keywords(kb, keywords_per_image):
    import json
    import sqlite3
    conn = sqlite3.connect(kb.index_path)
    ids = [r[0] for r in conn.execute("SELECT id FROM images ORDER BY id")]
    for image_id, words in zip(ids, keywords_per_image):
        conn.execute("UPDATE images SET keywords = ? WHERE id = ?", (json.dumps(words), image_id))
    conn.commit()
    conn.close()


def test_vocab_subset_of_image_tags(cli, kb_with_images, monkeypatch):
    kb = kb_with_images
    index_kb(kb, FakeEmbedder())
    monkeypatch.setattr("genea.cli.common.get_embedder", lambda k: FakeEmbedder())
    _set_keywords(kb, [["census", "birth certificate", "postcard"]])
    r = runner.invoke(app, ["--kb", str(kb.root), "tags", "vocab"])
    assert r.exit_code == 1 and "school record" in r.output          # in the vocabulary, on no image
    assert "postcard" in r.output                              # on images, already in the vocabulary
    r = runner.invoke(app, ["--kb", str(kb.root), "tags", "vocab", "--add", "diary"])
    assert r.exit_code == 1 and not (kb.meta_dir / "vocab.yaml").exists()  # not an image tag
    _set_keywords(kb, [["diary", "diary", "diary", "diary", "diary", "travel card"]])
    r = runner.invoke(app, ["--kb", str(kb.root), "tags", "vocab", "--add", "diary"])
    assert r.exit_code == 0 and "diary" in (kb.meta_dir / "vocab.yaml").read_text(encoding="utf-8")
    r = runner.invoke(app, ["--kb", str(kb.root), "tags", "vocab", "--add", "travel card"])
    assert r.exit_code == 1  # excluded identity document


def test_check_id_must_exist_in_the_folder_tree(kb, cli):
    from genea.index.db import open_index
    conn = open_index(kb, FakeEmbedder())
    ged = conn.execute("SELECT DISTINCT ged_file FROM persons").fetchone()[0]
    conn.close()
    (kb.root / "Fam").mkdir()
    (kb.meta_dir / "trees.yaml").write_text(f"trees:\n  Fam: {ged.split('/')[-1]}\n", encoding="utf-8")
    ok = _md(kb, f"Doc type: letters\nPeople: {_xref(kb)} (sender)\n\ntext\n", "Fam/ok.md")
    bad = _md(kb, "Doc type: letters\nPeople: I99999 (sender)\n\ntext\n", "Fam/bad.md")
    assert cli("tags", "check", ok).exit_code == 0
    result = cli("tags", "check", bad)
    assert result.exit_code == 1 and "is not in" in result.output
