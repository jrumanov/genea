"""`genea tags check`: validate the tag block of transcription MD files against the vocabulary and the tree."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

import typer
from rich.markup import escape

from genea.cli import common
from genea.cli.app import app, tags_app
from genea.index.db import open_index
from genea.index.indexer import scan_files
from genea.kb import KnowledgeBase
from genea.tags import TagError, load_vocab, parse_block, validate
from genea.text import normalize


@dataclass(frozen=True)
class Finding:
    path: str
    line: int | None
    level: str  # "error" | "warn" | "info"
    message: str


def _xref(ref: str) -> str:
    return f"@{ref.strip('@')}@"


def check_files(kb: KnowledgeBase, conn: sqlite3.Connection, paths: list[Path]) -> list[Finding]:
    vocab = load_vocab(kb.meta_dir)
    findings: list[Finding] = []
    for path in paths:
        rel = kb.rel(path)
        try:
            block = parse_block(path.read_text(encoding="utf-8-sig"))
        except TagError as exc:
            findings.append(Finding(rel, exc.line_no, "error", str(exc)))
            continue
        if block is None:
            findings.append(Finding(rel, None, "info", "no tag block"))
            continue
        findings += [Finding(rel, None, "error", m) for m in validate(block, vocab)]
        for person in block.people:
            if person.linked:
                geds = [r[0] for r in conn.execute("SELECT ged_file FROM persons WHERE xref = ?", (_xref(person.ref),))]
                if not geds:
                    findings.append(Finding(rel, None, "error", f"person id {person.ref} is not in the tree"))
                elif len(geds) > 1:
                    findings.append(Finding(rel, None, "warn",
                                            f"person id {person.ref} exists in several trees: {', '.join(geds)}"))
            else:
                tokens = normalize(person.ref).split()
                rows = conn.execute("SELECT ged_file, xref FROM persons WHERE "
                                    + " AND ".join("names_norm LIKE ?" for _ in tokens),
                                    [f"%{t}%" for t in tokens]).fetchall() if tokens else []
                if len(rows) == 1:
                    findings.append(Finding(rel, None, "info",
                                            f"{person.ref!r} matches exactly one tree person: {rows[0][1].strip('@')}"))
    return findings


@tags_app.command("check")
def check(ctx: typer.Context, path: Path | None = typer.Argument(None, help="One .md file; default: every .md in the KB")) -> None:
    """Check the tag blocks of MD files; exit code 1 when any block has an error."""
    kb = common.open_kb(ctx)
    paths = [path] if path else [p for p, kind in scan_files(kb) if p.suffix.lower() == ".md"]
    conn = open_index(kb, common.get_embedder(kb))
    try:
        findings = check_files(kb, conn, paths)
    finally:
        conn.close()
    shown = [f for f in findings if f.level != "info"]
    for f in shown:
        where = f"{f.path}:{f.line}" if f.line else f.path
        common.console.print(f"[{'red' if f.level == 'error' else 'yellow'}]{f.level}[/] {escape(where)}: {escape(f.message)}")
    without = sum(1 for f in findings if f.message == "no tag block")
    common.console.print(f"{len(paths)} files, {len(paths) - without} with a block, "
                         f"{sum(f.level == 'error' for f in findings)} errors.")
    raise typer.Exit(1 if any(f.level == "error" for f in findings) else 0)


@tags_app.command("backfill")
def backfill(ctx: typer.Context, path: Path | None = typer.Argument(None, help="One .md file or folder; default: whole KB"),
             apply: bool = typer.Option(False, "--apply", help="Write the blocks (default: dry run)")) -> None:
    """Add a block derived from the register file name to MD files that have none (names only, no tree ids)."""
    import time

    from genea.tags_backfill import apply_block, derive_block

    kb = common.open_kb(ctx)
    if path is None:
        paths = [p for p, kind in scan_files(kb) if p.suffix.lower() == ".md"]
    elif path.is_dir():
        paths = sorted(path.rglob("*.md"))
    else:
        paths = [path]
    changed, log = [], []
    for p in paths:
        try:
            has = parse_block(p.read_text(encoding="utf-8-sig")) is not None
        except TagError:
            has = True  # a broken block is for `tags check`, never overwritten here
        if has or derive_block(p) is None:
            continue
        if not apply or apply_block(p):
            changed.append(p)
            log.append(kb.rel(p))
    verb = "added to" if apply else "would be added to"
    common.console.print(f"Tag block {verb} {len(changed)} of {len(paths)} files.")
    if apply and log:
        kb.logs_dir.mkdir(parents=True, exist_ok=True)
        (kb.logs_dir / f"tags_backfill_{time.strftime('%Y%m%d_%H%M%S')}.log").write_text("\n".join(log) + "\n", encoding="utf-8")


def image_keywords(conn: sqlite3.Connection) -> dict[str, int]:
    """Lowercased image keyword -> number of images, from the index."""
    import json
    counts: dict[str, int] = {}
    for (raw,) in conn.execute("SELECT keywords FROM images"):
        for word in {k.strip().lower() for k in json.loads(raw)}:
            counts[word] = counts.get(word, 0) + 1
    return counts


def _candidate(word: str, count: int) -> bool:
    """Looks like a document category: plain lowercase words, not a decade or year, not a system tag (`_x`)."""
    return count >= 5 and not word.startswith("_") and not any(c.isdigit() for c in word) \
        and word.replace(" ", "").isalpha()


@tags_app.command("vocab")
def vocab(ctx: typer.Context, add: str | None = typer.Option(None, "--add", help="Add an image tag as doc type")) -> None:
    """Show the doc type vocabulary against the image tags; the vocabulary must be a subset of them.

    Exit code 1 when a doc type is on no image. `--add TAG` extends .genea/vocab.yaml, only with an existing image tag."""
    from genea.tags import DEFAULT_ROLES
    from genea.tools.excluded import EXCLUDED_TAGS

    kb = common.open_kb(ctx)
    conn = open_index(kb, common.get_embedder(kb))
    try:
        tags = image_keywords(conn)
    finally:
        conn.close()
    if add is not None:
        word = add.strip().lower()
        if word in EXCLUDED_TAGS:
            common.console.print(f"[red]{escape(word)} is an excluded identity document, never a doc type.[/red]")
            raise typer.Exit(1)
        if word not in tags:
            common.console.print(f"[red]{escape(word)} is not an image tag: tag the images first.[/red]")
            raise typer.Exit(1)
        path = kb.meta_dir / "vocab.yaml"
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
        if word not in load_vocab(kb.meta_dir).doc_types:
            if "doc_types:" in text:
                text = text.replace("doc_types:", f"doc_types:\n  - {word}", 1)
            else:
                text = (text.rstrip("\n") + "\n" if text else "") + f"doc_types:\n  - {word}\n"
            path.write_text(text, encoding="utf-8")
        common.console.print(f"Doc type {escape(word)} is in the vocabulary ({tags[word]} images).")
        raise typer.Exit(0)
    types = sorted(load_vocab(kb.meta_dir).doc_types)
    missing = [t for t in types if t not in tags]
    for t in types:
        common.console.print(f"{'[red]no image[/red]' if t in missing else f'{tags[t]:>6} images'}  {escape(t)}")
    candidates = sorted(((w, n) for w, n in tags.items()
                         if w not in types and w not in EXCLUDED_TAGS and _candidate(w, n)), key=lambda x: -x[1])
    if candidates:
        common.console.print("Image tags not in the vocabulary (add with --add): "
                             + ", ".join(f"{escape(w)} ({n})" for w, n in candidates[:30]))
    if missing:
        common.console.print(f"[red]{len(missing)} doc types are on no image: tag images with them or remove them "
                             f"from vocab.yaml.[/red] Roles ({len(DEFAULT_ROLES)}) are not image tags.")
    raise typer.Exit(1 if missing else 0)
