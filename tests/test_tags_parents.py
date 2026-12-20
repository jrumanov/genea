from genea.tags import parse_block
from genea.tags_parents import add_relatives, targets

TEXT = "# T\n\nDoc type: birth certificate\nPeople: I0005 (child, target)\n\nbody\n"


def test_adds_missing_parents_only():
    block = parse_block(TEXT)
    out = add_relatives(TEXT, block, [("father", "I0007"), ("mother", "I0008")])
    assert "People: I0005 (child, target), I0007 (father), I0008 (mother)\n" in out
    assert add_relatives(out, parse_block(out), [("father", "I0007"), ("mother", "I0008")]) == out


def test_keeps_crlf_and_other_text():
    text = TEXT.replace("\n", "\r\n")
    out = add_relatives(text, parse_block(text), [("father", "I0007")])
    assert "People: I0005 (child, target), I0007 (father)\r\n" in out and out.endswith("body\r\n")


def test_targets_by_doc_type():
    assert targets(parse_block(TEXT)) == [("I0005", "child")]
    assert targets(parse_block(TEXT.replace("birth certificate", "letters"))) == []
    assert targets(parse_block(TEXT.replace("I0005", '"Jan Novak"'))) == []
    marriage = "Doc type: marriage certificate\nPeople: I1 (groom, target), I2 (bride, target)\n\nx\n"
    assert targets(parse_block(marriage)) == [("I1", "groom"), ("I2", "bride")]
    death = "Doc type: death certificate\nPeople: I3 (deceased, target), I4 (spouse)\n\nx\n"
    assert targets(parse_block(death)) == [("I3", "deceased")]


def test_adds_a_relative_once():
    block = parse_block(TEXT)
    out = add_relatives(TEXT, block, [("father", "I7"), ("father", "I7")])
    assert out.count("I7 (father)") == 1
