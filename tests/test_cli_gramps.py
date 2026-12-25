import sys
import types

import pytest
from test_analysis_apply import GED, PR_URL, ctx, fake, prs, repo, run, setup, sync_main  # noqa: F401
from typer.testing import CliRunner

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


def test_login_keyring_error_is_clean(cli, fake, monkeypatch):
    def boom(*a):
        raise RuntimeError("secret pw detail")

    monkeypatch.setitem(sys.modules, "keyring", types.SimpleNamespace(set_password=boom, get_password=lambda *a: None))
    result = cli("gramps", "login", GED, input="pw\n")
    assert result.exit_code == 1
    assert "login ok, but the password could not be stored: RuntimeError" in result.output
    assert "GENEA_GRAMPS_PASSWORD_ME" in result.output and "secret" not in result.output
    assert "Traceback" not in result.output

