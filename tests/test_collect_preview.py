from genea.analysis.models import Proposal
from genea.analysis.preview import render_preview
from genea.collect.build import ExistingCitations
from genea.collect.preview import collect_preview
from genea.collect.scope import ScopeEvent, TreeScope
from genea.tools.models import SourceRef


def scope(citations=()):
    evs = [ScopeEvent(key="person:eb", handle="eb", type="Birth", date="2 JAN 1881", place="Brno", change=1,
                      citations=list(citations)),
           ScopeEvent(key="family:F1:em", handle="em", type="Marriage", date="1905", place="", change=1, citations=[])]
    return TreeScope(person={"gramps_id": "I1", "name": "Jan Weiss"}, families=["F1"], events=evs)


def prop(op, payload, i="p-1"):
    return Proposal(id=i, author="claude", operation=op, payload=payload, sources=[SourceRef(file="d.md")],
                    rationale="r", created="now")


def text(proposals, sc=None):
    return render_preview("x", collect_preview(sc or scope(), proposals, ExistingCitations({})))


def test_preview_citation_under_event_not_person():
    out = text([prop("cite_event", {"event_key": "person:eb", "doc": "d.md", "citation": "new", "page": "Krst",
                                    "note": None})])
    lines = out.splitlines()
    i = next(n for n, l in enumerate(lines) if "Birth" in l and l.startswith("- "))
    assert lines[i + 1].startswith("  - ") and "citation on EVENT BIRT" in lines[i + 1]
    assert "ERROR" not in out


def test_preview_existing_citations_shown_as_context():
    out = text([], scope(["c1"]))
    assert "c1" in out and "existing citation" in out


def test_preview_citation_on_person_is_error():
    out = text([prop("cite_event", {"event_key": "person", "doc": "d.md", "citation": "new", "page": "K",
                                    "note": None})])
    assert "ERROR" in out
