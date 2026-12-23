import sys
import types

import pytest
from test_analysis_apply import CITE, sync_main, GED, PR_URL, _analysis, _line, _update, ctx, fake, prs, repo, run, setup  # noqa: F401
from typer.testing import CliRunner

from genea.analysis import api, store
from genea.cli.main import app
from genea.index.embed import FakeEmbedder

runner = CliRunner()


@pytest.fixture
def cli(ctx, fake, run, monkeypatch):  # noqa: F811
    root = ctx.kb.root
    (root / ".genea" / "config.toml").write_text(
        f'gramps_web_url = "https://gw.test"\n[gramps_web_trees]\n"{GED}" = "me"\n', encoding="utf-8")
    monkeypatch.setattr("genea.cli.common.get_embedder", lambda kb: FakeEmbedder())
    monkeypatch.setattr("genea.cli.grampscmds.TRANSPORT", fake.transport)
    monkeypatch.setattr("genea.cli.grampscmds.RUNNER", run)
    return lambda *args, **kw: runner.invoke(app, ["--kb", str(root), *args], **kw)


def _built(ctx):
    name = _analysis(ctx)
    pid = _update(ctx, name, "@I3@", "2 JAN 1878")
    api.build_iteration(ctx, name)
    return name, pid


def _writes(fake):
    return [r for r in fake.requests if r[0] in ("POST", "PUT") and "/api/token" not in str(r[1])]


def test_apply_dry_run_writes_nothing(ctx, cli, fake):
    name, pid = _built(ctx)
    result = cli("analysis", "apply", name, "--dry-run")
    assert result.exit_code == 0, result.output
    assert "# Genea preview:" in result.output and "## PERSON" in result.output
    assert f"[{pid}]" in result.output and "~ change on EVENT BIRT" in result.output
    assert "Evidence:" not in result.output and "@@" not in result.output
    assert _writes(fake) == []


def test_apply_needs_confirmation(ctx, cli, fake):
    name, pid = _built(ctx)
    result = cli("analysis", "apply", name, input="n\n")
    assert "Write 1 change(s) to Gramps Web?" in result.output
    assert _writes(fake) == []
    assert store.load(ctx.kb, name).proposals[0].status == "active"


def test_apply_asks_after_the_preview(ctx, cli, fake):
    name, pid = _built(ctx)
    result = cli("analysis", "apply", name, input="n\n")
    assert result.exit_code == 1
    assert result.output.index("# Genea preview:") < result.output.index("Write 1 change(s) to Gramps Web?")
    assert "Nothing was written." in result.output and _writes(fake) == []


def test_apply_falls_back_to_the_list_when_gramps_is_unreachable(ctx, cli, monkeypatch):
    import httpx

    name, pid = _built(ctx)

    def down(request):
        raise httpx.ConnectError("down")

    monkeypatch.setattr("genea.cli.grampscmds.TRANSPORT", httpx.MockTransport(down))
    result = cli("analysis", "apply", name, "--dry-run")
    assert "Preview unavailable" in result.output and pid in result.output and "Evidence:" in result.output


def test_apply_yes_prints_pr(ctx, cli, fake):
    name, pid = _built(ctx)
    result = cli("analysis", "apply", name, "--yes")
    assert result.exit_code == 0, result.output
    assert PR_URL in result.output and "Merge the PR, git pull, then genea index." in result.output
    assert store.load(ctx.kb, name).proposals[0].status == "written"


def test_apply_precondition_failure_exits_1(ctx, cli, fake):
    name = _analysis(ctx)
    result = cli("analysis", "apply", name, "--yes")
    assert result.exit_code == 1 and "no active proposals" in result.output
    assert fake.requests == []


def test_undo_yes(ctx, cli, fake, repo):
    name, pid = _built(ctx)
    assert cli("analysis", "apply", name, "--yes").exit_code == 0
    sync_main(fake, repo)
    result = cli("analysis", "undo", name, pid, "--yes")
    assert result.exit_code == 0, result.output
    assert store.load(ctx.kb, name).proposals[0].status == "active"


