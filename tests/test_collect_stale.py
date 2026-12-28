from genea.collect.reading import ConflictOut, NewEvent, Proof, Reading
from genea.collect.scope import ScopeEvent, TreeScope
from genea.collect.stale import stale_readings


def ev(key, type, change=1):
    return ScopeEvent(key=key, handle=key, type=type, date="", place="", change=change, citations=[])


def sc(*events):
    return TreeScope(person={"gramps_id": "I1"}, families=["F1"], events=list(events))


def rd(doc, proves=(), new=(), conflicts=()):
    return Reading(doc=doc, proves=[Proof(key=k, quote="q") for k in proves],
                   new_events=[NewEvent(owner="person", tag=t, note="n") for t in new],
                   conflicts=[ConflictOut(key=k, field="date", document_value="1900") for k in conflicts],
                   leads=[], todos=[])


def test_deleted_event_marks_reading_stale():
    old = sc(ev("person:a", "Birth"), ev("person:b", "Death"))
    now = sc(ev("person:b", "Death"))
    assert stale_readings(old, now, [rd("x", proves=["person:a"]), rd("y", conflicts=["person:a"]),
                                     rd("z", proves=["person:b"])]) == ["x", "y"]


def test_added_marriage_marks_marriage_readings_stale():
    old = sc(ev("person:a", "Birth"))
    now = sc(ev("person:a", "Birth"), ev("family:F1:m", "Marriage"))
    out = stale_readings(old, now, [rd("x", new=["MARR"]), rd("y", proves=["person:a"]), rd("z", new=["BIRT"])])
    assert out == ["x"]


def test_changed_event_marks_readings_proving_that_type_stale():
    old = sc(ev("person:a", "Birth", 1), ev("person:b", "Death"))
    now = sc(ev("person:a", "Birth", 2), ev("person:b", "Death"))
    assert stale_readings(old, now, [rd("x", proves=["person:a"]), rd("y", proves=["person:b"])]) == ["x"]


def test_unrelated_change_keeps_readings():
    old = sc(ev("person:a", "Birth"))
    now = sc(ev("person:a", "Birth"), ev("person:r", "Residence"))
    assert stale_readings(old, now, [rd("x", proves=["person:a"], new=["BIRT"])]) == []
