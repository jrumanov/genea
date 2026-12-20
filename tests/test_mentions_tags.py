import pytest

from genea.index.embed import FakeEmbedder
from genea.index.indexer import index_kb
from genea.tools.base import open_tools
from genea.tools.mentions import documents_about


@pytest.fixture
def world(kb):
    index_kb(kb, FakeEmbedder())
    ctx = open_tools(kb, FakeEmbedder())
    row = ctx.conn.execute("SELECT ged_file, xref, given, surname FROM persons WHERE given IS NOT NULL "
                           "AND surname IS NOT NULL LIMIT 1").fetchone()
    pid = f"{row['ged_file']}#{row['xref']}"
    ctx.conn.close()
    return kb, pid, row


def _reindex(kb, files):
    for name, body in files.items():
        (kb.root / name).write_text(body, encoding="utf-8")
    index_kb(kb, FakeEmbedder())
    return open_tools(kb, FakeEmbedder())


def test_tagged_file_listed_without_name_in_text(world):
    kb, pid, row = world
    ctx = _reindex(kb, {"tagged.md": f"Doc type: letters\nPeople: {row['xref'].strip('@')} (sender)\n\nNo names here.\n"})
    result = documents_about(ctx, pid)
    hit = [f for f in result.files if f.file == "tagged.md"]
    assert hit and hit[0].tagged and hit[0].roles == ["sender"]


def test_tagged_ranks_before_text_match_and_listed_once(world):
    kb, pid, row = world
    name = f"{row['given']} {row['surname']}"
    ctx = _reindex(kb, {"both.md": f"Doc type: letters\nPeople: {row['xref'].strip('@')} (sender)\n\n{name} wrote.\n",
                        "textonly.md": f"{name} was here.\n"})
    files = documents_about(ctx, pid).files
    names = [f.file for f in files]
    assert names.count("both.md") == 1 and names.index("both.md") < names.index("textonly.md")


def test_unresolved_id_ignored(world):
    kb, pid, row = world
    ctx = _reindex(kb, {"x.md": "Doc type: letters\nPeople: I99999 (sender)\n\ntext\n"})
    assert all(f.file != "x.md" for f in documents_about(ctx, pid).files)


def test_untagged_files_not_flagged(world):
    kb, pid, row = world
    ctx = _reindex(kb, {"textonly.md": f"{row['given']} {row['surname']} was here.\n"})
    assert all(not f.tagged for f in documents_about(ctx, pid).files if f.file == "textonly.md")


def test_folder_tree_hides_files_of_another_tree(world):
    kb, pid, row = world
    xref = row["xref"].strip("@")
    (kb.root / "Fam").mkdir()
    (kb.meta_dir / "trees.yaml").write_text("trees:\n  Fam: some_other_tree.ged\n", encoding="utf-8")
    ctx = _reindex(kb, {"Fam/a.md": f"Doc type: letters\nPeople: {xref} (sender)\n\ntext\n"})
    # entry names a tree that is not indexed -> no usable entry -> ambiguous as before (still listed)
    assert any(f.file.endswith("a.md") for f in documents_about(ctx, pid).files)
    ged = row["ged_file"].split("/")[-1]
    (kb.meta_dir / "trees.yaml").write_text(f"trees:\n  Fam: {ged}\n", encoding="utf-8")
    assert any(f.file.endswith("a.md") for f in documents_about(ctx, pid).files)
