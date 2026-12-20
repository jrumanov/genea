import pytest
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


from genea.tags import Vocab  # noqa: E402
from genea.tags_backfill import derive  # noqa: E402

V = Vocab.default()


def test_register_name_variants_are_covered(tmp_path):
    for name, doc in [("1875_03_02-Roth_Bertha-svadobny_zaznam_2.md", "marriage certificate"),
                      ("1900_01_02-Novak_Jan-krstny_zaznam.md", "birth certificate"),
                      ("1900_01_02-Novak_Jan-krstny_zaznam_a1.md", "birth certificate")]:
        assert derive_block(tmp_path / name).doc_type == doc


def test_image_gives_doc_type_when_name_has_none(tmp_path):
    d = derive(tmp_path / "1954_07_14-fabik_stefan.md", [["letters", "Fabik Stefan", "1950s"]], V)
    assert d.source == "image" and d.block.doc_type == "letters"
    assert [(p.ref, p.role, p.linked) for p in d.block.people] == [("Fabik Stefan", "other", False)]


def test_name_wins_and_image_adds_people(tmp_path):
    d = derive(tmp_path / "1887_03_04-Kollar_Jozef-rodny_zaznam.md",
               [["school record", "Kollar Jozef", "Bielik Brigita"]], V)
    assert d.source == "name+image" and d.block.doc_type == "birth certificate"
    assert [p.ref for p in d.block.people] == ["Kollar Jozef", "Bielik Brigita"]  # no duplicate of the target


def test_several_doc_type_tags_first_appearance_wins(tmp_path):
    d = derive(tmp_path / "x.md", [["1950s", "foster care", "adoption"], ["adoption"]], V)
    assert d.block.doc_type == "foster care" and d.source == "image (first of several)"
    d = derive(tmp_path / "x.md", [["adoption"], ["foster care", "adoption"]], V)
    assert d.block.doc_type == "adoption"  # first image first


def test_kronika_month_only_when_in_vocabulary(tmp_path):
    md = tmp_path / "_kronika1_1981-01.md"
    assert derive(md, [["1982"]], V).block is None
    v = Vocab(V.doc_types | {"kronika"}, V.roles)
    d = derive(md, [["1982"]], v)
    assert d.block.doc_type == "kronika" and d.block.events == ["chronicle 1981-01"]
    assert derive(tmp_path / "_kronika4.md", [], v).block is None


def test_no_tag_no_image_is_none(tmp_path):
    assert derive(tmp_path / "x.md", [], V).block is None
    assert derive(tmp_path / "x.md", [["portrait", "1950s"]], V).source == "none"


def test_excluded_identity_document_is_skipped(tmp_path):
    d = derive(tmp_path / "1887_03_04-Kollar_Jozef-rodny_zaznam.md", [["travel card", "birth certificate"]], V)
    assert d.block is None and d.source == "excluded"


def test_year_and_system_keywords_are_not_people(tmp_path):
    d = derive(tmp_path / "x.md", [["letters", "1954", "_year", "Trencin", "regular photos"]], V)
    assert d.block.people == []


def test_apply_with_given_block(tmp_path):
    path = tmp_path / "x.md"
    path.write_text("Review status: NOT REVIEWED (x)\n\nText\n", encoding="utf-8")
    block = derive(path, [["letters"]], V).block
    assert apply_block(path, block) is True and "Doc type: letters" in path.read_text(encoding="utf-8")


from genea.tags_backfill import is_counterpart  # noqa: E402


@pytest.mark.parametrize("md, image", [
    ("1956_01_28-babka_r_1754a", "1956_01_28-babka_r_1754a1"),
    ("1948_10_12-tono_141", "1948_10_12-tono_141-000"),
    ("1984_12_00-fabik_1410", "1984_12_00-fabik_1410a2"),
    ("1928_06_06-Weiss_Adalbert-totbeschauprotokoll_b", "1928_06_06-Weiss_Adalbert-totbeschauprotokoll_a3"),
    ("1954_03_26-bielik_brigita", "1954_03_26-bielik_brigita_a1"),
    ("1875_03_02-Roth_Bertha-svadobny_zaznam", "1875_03_02-Roth_Bertha-svadobny_zaznam_2"),
    ("x", "x"),
    ("1969_01_21-novak_d054aa", "1969_01_21-novak_d054a1"),
    ("1974_10_29-tono_249", "1974_10_29-tono_249-000a1"),
])
def test_counterpart_matches(md, image):
    assert is_counterpart(md, image)


@pytest.mark.parametrize("md, image", [
    ("1984_12_00-fabik_141", "1984_12_00-fabik_1410a1"),
    ("1984_12_00-fabik_14", "1984_12_00-fabik_141"),
    ("1984_12_00-fabik_1410", "1984_12_00-mamina_1876a1"),
    ("1954_03_26-bielik_brigita", "1954_03_26-bielik_brigita_dokument"),
])
def test_counterpart_rejects(md, image):
    assert not is_counterpart(md, image)


@pytest.mark.parametrize("body", [
    "Review status: NOT REVIEWED (x)\nImmediate text\n",             # no blank line after the anchor
    "# Title\n\nSome letter text\n",                                 # no flag lines, a title
    "Plain text only\n",                                             # nothing to anchor on
    "Review status: NOT REVIEWED (x)\n\nSome text\n",
])
def test_block_always_parses_and_text_survives(tmp_path, body):
    path = tmp_path / "1887_03_04-Kollar_Jozef-rodny_zaznam.md"
    path.write_text(body, encoding="utf-8", newline="")
    assert apply_block(path) is True
    text = path.read_text(encoding="utf-8")
    block = parse_block(text)  # raises TagError if text runs into the block
    assert block.doc_type == "birth certificate"
    for line in body.splitlines():
        assert line in text
    assert apply_block(path) is False
