"""Editing an analysis' proposals: withdraw, note kind, dismiss and notes. Proposals come from
`genea analysis collect`; here they are stored directly."""

import pytest

from genea.analysis import api, store
from genea.analysis.models import Proposal
from genea.tools.base import ToolError
from genea.tools.models import SourceRef


@pytest.fixture
def name(actx):
    return api.analyze(actx, "family", "tree.ged#@F1@").name


def _add(kb, name, operation="add_note", payload=None, status="active"):
    analysis = store.load(kb, name)
    pid = f"p-{len(analysis.proposals) + 1}"
    analysis.proposals.append(Proposal(id=pid, author="claude", operation=operation,
                                       payload=payload or {"text": "n", "kind": "note"},
                                       sources=[SourceRef(file="docs/zapis.txt")], rationale="r", created="now",
                                       status=status))
    store.save(kb, analysis)
    return pid


def test_read_analysis_reports_a_changed_tree(actx, analysis_kb, name):
    assert api.read_analysis(actx, name).index_state == "ready"
    path = analysis_kb.root / "tree.ged"
    path.write_text(path.read_text(encoding="utf-8").replace("0 TRLR", "0 @N9@ NOTE x\n0 TRLR"), encoding="utf-8")
    page = api.read_analysis(actx, name)
    assert page.index_state == "outdated" and "genea index" in page.message


def test_dismiss_and_notes_survive_a_rerun(actx, analysis_kb, name):
    finding = api.read_analysis(actx, name).findings[0]
    api.dismiss(actx, name, finding.id, "known from the register")
    api.add_note(actx, name, "Checked the Brno register.")
    api.analyze(actx, "family", "tree.ged#@F1@")
    saved = store.load(analysis_kb, name)
    assert saved.dismissed == {finding.id: "known from the register"}
    assert saved.notes[0].text == "Checked the Brno register."
    report = (analysis_kb.analyses_dir / name / "report.md").read_text(encoding="utf-8")
    assert "dismissed (known from the register)" in report and "## Notes" in report
    with pytest.raises(ToolError, match="No finding"):
        api.dismiss(actx, name, "f-00000000")
    with pytest.raises(ToolError, match="empty"):
        api.add_note(actx, name, " ")


def test_withdraw(actx, analysis_kb, name):
    pid = _add(analysis_kb, name)
    assert api.withdraw(actx, name, pid).status == "withdrawn"
    assert store.load(analysis_kb, name).counts()["proposals"] == 0
    with pytest.raises(ToolError, match="No proposal p-9"):
        api.withdraw(actx, name, "p-9")


def test_withdraw_refuses_written_proposal(actx, analysis_kb, name):
    pid = _add(analysis_kb, name, status="written")
    with pytest.raises(ToolError, match=f"written to Gramps Web.*genea analysis undo {name}`"):
        api.withdraw(actx, name, pid)


def test_note_kind(actx, analysis_kb, name):
    pid = _add(analysis_kb, name)
    assert api.set_note_kind(actx, name, pid, "todo").message == f"{pid}: kind todo."
    assert store.load(analysis_kb, name).proposals[0].payload["kind"] == "todo"
    with pytest.raises(ToolError, match="must be"):
        api.set_note_kind(actx, name, pid, "maybe")
    event = _add(analysis_kb, name, "cite_event", {"event_key": "person:e"})
    with pytest.raises(ToolError, match="not an active add_note"):
        api.set_note_kind(actx, name, event, "todo")
