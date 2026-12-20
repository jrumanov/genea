import pytest
from fixtures.analysis_tree import make_analysis_kb
from typer.testing import CliRunner

from genea.cli.main import app
from genea.index.embed import FakeEmbedder
from genea.tags import replace_person

runner = CliRunner()
BODY = ('Review status: NOT REVIEWED (x)\n\nDoc type: birth certificate\nEvent: birth 1878-01-01\n'
        'People: "Ján Weiss" (child, target), "Weiss" (witness)\n\ntext\n')


@pytest.fixture
def setup(tmp_path, monkeypatch):
    kb = make_analysis_kb(tmp_path / "akb")
    monkeypatch.setattr("genea.cli.common.get_embedder", lambda k: FakeEmbedder())
    md = kb.root / "a.md"
    md.write_text(BODY, encoding="utf-8", newline="")
    return lambda *a: runner.invoke(app, ["--kb", str(kb.root), "tags", "link", str(md), *a]), md


def test_link_lists_without_writing(setup):
    run, md = setup
    r = run()
    assert r.exit_code == 0 and "-> I3" in r.output and md.read_text(encoding="utf-8") == BODY


def test_apply_replaces_selected_only_and_twice_is_noop(setup):
    run, md = setup
    assert run("--apply", "1").exit_code == 0
    text = md.read_text(encoding="utf-8")
    assert 'People: I3 (child, target), "Weiss" (witness)' in text and "Review status: NOT REVIEWED (x)" in text
    assert run("--apply", "1").exit_code == 2 and md.read_text(encoding="utf-8") == text


def test_apply_unknown_number_exits_2(setup):
    assert setup[0]("--apply", "9").exit_code == 2


def test_not_decided_is_not_appliable(setup):
    run, _ = setup
    assert run("--apply", "2").exit_code == 2


def test_replace_person_keeps_crlf():
    assert replace_person('a\r\nPeople: "X" (child)\r\nb', "X", "I1") == 'a\r\nPeople: I1 (child)\r\nb'
