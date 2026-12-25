import json

from genea.collect.reading import Job, validate_reading
from genea.collect.scope import ScopeEvent, TreeScope


def job():
    ev = ScopeEvent(key="person:eb", handle="eb", type="Birth", date="1881", place="Brno", change=1, citations=[])
    scope = TreeScope(person={"gramps_id": "I1"}, families=["F0001"], events=[ev])
    return Job(doc={"path": "a.md"}, text="t", scope=scope)


def raw(**kw):
    base = {"doc": "a.md", "proves": [], "new_events": [], "conflicts": [], "leads": [], "todos": []}
    base.update(kw)
    return json.dumps(base)


def ev(**kw):
    return {"owner": "person", "tag": "RESI", "date": "1900", "place": None, "address": None, "note": "n", **kw}


def test_validate_accepts_minimal():
    r, errors = validate_reading(raw(proves=[{"key": "person:eb", "quote": "q"}], new_events=[ev()]), job())
    assert errors == [] and r.doc == "a.md"


def test_validate_rejects_unknown_key():
    r, errors = validate_reading(raw(proves=[{"key": "person:zz", "quote": "q"}]), job())
    assert r is None and errors


def test_validate_rejects_owner_not_in_scope():
    r, errors = validate_reading(raw(new_events=[ev(owner="family:F0009")]), job())
    assert r is None and errors


def test_validate_rejects_bad_gedcom_date():
    r, errors = validate_reading(raw(new_events=[ev(date="spring")]), job())
    assert r is None and errors


def test_validate_bad_json_does_not_raise():
    r, errors = validate_reading("{nope", job())
    assert r is None and errors


def test_validate_rejects_unknown_tag():
    r, errors = validate_reading(raw(new_events=[ev(tag="XYZZY")]), job())
    assert r is None and errors


def test_validate_rejects_bad_conflict_date():
    c = {"key": "person:eb", "field": "date", "document_value": "spring"}
    r, errors = validate_reading(raw(conflicts=[c]), job())
    assert r is None and errors
    c = {"key": "person:eb", "field": "place", "document_value": "Brno"}
    assert validate_reading(raw(conflicts=[c]), job())[1] == []


def test_doubts_are_optional_for_old_readings():
    r, errors = validate_reading(raw(), job())
    assert errors == [] and r.doubts == []


def test_doubt_page_must_be_a_page_of_the_document():
    j = job()
    j.doc["images"] = [["a1", "x_a1.jpg"], ["a2", "x_a2.jpg"]]
    r, errors = validate_reading(raw(doubts=[{"page": "a2", "text": "Nejasné."}, {"page": None, "text": "Prepis."}]), j)
    assert errors == [] and [d.page for d in r.doubts] == ["a2", None]
    r, errors = validate_reading(raw(doubts=[{"page": "a3", "text": "Nejasné."}]), j)
    assert r is None and "doubts: page 'a3'" in errors[0]
