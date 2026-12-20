from genea.tags import parse_block
from genea.tags_backfill import apply_block, derive_block

BODY = "Matrika, Zilina 1887\n\nReview status: NOT REVIEWED (x)\n\nEntry region: x=0.1 y=0.1 w=0.5 h=0.1\n\nText\n"


def test_derive_birth(tmp_path):
    b = derive_block(tmp_path / "1887_03_04-Kollar_Jozef-rodny_zaznam.md")
    assert b.doc_type == "birth certificate" and b.events == ["birth 1887-03-04"]
    assert b.people[0].ref == "Kollar Jozef" and b.people[0].role == "child" and b.people[0].target
    assert not b.people[0].linked


def test_derive_marriage_two_targets(tmp_path):
    b = derive_block(tmp_path / "1910_05-Kollar_Jozef-Novak_Anna-svadobny_zaznam_a1.md")
    assert [(p.role, p.target) for p in b.people] == [("groom", True), ("bride", True)]
    assert b.events == ["marriage 1910-05"]


def test_derive_death_and_missing_date(tmp_path):
    b = derive_block(tmp_path / "1941-Kollar_Jozef-umrtny_zaznam.md")
    assert b.doc_type == "death certificate" and b.events == ["death 1941"]


def test_unknown_book_returns_none(tmp_path):
    assert derive_block(tmp_path / "1887_03_04-Kollar_Jozef-skolsky_zaznam.md") is None


def test_apply_inserts_under_entry_region_and_is_idempotent(tmp_path):
    path = tmp_path / "1887_03_04-Kollar_Jozef-rodny_zaznam.md"
    path.write_text(BODY, encoding="utf-8")
    assert apply_block(path) is True
    text = path.read_text(encoding="utf-8")
    assert text.index("Entry region:") < text.index("Doc type:") < text.index("Text")
    assert "Review status: NOT REVIEWED (x)" in text
    assert parse_block(text).doc_type == "birth certificate"
    assert apply_block(path) is False and path.read_text(encoding="utf-8") == text


def test_existing_block_untouched(tmp_path):
    path = tmp_path / "1887_03_04-Kollar_Jozef-rodny_zaznam.md"
    path.write_text("Doc type: letter\n\ntext\n", encoding="utf-8")
    assert apply_block(path) is False


def test_no_region_goes_under_review_line(tmp_path):
    path = tmp_path / "1887_03_04-Kollar_Jozef-rodny_zaznam.md"
    path.write_text("Review status: NOT REVIEWED (x)\n\nText\n", encoding="utf-8")
    apply_block(path)
    text = path.read_text(encoding="utf-8")
    assert text.index("Review status") < text.index("Doc type:") < text.index("Text")
