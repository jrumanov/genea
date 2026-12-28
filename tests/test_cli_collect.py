import json
import subprocess

import pytest
from test_collect_apply import GED, NAME, PR_URL, _merge_to_main, env, git  # noqa: F401
from typer.testing import CliRunner

from genea.analysis import store
from genea.cli.main import app
from genea.index.embed import FakeEmbedder

runner = CliRunner()
RUN = "tree-collect-I1"  # the name collect gives the run of I1 in fam/tree.ged
DOC_A = "docs/a.md"  # outside the tree repo, which apply needs clean


@pytest.fixture
def cli(env, monkeypatch):  # noqa: F811
    root = env.kb.root
    (root / ".genea" / "config.toml").write_text(
        f'gramps_web_url = "https://gw.test"\n[gramps_web_trees]\n"{GED}" = "me"\n', encoding="utf-8")
    doc = root / DOC_A
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text("# Krst Jána\n\nDoc type: certificate\nPeople: I1 (child, target)\n\nNarodil sa v Brne.\n",
                   encoding="utf-8")
    monkeypatch.setattr("genea.cli.common.get_embedder", lambda kb: FakeEmbedder())
    monkeypatch.setattr("genea.cli.grampscmds.TRANSPORT", env.fake.transport)
    monkeypatch.setattr("genea.cli.grampscmds.RUNNER", env.run)
    return lambda *args, **kw: runner.invoke(app, ["--kb", str(root), *args], **kw)


def _reading(**kw):
    out = {"doc": DOC_A, "proves": [{"key": "person:eb", "quote": "Narodil sa v Brne."}], "new_events": [],
           "conflicts": [], "leads": [], "todos": ["Zistiť dátum úmrtia."]}
    return json.dumps(out | kw, ensure_ascii=False)


def _store(cli, tmp_path, text):
    f = tmp_path / "reading.json"
    f.write_text(text, encoding="utf-8")
    return cli("analysis", "reading", RUN, str(f))


def test_collect_first_run_writes_jobs(cli, env):  # noqa: F811
    result = cli("analysis", "collect", "I1")
    assert result.exit_code == 0, result.output
    folder = store.analysis_dir(env.kb, RUN)
    assert "1 selected, 0 other tree, 0 no block, 0 excluded, 0 errors" in result.output
    assert "Read the jobs, then run collect again." in result.output
    assert (folder / "documents.json").is_file() and (folder / "scope.json").is_file()
    job = json.loads((folder / "jobs" / "001.json").read_text(encoding="utf-8"))
    assert job["doc"]["path"] == DOC_A and "Narodil sa v Brne." in job["text"]
    assert json.loads((folder / "scope.json").read_text(encoding="utf-8"))["changes"] == {"person": 10, "F1": 20}


def test_collect_waits_for_readings_exit_3(cli):
    cli("analysis", "collect", "I1")
    result = cli("analysis", "collect", "I1")
    assert result.exit_code == 3
    assert "001.json" in result.output


def test_reading_command_rejects_invalid(cli, env, tmp_path):  # noqa: F811
    cli("analysis", "collect", "I1")
    result = _store(cli, tmp_path, _reading(proves=[{"key": "person:nope", "quote": "x"}]))
    assert result.exit_code == 1
    assert "unknown key person:nope" in result.output
    assert not (store.analysis_dir(env.kb, RUN) / "readings" / "001.json").exists()
    result = _store(cli, tmp_path, "{not json")
    assert result.exit_code == 1


def test_collect_with_readings_prints_preview(cli, env, tmp_path):  # noqa: F811
    cli("analysis", "collect", "I1")
    stored = _store(cli, tmp_path, _reading())
    assert stored.exit_code == 0, stored.output
    result = cli("analysis", "collect", f"{GED}#@I1@")
    assert result.exit_code == 0, result.output
    assert f"# Genea preview: {RUN}" in result.output
    assert "Zistiť dátum úmrtia." in result.output
    analysis = store.load(env.kb, RUN)
    assert analysis.kind == "collect" and analysis.person == "I1"
    assert [p.operation for p in analysis.proposals] == ["cite_event", "add_note"]
    withdrawn = cli("analysis", "withdraw", RUN, "p-2")
    assert withdrawn.exit_code == 0, withdrawn.output
    assert "Withdrew p-2" in withdrawn.output and f"# Genea preview: {RUN}" in withdrawn.output
    again = cli("analysis", "collect", "I1")  # a rebuild keeps the withdrawal
    assert [p.status for p in store.load(env.kb, RUN).proposals] == ["active", "withdrawn"], again.output


