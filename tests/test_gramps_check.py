from genea.analysis.models import Proposal, WriteRecord, WrittenObject
from genea.gramps.check import changed_records, check_text, expected_records

HEAD = b"0 HEAD\n1 CHAR UTF-8\n"
TRLR = b"0 TRLR\n"


def ged(*records: str, head: bytes = HEAD) -> bytes:
    return head + "".join(records).encode() + TRLR


def prop(pid, operation="add_event", payload=None, objects=()) -> Proposal:
    return Proposal(
        id=pid, author="claude", operation=operation, payload=payload or {}, sources=[],
        rationale="r", created="2026-01-01", status="written",
        written=WriteRecord(at="2026-01-01", objects=[
            WrittenObject(kind=k, handle="h", gramps_id=g, created=c, transaction=1) for k, g, c in objects
        ]),
    )


def test_changed_records_ignores_head():
    a = ged("0 @I1@ INDI\n1 NAME A\n")
    b = ged("0 @I1@ INDI\n1 NAME A\n", head=b"0 HEAD\n1 CHAR ASCII\n")
    assert changed_records(a, b) == set()


def test_changed_records_finds_changed_added_removed():
    a = ged("0 @I1@ INDI\n1 NAME A\n", "0 @I2@ INDI\n1 NAME B\n")
    b = ged("0 @I1@ INDI\n1 NAME X\n", "0 @N5@ NOTE hi\n")
    assert changed_records(a, b) == {"I1", "I2", "N5"}


def test_changed_records_ignores_line_endings():
    a = ged("0 @I1@ INDI\n1 NAME A\n")
    b = a.replace(b"\n", b"\r\n")
    assert changed_records(a, b) == set()


def test_expected_records_from_objects_and_payload():
    p = prop("p-1", payload={"person_id": "fam/tree.ged#@I0933@", "family_id": "fam/tree.ged#@F0331@"},
             objects=[("people", "I9", True), ("notes", "N1", True), ("events", "E1", True)])
    assert expected_records([p]) == {"I9", "N1", "I0933", "F0331"}


def test_expected_records_child_of_new_person():
    p1 = prop("p-2", "add_person", objects=[("people", "I77", True)])
    p2 = prop("p-3", "link_child", payload={"child_id": "proposal:p-2", "family_id": "fam/tree.ged#@F1@"})
    assert expected_records([p1, p2]) == {"I77", "F1"}


def test_check_text_clean():
    a = ged("0 @I1@ INDI\n1 NAME A\n")
    b = ged("0 @I1@ INDI\n1 NAME B\n")
    p = prop("p-1", payload={"person_id": "fam/tree.ged#@I1@"})
    assert check_text(a, b, [p]) == "Check: every changed record is explained by a proposal."


def test_check_text_lists_unexpected_record():
    a = ged("0 @I1@ INDI\n1 NAME A\n", "0 @I2@ INDI\n1 NAME B\n")
    b = ged("0 @I1@ INDI\n1 NAME X\n", "0 @I2@ INDI\n1 NAME Y\n")
    p = prop("p-1", payload={"person_id": "fam/tree.ged#@I1@"})
    text = check_text(a, b, [p])
    assert text.startswith("Changed but not written by genea:")
    assert "I2" in text and "I1" not in text
    assert "Written but missing" not in text


def test_check_text_lists_missing_created_record():
    a = ged("0 @I1@ INDI\n")
    p = prop("p-1", "add_person", objects=[("people", "I8", True), ("people", "I1", False)])
    text = check_text(a, a, [p])
    assert "Written but missing in the export:" in text
    assert "I8" in text and "I1\n" not in text and "Changed but not" not in text


def test_chan_change_on_expected_record_is_not_reported():
    a = ged("0 @I1@ INDI\n1 CHAN\n2 DATE 1 JAN 2026\n", "0 @I2@ INDI\n1 CHAN\n2 DATE 1 JAN 2026\n")
    b = ged("0 @I1@ INDI\n1 CHAN\n2 DATE 2 JAN 2026\n", "0 @I2@ INDI\n1 CHAN\n2 DATE 2 JAN 2026\n")
    p = prop("p-1", payload={"person_id": "fam/tree.ged#@I1@"})
    text = check_text(a, b, [p])
    assert "I2" in text and "I1" not in text.replace("I1x", "")


def test_expected_records_link_to_person_of_an_earlier_run():
    person = prop("p-2", "add_person", objects=[("people", "I77", True)])
    link = prop("p-3", "link_child", payload={"child_id": "proposal:p-2", "family_id": "fam/tree.ged#@F1@"})
    assert expected_records([link]) == {"F1"}
    assert expected_records([link], known=[person, link]) == {"F1", "I77"}


def test_check_text_clean_for_link_to_earlier_person():
    person = prop("p-2", "add_person", objects=[("people", "I77", True)])
    link = prop("p-3", "link_child", payload={"child_id": "proposal:p-2", "family_id": "fam/tree.ged#@F1@"})
    a = ged("0 @I77@ INDI\n1 NAME A\n", "0 @F1@ FAM\n")
    b = ged("0 @I77@ INDI\n1 NAME A\n1 FAMC @F1@\n", "0 @F1@ FAM\n1 CHIL @I77@\n")
    assert "I77" in check_text(a, b, [link])
    assert check_text(a, b, [link], [person, link]) == "Check: every changed record is explained by a proposal."
