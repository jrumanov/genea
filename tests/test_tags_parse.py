import pytest

from genea.tags import TagBlock, TagError, Vocab, load_vocab, parse_block, render_block, validate

SPEC = '''Review status: NOT REVIEWED (x)

Entry region: x=0.1 y=0.2 w=0.5 h=0.1

Doc type: birth certificate
Event: birth 1887-03-04 @ P0456
People: I0123 (child, target), I0124 (father), I0125 (mother), "Jozef Kollar" (godparent)
Places: P0456 (event), P0460 (residence)
Source: SNA / farnost Zilina, p.57 no.12
Family: F0045

Text of the entry.
'''


def test_parse_spec_example():
    block = parse_block(SPEC)
    assert block.doc_type == "birth certificate"
    assert len(block.people) == 4
    assert block.people[0].target and block.people[0].linked and block.people[0].role == "child"
    assert not block.people[3].linked and block.people[3].ref == "Jozef Kollar"
    assert block.family == ["F0045"]


def test_no_block_returns_none():
    assert parse_block("Review status: NOT REVIEWED\n\ntext\n") is None


def test_crlf_and_bom():
    assert parse_block("﻿" + SPEC.replace("\n", "\r\n")).doc_type == "birth certificate"


def test_quoted_name_with_comma_and_paren():
    block = parse_block('Doc type: letters\nPeople: "Novak, Jan (st.)" (sender), I1 (recipient)\n')
    assert [p.ref for p in block.people] == ["Novak, Jan (st.)", "I1"]


def test_unknown_key_raises():
    with pytest.raises(TagError):
        parse_block("Doc type: letters\nColour: red\n")


def test_render_roundtrip():
    block = parse_block(SPEC)
    assert parse_block(render_block(block)) == block


def test_validate_unknown_doc_type_and_role():
    block = parse_block("Doc type: nonsense\nPeople: I1 (cousin)\n")
    problems = validate(block, Vocab.default())
    assert len(problems) == 2


def test_doc_type_is_an_image_tag_verbatim():
    assert validate(parse_block("Doc type: matrika\n"), Vocab.default())
    assert not validate(parse_block("Doc type: birth certificate\n"), Vocab.default())
    assert validate(parse_block("Doc type: travel card\n"), Vocab.default())  # identity documents are never types


def test_load_vocab_file(tmp_path):
    (tmp_path / "vocab.yaml").write_text("doc_types:\n  - diary\nroles:\n  - owner\n", encoding="utf-8")
    vocab = load_vocab(tmp_path)
    assert "diary" in vocab.doc_types and "owner" in vocab.roles
    assert "census" in load_vocab(tmp_path).doc_types  # extends the defaults
    assert "diary" not in load_vocab(tmp_path / "missing").doc_types


def test_load_trees_and_tree_of(tmp_path):
    from genea.tags import load_trees, tree_of
    (tmp_path / "trees.yaml").write_text("# c\ntrees:\n  Jakub: latest_a.ged\n  Deni: latest_b\nother:\n  X: y\n", encoding="utf-8")
    trees = load_trees(tmp_path)
    assert trees == {"Jakub": "latest_a.ged", "Deni": "latest_b"}
    geds = ["_t/latest_a.ged", "_t/latest_b.ged"]
    assert tree_of("Jakub/03 documents/x.md", trees, geds) == "_t/latest_a.ged"
    assert tree_of("Deni/x.md", trees, geds) == "_t/latest_b.ged"
    assert tree_of("Nada/x.md", trees, geds) is None
    assert load_trees(tmp_path / "missing") == {}


def test_in_tree_filters_only_folders_with_an_entry():
    from genea.tags import in_tree
    trees, geds = {"Jakub": "latest_a.ged"}, ["_t/latest_a.ged", "_t/latest_b.ged"]
    assert in_tree("Jakub/x.md", "_t/latest_a.ged", trees, geds)
    assert not in_tree("Jakub/x.md", "_t/latest_b.ged", trees, geds)
    assert in_tree("Other/x.md", "_t/latest_b.ged", trees, geds)  # no entry: ambiguous as before
    assert in_tree("Jakub/x.md", "_t/latest_b.ged", {}, [])