def test_reread_rebuilds_job_and_deletes_reading(cli, env, tmp_path):  # noqa: F811
    cli("analysis", "collect", "I1")
    assert _store(cli, tmp_path, _reading()).exit_code == 0
    folder = store.analysis_dir(env.kb, RUN)
    (env.kb.root / DOC_A).write_text("# Krst Jána\n\nDoc type: certificate\nPeople: I1 (child, target)\n\n"
                                     "Narodil sa v Brne, opravené.\n", encoding="utf-8")
    result = cli("analysis", "reread", RUN, "001")
    assert result.exit_code == 0, result.output
    assert "Rebuilt jobs/001.json and deleted readings/001.json" in result.output
    job = json.loads((folder / "jobs" / "001.json").read_text(encoding="utf-8"))
    assert "opravené" in job["text"] and job["doc"]["path"] == DOC_A
    assert not (folder / "readings" / "001.json").exists()
    again = cli("analysis", "collect", "I1")
    assert again.exit_code == 3 and "001.json" in again.output
    assert cli("analysis", "reread", RUN, DOC_A).exit_code == 0  # by document path too
    assert cli("analysis", "reread", RUN, "docs/nope.md").exit_code == 1


def test_preview_lists_reading_doubts_without_notes(cli, env, tmp_path):  # noqa: F811
    cli("analysis", "collect", "I1")
    doubts = [{"page": None, "text": "Strojový prepis (NOT REVIEWED)."}]
    assert _store(cli, tmp_path, _reading(todos=[], doubts=doubts)).exit_code == 0
    result = cli("analysis", "collect", "I1")
    assert result.exit_code == 0, result.output
    assert "## Reading doubts" in result.output and "Strojový prepis (NOT REVIEWED)." in result.output
    assert [p.operation for p in store.load(env.kb, RUN).proposals] == ["cite_event"]


def test_apply_dispatches_collect(cli, env):  # noqa: F811
    dry = cli("analysis", "apply", NAME, "--dry-run")
    assert dry.exit_code == 0, dry.output
    assert f"# Genea preview: {NAME}" in dry.output and env.fake.history == []
    no = cli("analysis", "apply", NAME, input="n\n")
    assert no.exit_code == 1 and "Nothing was written." in no.output
    assert no.output.index("# Genea preview:") < no.output.index("Gramps Web?")
    done = cli("analysis", "apply", NAME, "--yes")
    assert done.exit_code == 0, done.output
    assert PR_URL in done.output and store.load(env.kb, NAME).transaction is not None
    _merge_to_main(env)
    undone = cli("analysis", "undo", NAME, "--yes")
    assert undone.exit_code == 0, undone.output
    assert store.load(env.kb, NAME).transaction is None


@pytest.mark.parametrize("command", ["propose", "build", "decide", "review"])
def test_removed_commands_are_gone(cli, command):
    result = cli("analysis", command, "--help")
    assert result.exit_code != 0


def test_tree_by_file_name(env):  # noqa: F811
    from dataclasses import replace

    from genea.collect.run import parse_person
    from genea.kb import KnowledgeBase
    from genea.tools.base import ToolError
    assert parse_person(env.kb, "I1", "tree.ged") == (GED, "I1")
    assert parse_person(env.kb, "I1", GED) == (GED, "I1")
    kb = KnowledgeBase(env.kb.root, replace(env.kb.settings, gramps_web_trees={GED: "me", "other/tree.ged": "o"}))
    with pytest.raises(ToolError, match="several configured trees"):
        parse_person(kb, "I1", "tree.ged")


def _no_requests(request):
    pytest.fail(f"collect contacted Gramps Web: {request.method} {request.url}")


