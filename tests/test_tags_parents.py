from genea.tags import parse_block
from genea.tags_parents import add_parents, child_target

TEXT = "# T\n\nDoc type: birth certificate\nPeople: I0005 (child, target)\n\nbody\n"


def test_adds_missing_parents_only():
    block = parse_block(TEXT)
    out = add_parents(TEXT, block, [("father", "I0007"), ("mother", "I0008")])
    assert "People: I0005 (child, target), I0007 (father), I0008 (mother)\n" in out
    assert add_parents(out, parse_block(out), [("father", "I0007"), ("mother", "I0008")]) == out


def test_keeps_crlf_and_other_text():
    text = TEXT.replace("\n", "\r\n")
    out = add_parents(text, parse_block(text), [("father", "I0007")])
    assert "People: I0005 (child, target), I0007 (father)\r\n" in out and out.endswith("body\r\n")


def test_child_target_needs_birth_certificate_and_one_linked_child():
    assert child_target(parse_block(TEXT)) == "I0005"
    assert child_target(parse_block(TEXT.replace("birth certificate", "letters"))) is None
    assert child_target(parse_block(TEXT.replace("I0005", '"Jan Novak"'))) is None
