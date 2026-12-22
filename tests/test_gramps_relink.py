import pytest
from test_cli_gramps import cli  # noqa: F401
from test_analysis_apply import GED, ctx, fake, prs, repo, run, setup  # noqa: F401

from genea.gramps.relink import parse_replacements, rewrite

OLD_I, NEW_I = "https://immich.t.ts.net", "http://immich.home"
OLD_P, NEW_P = "https://perlite.t.ts.net", "http://perlite.home"
REPL = [(OLD_I, NEW_I), (OLD_P, NEW_P)]


def _note(fake, text, gid, tags=None):
    return fake.add("notes", {"gramps_id": gid, "text": {"_class": "StyledText", "string": text, "tags": tags or []}})


def test_rewrite_swaps_only_the_base():
    text = f"immich a1: {OLD_I}/photos/abc\nperlite: {OLD_P}/f/n~1"
    new, pairs = rewrite(text, REPL)
    assert new == f"immich a1: {NEW_I}/photos/abc\nperlite: {NEW_P}/f/n~1"
    assert pairs == [(f"{OLD_I}/photos/abc", f"{NEW_I}/photos/abc"), (f"{OLD_P}/f/n~1", f"{NEW_P}/f/n~1")]


def test_rewrite_ignores_longer_hosts_and_other_text():
    text = f"{OLD_I}.evil.net/x and see https://other.net/photos"
    assert rewrite(text, REPL) == (text, [])


def test_parse_replacements_needs_two_addresses():
    assert parse_replacements(["https://a.b/=http://c.d/"]) == [("https://a.b", "http://c.d")]
    with pytest.raises(ValueError):
        parse_replacements(["https://a.b"])
    with pytest.raises(ValueError):
        parse_replacements(["a.b=c.d"])


ARGS = ("gramps", "relink", GED, "--replace", f"{OLD_I}={NEW_I}", "--replace", f"{OLD_P}={NEW_P}")


def test_dry_run_shows_and_writes_nothing(cli, fake):  # noqa: F811
    h = _note(fake, f"immich: {OLD_I}/photos/abc", "N1")
    result = cli(*ARGS)
    assert result.exit_code == 0, result.output
    assert f"{OLD_I}/photos/abc" in result.output and f"{NEW_I}/photos/abc" in result.output
    assert "Dry run" in result.output
    assert not [r for r in fake.requests if r[0] == "PUT"]
    assert fake.objects["notes"][h]["text"]["string"] == f"immich: {OLD_I}/photos/abc"


def test_apply_rewrites_notes_and_citation_pages(cli, fake):  # noqa: F811
    n = _note(fake, f"immich: {OLD_I}/photos/abc\nperlite: {OLD_P}/f/n", "N1")
    keep = _note(fake, "no links here", "N2")
    c = fake.add("citations", {"gramps_id": "C1", "page": f"see {OLD_P}/f/n"})
    result = cli(*ARGS, "--apply", "--yes")
    assert result.exit_code == 0, result.output
    assert fake.objects["notes"][n]["text"]["string"] == f"immich: {NEW_I}/photos/abc\nperlite: {NEW_P}/f/n"
    assert fake.objects["notes"][keep]["text"]["string"] == "no links here"
    assert fake.objects["citations"][c]["page"] == f"see {NEW_P}/f/n"
    assert "Written: 2 of 2" in result.output and "genea snapshot" in result.output
    assert len([r for r in fake.requests if r[0] == "PUT"]) == 2


def test_apply_asks_and_can_be_declined(cli, fake):  # noqa: F811
    h = _note(fake, f"{OLD_I}/photos/abc", "N1")
    result = cli(*ARGS, "--apply", input="n\n")
    assert result.exit_code == 1 and "Nothing was written" in result.output
    assert fake.objects["notes"][h]["text"]["string"] == f"{OLD_I}/photos/abc"


def test_styled_note_is_skipped_and_reported(cli, fake):  # noqa: F811
    h = _note(fake, f"{OLD_I}/photos/abc", "N9", tags=[{"name": "bold", "value": None, "ranges": [[0, 3]]}])
    result = cli(*ARGS, "--apply", "--yes")
    assert result.exit_code == 0, result.output
    assert "N9" in result.output and "styled" in result.output
    assert fake.objects["notes"][h]["text"]["string"] == f"{OLD_I}/photos/abc"


def test_conflict_is_reported_and_exits_1(cli, fake):  # noqa: F811
    _note(fake, f"{OLD_I}/photos/abc", "N1")
    fake.fail_on[("PUT", "/api/notes/")] = 412
    result = cli(*ARGS, "--apply", "--yes")
    assert result.exit_code == 1 and "failed: note N1" in result.output


def test_bad_replace_spec_exits_1(cli):  # noqa: F811
    result = cli("gramps", "relink", GED, "--replace", "nonsense")
    assert result.exit_code == 1 and "OLD=NEW" in result.output
