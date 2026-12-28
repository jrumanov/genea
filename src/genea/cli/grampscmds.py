"""`genea gramps ...`, `genea snapshot`, `genea analysis apply` and `undo`: write collect runs to Gramps Web."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import NoReturn

import typer
from rich.markup import escape

from genea.analysis import store
from genea.analysis.apply import ApplyResult, snapshot_only
from genea.cli import common
from genea.cli.app import analysis_app, app, gramps_app
from genea.collect import run
from genea.collect.apply import apply_collect, undo_collect
from genea.gramps.client import (
    GrampsClient,
    GrampsError,
    open_client,
    pick_url,
    tree_for,
    urls_of,
)
from genea.gramps.credentials import CredentialsMissing, env_name, store_password
from genea.gramps.snapshot import SnapshotError, default_runner
from genea.tools.base import ToolError

TRANSPORT = None  # tests inject an httpx transport
RUNNER = default_runner  # tests inject a git/gh runner
_ERRORS = (ToolError, GrampsError, SnapshotError, CredentialsMissing)


def _fail(exc: Exception) -> NoReturn:
    common.console.print(f"[red]{escape(str(exc))}[/red]")
    raise typer.Exit(1) from exc


@gramps_app.command()
def login(ctx: typer.Context, ged_file: str = typer.Argument(..., metavar="GED", help="The KB-relative .ged")) -> None:
    """Store the Gramps Web password of a tree's user in the OS keyring, after a test login."""
    kb = common.open_kb(ctx)
    try:
        user = tree_for(kb.settings, ged_file)
        url = pick_url(urls_of(kb.settings), TRANSPORT)
        password = typer.prompt(f"Gramps Web password of '{user}'", hide_input=True)
        with GrampsClient(url, user, password, kb.meta_dir / "gramps_web.json",
                          TRANSPORT) as client:
            tree = client.login()
            version = client.info()["version"]
    except (GrampsError, ImportError) as exc:
        _fail(exc)
    try:
        store_password(user, password)
    except Exception as exc:  # e.g. a keyring backend error; never echo its text, it may hold the password
        _fail(RuntimeError(f"login ok, but the password could not be stored: {type(exc).__name__}; "
                           f"set {env_name(user)} instead"))
    common.console.print(f"Logged in as {escape(user)}: tree {escape(tree)}, Gramps Web API {escape(version)}. "
                         f"The password is stored in the keyring.")


@gramps_app.command()
def check(ctx: typer.Context,
          ged_file: str | None = typer.Argument(None, metavar="GED", help="One .ged; default: every mapped one")) -> None:
    """Log in and show the user, tree, version and write permissions for each mapped tree."""
    kb = common.open_kb(ctx)
    files = [ged_file] if ged_file else sorted(kb.settings.gramps_web_trees)
    if not files:
        _fail(GrampsError("No tree is mapped; add it under [gramps_web_trees] in the KB config"))
    for ged in files:
        try:
            with open_client(kb, ged, TRANSPORT) as client:
                info = client.info()
        except _ERRORS as exc:
            _fail(exc)
        user, perms = tree_for(kb.settings, ged), info["permissions"]
        common.console.print(f"[bold]{escape(ged)}[/bold]: user {escape(user)}, tree {escape(info['tree'])}, "
                             f"Gramps Web API {escape(info['version'])}")
        for perm in ("AddObject", "EditObject", "DeleteObject"):
            common.console.print(f"  {perm}: {'yes' if perm in perms else 'no'}")
        if "DeleteObject" not in perms:
            common.console.print("[yellow]DeleteObject is missing: clean-up and undo need it. "
                                 "Give the user the Editor role or higher.[/yellow]")


def _with_tools(ctx: typer.Context, fn, *args):
    kb = common.open_kb(ctx)
    tools = common.open_tool_context(kb)
    try:
        return fn(tools, *args)
    except _ERRORS as exc:
        _fail(exc)
    finally:
        tools.conn.close()


@app.command()
def snapshot(ctx: typer.Context, ged_file: str = typer.Argument(..., metavar="GED", help="The KB-relative .ged")) -> None:
    """Open a PR with the tree as it is in Gramps Web (no genea writes)."""
    common.console.print(escape(_with_tools(ctx, lambda tools, g: snapshot_only(tools, g, TRANSPORT, RUNNER),
                                            ged_file)))


def _print_result(result: ApplyResult) -> None:
    common.console.print(escape(result.message), highlight=False)


def _with_kb(ctx: typer.Context, fn):
    """Collect runs need no index: their functions only use ctx.kb."""
    try:
        return fn(SimpleNamespace(kb=common.open_kb(ctx)))
    except _ERRORS as exc:
        _fail(exc)


def _collect_run(ctx: typer.Context, name: str) -> None:
    kb = common.open_kb(ctx)
    try:
        analysis = store.load(kb, name)
    except ToolError as exc:
        _fail(exc)
    if analysis.kind != "collect":
        _fail(ToolError(f"{name} is not a collect run; only runs of `genea analysis collect` are written to "
                        "Gramps Web."))


@analysis_app.command()
def apply(ctx: typer.Context, name: str,
          dry_run: bool = typer.Option(False, "--dry-run", help="Show the preview and what would be written, and stop"),
          yes: bool = typer.Option(False, "--yes", help="Do not ask for confirmation"),
          dump: Path | None = typer.Option(None, "--dump-payload",
                                           help="Write the POST /api/transactions/ payload to this JSON file")) -> None:
    """Write a collect run to Gramps Web as one transaction, re-export it and open one PR with the real export."""
    _collect_run(ctx, name)
    kb = common.open_kb(ctx)
    try:
        common.console.print(escape(run.preview_text(kb, name)), highlight=False)
    except ToolError as exc:
        _fail(exc)
    check = _with_kb(ctx, lambda tools: apply_collect(tools, name, TRANSPORT, RUNNER, dry_run=True, dump=dump))
    common.console.print(escape(check.message), highlight=False)
    if dry_run:
        return
    if not yes and not typer.confirm(f"Write {name} to Gramps Web?"):
        common.console.print("Nothing was written.")
        raise typer.Exit(1)
    result = _with_kb(ctx, lambda tools: apply_collect(tools, name, TRANSPORT, RUNNER))
    _print_result(result)


@analysis_app.command()
def undo(ctx: typer.Context, name: str,
         yes: bool = typer.Option(False, "--yes", help="Do not ask for confirmation")) -> None:
    """Undo the one Gramps Web transaction of a collect run, re-export it and open one PR with the real export."""
    _collect_run(ctx, name)
    if not yes and not typer.confirm(f"Undo {name} in Gramps Web?"):
        common.console.print("Nothing was undone.")
        raise typer.Exit(1)
    _print_result(_with_kb(ctx, lambda tools: undo_collect(tools, name, TRANSPORT, RUNNER)))