def test_snapshot_prints_pr(cli, fake, ctx):
    fake.add("people", {"handle": "hnew", "gramps_id": "I99", "profile": {}})
    result = cli("snapshot", GED)
    assert result.exit_code == 0, result.output
    assert PR_URL in result.output


def test_login_stores_password(cli, fake, monkeypatch):
    stored = []
    monkeypatch.setitem(sys.modules, "keyring",
                        types.SimpleNamespace(set_password=lambda *a: stored.append(a), get_password=lambda *a: None))
    monkeypatch.delenv("GENEA_GRAMPS_PASSWORD_ME")
    result = cli("gramps", "login", GED, input="pw\n")
    assert result.exit_code == 0, result.output
    assert stored == [("genea-gramps-web", "me", "pw")]
    assert "pw" not in result.output.replace("password", "")
    assert fake.version in result.output


def test_check_warns_without_delete(cli, fake):
    fake.permissions = ["ViewPrivate", "AddObject", "EditObject"]
    result = cli("gramps", "check")
    assert result.exit_code == 0, result.output
    assert "AddObject: yes" in result.output and "DeleteObject: no" in result.output
    assert "DeleteObject is missing" in result.output


def test_check_all_permissions(cli, fake):
    result = cli("gramps", "check", GED)
    assert "DeleteObject: yes" in result.output and "missing" not in result.output


def test_missing_credentials_exit_1(cli, monkeypatch):
    monkeypatch.delenv("GENEA_GRAMPS_PASSWORD_ME")
    monkeypatch.setitem(sys.modules, "keyring", types.SimpleNamespace(get_password=lambda *a: None))
    result = cli("gramps", "check")
    assert result.exit_code == 1 and "genea gramps login" in result.output


def test_apply_failed_proposal_exits_1(ctx, cli, fake):
    name, pid = _built(ctx)
    fake.fail_on[("PUT", "/api/events/")] = 500
    result = cli("analysis", "apply", name, "--yes")
    assert result.exit_code == 1, result.output
    assert f"failed: {pid}" in result.output


def test_login_keyring_error_is_clean(cli, fake, monkeypatch):
    def boom(*a):
        raise RuntimeError("secret pw detail")

    monkeypatch.setitem(sys.modules, "keyring", types.SimpleNamespace(set_password=boom, get_password=lambda *a: None))
    result = cli("gramps", "login", GED, input="pw\n")
    assert result.exit_code == 1
    assert "login ok, but the password could not be stored: RuntimeError" in result.output
    assert "GENEA_GRAMPS_PASSWORD_ME" in result.output and "secret" not in result.output
    assert "Traceback" not in result.output


def test_review_prints_the_file_and_opens_no_pr(ctx, cli, fake, prs):
    name = _analysis(ctx)
    _update(ctx, name, "@I3@", "2 JAN 1878")
    result = cli("analysis", "review", name)
    assert result.exit_code == 0, result.output
    assert "# Genea preview:" in result.output and "[p-1]" in result.output and PR_URL not in result.output
    assert prs == [] and _writes(fake) == []
    assert (store.analysis_dir(ctx.kb, name) / "review.md").is_file()


def test_decide_command(ctx, cli):
    name = _analysis(ctx)
    api.propose(ctx, name, "add_event", {"person_id": f"{GED}#@I3@", "type": "BIRT", "date": "2 JAN 1878"},
                CITE, "why", conflict_line=_line(ctx, "@I3@"))
    result = cli("analysis", "decide", name, "p-1", "keep")
    assert result.exit_code == 0, result.output
    assert store.load(ctx.kb, name).proposals[0].conflict.decision == "keep"
    assert cli("analysis", "decide", name, "p-1", "maybe").exit_code == 1


def test_kind_command(ctx, cli):
    name = _analysis(ctx)
    api.propose(ctx, name, "add_note", {"person_id": f"{GED}#@I3@", "text": "x"}, CITE, "why")
    assert cli("analysis", "kind", name, "p-1", "todo").exit_code == 0
    assert store.load(ctx.kb, name).proposals[0].payload["kind"] == "todo"
