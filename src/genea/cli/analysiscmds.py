"""`genea analyze` and `genea analysis ...`: check part of the tree, or collect one person into Gramps Web."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import NoReturn

import typer
from rich.markup import escape
from rich.table import Table

from genea.analysis import api, store
from genea.analysis.models import AnalysisPage
from genea.cli import common
from genea.cli.app import analysis_app, app
from genea.collect import run
from genea.tools.base import ToolError


def _fail(exc: Exception) -> NoReturn:
    common.console.print(f"[red]{escape(str(exc))}[/red]")
    raise typer.Exit(1) from exc


def _with_tools(ctx: typer.Context, fn, *args):
    kb = common.open_kb(ctx)
    tools = common.open_tool_context(kb)
    try:
        return fn(tools, *args)
    except ToolError as exc:
        _fail(exc)
    finally:
        tools.conn.close()


def _print_page(result: AnalysisPage) -> None:
    console, c = common.console, result.counts
    console.print(f"[bold]{escape(result.name)}[/bold]  {result.scope.kind} {escape(result.scope.id)}  "
                  f"index: {result.index_state}")
    console.print(f"{c['error']} error(s), {c['needs_review']} to review, {c['info']} gap(s); "
                  f"{c['proposals']} proposal(s), {c['stale']} stale, {c['dismissed']} dismissed")
    if result.message:
        console.print(f"[yellow]{escape(result.message)}[/yellow]")
    table = Table("id", "severity", "person", "finding", "status")
    for f in result.findings:
        table.add_row(f.id, f.severity, escape(f.label), escape(f.message), f.status)
    console.print(table)
    console.print(f"page {result.page}/{result.pages} · report: {escape(result.report)}")


@app.command()
def analyze(
    ctx: typer.Context,
    kind: str = typer.Argument(..., help="person, family or branch"),
    target_id: str = typer.Argument(..., metavar="ID", help="A person id (tree.ged#@I12@) or, for family, a family id"),
    direction: str = typer.Option("both", help="For branch: ancestors, descendants or both"),
    depth: int = typer.Option(4, help="For branch: generations to walk (1-6)"),
) -> None:
    """Check a person, family or branch for conflicts and gaps and write a report. The tree is not changed."""
    _print_page(_with_tools(ctx, api.analyze, kind, target_id, direction, depth))


@analysis_app.command("list")
def list_command(ctx: typer.Context) -> None:
    """List the analyses of this knowledge base."""
    result = _with_tools(ctx, api.list_all)
    table = Table()
    table.add_column("name", no_wrap=True)
    for heading in ("scope", "errors", "review", "gaps", "proposals", "iterations"):
        table.add_column(heading, overflow="fold")
    for a in result.analyses:
        c = a.counts
        table.add_row(escape(a.name), f"{a.scope.kind} {escape(a.scope.id)}", str(c["error"]),
                      str(c["needs_review"]), str(c["info"]), str(c["proposals"]), str(a.iterations))
    common.console.print(table)


@analysis_app.command()
def show(ctx: typer.Context, name: str,
         severity: str | None = typer.Option(None, help="error, needs_review or info"),
         page: int = typer.Option(1, help="Page of findings")) -> None:
    """Show the findings of an analysis."""
    _print_page(_with_tools(ctx, api.read_analysis, name, severity, page))


@analysis_app.command()
def collect(ctx: typer.Context,
            person: str = typer.Argument(..., help="A Gramps id like I0386, or tree.ged#@I0386@"),
            tree: str | None = typer.Option(None, "--tree", metavar="GED",
                                            help="The KB-relative .ged; needed when the config maps several")) -> None:
    """Collect what the KB holds on one person: select documents and write reader jobs, then (once every job has a
    reading) build proposals and print the preview. Exit 3: readings are missing."""
    from genea.cli import grampscmds  # the injected test transport lives there

    kb = common.open_kb(ctx)
    try:
        result = run.collect_step(kb, person, tree, grampscmds.TRANSPORT, grampscmds.RUNNER)
    except ToolError as exc:
        _fail(exc)
    for line in result.lines:
        common.console.print(escape(line), highlight=False)
    if result.preview:
        common.console.print(escape(result.preview), highlight=False)
        common.console.print(f"Edit with `genea analysis withdraw|kind {result.name} ...`; "
                             f"write with `genea analysis apply {result.name}`.", highlight=False)
    if result.state == "waiting":
        raise typer.Exit(3)


@analysis_app.command()
def reading(ctx: typer.Context, name: str,
            file: str = typer.Argument(..., metavar="FILE", help="The reader's JSON answer")) -> None:
    """Validate a reader's JSON answer against its job and store it in readings/."""
    kb = common.open_kb(ctx)
    try:
        raw = Path(file).read_text(encoding="utf-8")
        job, errors = run.store_reading(kb, name, raw, Path(file).name)
    except (OSError, ToolError) as exc:
        _fail(exc)
    if errors:
        common.console.print(f"[red]Reading not stored{escape(f' (job {job})' if job else '')}:[/red]")
        for error in errors:
            common.console.print(f"  {escape(error)}", highlight=False)
        raise typer.Exit(1)
    common.console.print(f"Stored readings/{job}.")


@analysis_app.command()
def reread(ctx: typer.Context, name: str,
           target: str = typer.Argument(..., metavar="DOC_OR_JOB",
                                        help="A job number like 001, or the document path from the job file")) -> None:
    """After the document's .md was corrected: rebuild its job from the current .md and delete its reading; the next
    `collect` asks for that reading again."""
    kb = common.open_kb(ctx)
    try:
        job, deleted = run.reread(kb, name, target)
    except ToolError as exc:
        _fail(exc)
    common.console.print(f"Rebuilt jobs/{job}" + (f" and deleted readings/{job}" if deleted else "")
                         + "; run collect again and read it.", highlight=False)


def _edit(ctx: typer.Context, fn, name: str, *args):
    """withdraw/kind: a collect run needs no index, an analyze run does (its report checks the index)."""
    kb = common.open_kb(ctx)
    try:
        collect_run = store.load(kb, name).kind == "collect"
        if collect_run:
            return fn(SimpleNamespace(kb=kb), name, *args)
    except ToolError as exc:
        _fail(exc)
    return _with_tools(ctx, fn, name, *args)


def _reprint(ctx: typer.Context, name: str) -> None:
    """The preview again after an edit of a collect run."""
    kb = common.open_kb(ctx)
    try:
        if store.load(kb, name).kind == "collect":
            common.console.print(escape(run.preview_text(kb, name)), highlight=False)
    except ToolError as exc:
        _fail(exc)


@analysis_app.command()
def withdraw(ctx: typer.Context, name: str, proposal_id: str) -> None:
    """Withdraw a proposal; apply leaves it out."""
    common.console.print(escape(_edit(ctx, api.withdraw, name, proposal_id).message))
    _reprint(ctx, name)


@analysis_app.command()
def kind(ctx: typer.Context, name: str, proposal_id: str,
         note_kind: str = typer.Argument(..., help="todo or note")) -> None:
    """Set whether a proposed note is written as a TODO or as a plain note."""
    common.console.print(escape(_edit(ctx, api.set_note_kind, name, proposal_id, note_kind).message))
    _reprint(ctx, name)


@analysis_app.command()
def dismiss(ctx: typer.Context, name: str, finding_id: str,
            reason: str = typer.Option("", help="Why the finding is not a problem")) -> None:
    """Mark a finding as not a problem; it gets no CHECK note and stays dismissed on re-runs."""
    common.console.print(escape(_with_tools(ctx, api.dismiss, name, finding_id, reason).message))
