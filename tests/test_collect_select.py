import pytest

from genea.collect.select import select_documents
from genea.config import Settings
from genea.kb import KnowledgeBase


def block(people="", family="", doc_type="certificate"):
    out = f"Doc type: {doc_type}\n"
    if people:
        out += f"People: {people}\n"
    if family:
        out += f"Family: {family}\n"
    return out


@pytest.fixture
def analysis_kb(tmp_path):
    (tmp_path / ".genea").mkdir()
    (tmp_path / ".genea" / "trees.yaml").write_text("trees:\n  Jakub: Rumanovsky.ged\n  Deni: Deni.ged\n")

    return KnowledgeBase(tmp_path, Settings(perlite_url_remote="https://p.ts.net"))


def put(kb, rel, text):
    f = kb.root / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text, encoding="utf-8")


def run(kb, families=()):
    return select_documents(kb, "Rumanovsky.ged", "I0386", list(families))


def test_selects_any_role(analysis_kb):
    put(analysis_kb, "Jakub/03 documents/a.md", "# A\n\n" + block("I0386 (child, target)"))
    put(analysis_kb, "Jakub/03 documents/b.md", "# B\n\n" + block("I0386 (father), I0001 (child)"))
    sel = run(analysis_kb)
    assert [(d.path, d.roles) for d in sel.docs] == [
        ("Jakub/03 documents/a.md", ["child, target"]), ("Jakub/03 documents/b.md", ["father"])]
    assert sel.docs[0].title == "A"
    assert sel.docs[0].perlite == "https://p.ts.net/Jakub/03-documents/a"


def test_selects_by_spouse_family(analysis_kb):
    put(analysis_kb, "Jakub/x.md", "# X\n\n" + block("I0999 (child)", family="F0012"))
    sel = run(analysis_kb, ["F0012"])
    assert [(d.path, d.roles, d.families) for d in sel.docs] == [("Jakub/x.md", [], ["F0012"])]


def test_other_tree_skipped_and_counted(analysis_kb):
    put(analysis_kb, "Deni/x.md", "# X\n\n" + block("I0386 (child)"))
    sel = run(analysis_kb)
    assert sel.docs == [] and sel.other_tree == 1


def test_no_block_counted(analysis_kb):
    put(analysis_kb, "Jakub/x.md", "# X\n\nnothing\n")
    assert run(analysis_kb).no_block == 1


def test_excluded_tag_dropped(analysis_kb):
    put(analysis_kb, "Jakub/x.md", "# X\n\n" + block("I0386 (resident)", doc_type="id card"))
    sel = run(analysis_kb)
    assert sel.docs == [] and sel.excluded == 1


def test_page_image_error_reported_not_raised(analysis_kb):
    put(analysis_kb, "Jakub/x.md", "# X\n\n" + block("I0386 (child)"))
    for n in ("x_1.jpg", "x_a.jpg"):
        put(analysis_kb, "Jakub/" + n, "i")
    sel = run(analysis_kb)
    assert len(sel.docs) == 1 and sel.docs[0].images == []
    assert sel.errors and sel.errors[0].startswith("Jakub/x.md")


def test_family_matched_in_other_tree_counted(analysis_kb):
    put(analysis_kb, "Deni/x.md", "# X\n\n" + block("I0999 (child)", family="F0012"))
    sel = run(analysis_kb, ["F0012"])
    assert sel.docs == [] and sel.other_tree == 1


def test_malformed_block_neither_counted_nor_reported(analysis_kb):
    put(analysis_kb, "Jakub/x.md", "Doc type: certificate\nbogus line\n")
    sel = run(analysis_kb)
    assert sel.docs == [] and sel.errors == [] and sel.no_block == 0


def test_unrelated_excluded_doc_not_counted(analysis_kb):
    put(analysis_kb, "Jakub/x.md", "# X\n\n" + block("I0555 (resident)", doc_type="id card"))
    assert run(analysis_kb).excluded == 0


def test_image_tagged_id_card_excludes_the_document(analysis_kb):
    import json
    import sqlite3
    put(analysis_kb, "Jakub/x.md", "# X\n\n" + block("I0386 (child)"))
    put(analysis_kb, "Jakub/x.jpg", "i")
    analysis_kb.meta_dir.mkdir(exist_ok=True)
    conn = sqlite3.connect(analysis_kb.index_path)
    conn.execute("CREATE TABLE files (id INTEGER PRIMARY KEY, path TEXT)")
    conn.execute("CREATE TABLE images (file_id INTEGER, keywords TEXT)")
    conn.execute("INSERT INTO files VALUES (1, 'Jakub/x.jpg'), (2, 'Jakub/x.md')")
    conn.execute("INSERT INTO images VALUES (1, ?)", (json.dumps(["ID Card"]),))
    conn.commit()
    conn.close()
    sel = run(analysis_kb)
    assert sel.docs == [] and sel.excluded == 1