def _down(request):
    import httpx
    raise httpx.ConnectError("no route", request=request)


def _transport(handler):
    import httpx
    return httpx.MockTransport(handler)


def test_first_run_and_waiting_need_no_gramps_web(cli, monkeypatch):
    monkeypatch.setattr("genea.cli.grampscmds.TRANSPORT", _transport(_no_requests))
    first = cli("analysis", "collect", "I1")
    assert first.exit_code == 0, first.output
    assert "Tree read from tree.gramps (local copy)" in first.output
    waiting = cli("analysis", "collect", "I1")
    assert waiting.exit_code == 3, waiting.output
    assert "Tree read from tree.gramps (local copy)" in waiting.output


def test_build_stops_when_gramps_web_down(cli, env, tmp_path, monkeypatch):  # noqa: F811
    cli("analysis", "collect", "I1")
    assert _store(cli, tmp_path, _reading()).exit_code == 0
    monkeypatch.setattr("genea.cli.grampscmds.TRANSPORT", _transport(_down))
    result = cli("analysis", "collect", "I1")
    assert result.exit_code == 1
    assert "Connect to the Pi (Gramps Web unreachable), then run collect again." in result.output
    assert (store.analysis_dir(env.kb, RUN) / "readings" / "001.json").is_file()
    assert store.load(env.kb, RUN).updated == "2026-12-25T10:00:00"  # the fixture's run, not rebuilt


def test_build_after_reconnect_prints_preview(cli, env, tmp_path, monkeypatch):  # noqa: F811
    cli("analysis", "collect", "I1")
    assert _store(cli, tmp_path, _reading()).exit_code == 0
    monkeypatch.setattr("genea.cli.grampscmds.TRANSPORT", _transport(_down))
    assert cli("analysis", "collect", "I1").exit_code == 1
    monkeypatch.setattr("genea.cli.grampscmds.TRANSPORT", env.fake.transport)
    result = cli("analysis", "collect", "I1")
    assert result.exit_code == 0, result.output
    assert f"# Genea preview: {RUN}" in result.output
    assert "Tree read from tree.gramps (local copy)" in result.output


def test_pull_warning_does_not_stop(cli, env, tmp_path):  # noqa: F811
    git(env.repo, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    result = cli("analysis", "collect", "I1")
    assert result.exit_code == 0, result.output
    assert "could not pull (" in result.output


def test_pull_brings_tree_change_marks_stale(cli, env, tmp_path):  # noqa: F811
    cli("analysis", "collect", "I1")
    assert _store(cli, tmp_path, _reading()).exit_code == 0
    other = tmp_path / "other"
    origin = git(env.repo, "remote", "get-url", "origin").strip()
    subprocess.run(["git", "clone", origin, str(other)], check=True, capture_output=True)
    git(other, "config", "user.name", "Test")
    git(other, "config", "user.email", "t@example.com")
    env.fake.objects["events"]["eb"]["change"] = 99  # an edit in Gramps Web, merged as a snapshot PR
    (other / "tree.gramps").write_bytes(env.fake.exports.get("gramps"))
    (other / "tree.ged").write_bytes(env.fake.exports.get("ged"))
    git(other, "commit", "-am", "snapshot")
    git(other, "push", "origin", "main")
    env.fake.objects["events"]["eb"]["change"] = 3  # only the pulled copy has the edit: collect must read it
    result = cli("analysis", "collect", "I1")
    assert result.exit_code == 3, result.output
    assert "The tree changed since 1 reading(s)" in result.output
    assert not (store.analysis_dir(env.kb, RUN) / "readings" / "001.json").exists()


def test_collect_refuses_without_xml_snapshots(cli, env):  # noqa: F811
    cfg = env.kb.root / ".genea" / "config.toml"
    cfg.write_text("gramps_web_xml_snapshot = false\n" + cfg.read_text(encoding="utf-8"), encoding="utf-8")
    result = cli("analysis", "collect", "I1")
    assert result.exit_code == 1
    assert "gramps_web_xml_snapshot" in result.output
    assert not (env.kb.root / ".genea" / "analyses" / RUN / "documents.json").exists()
