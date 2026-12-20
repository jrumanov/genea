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
from genea.tags import TagError, load_trees, load_vocab, parse_block, tree_of, validate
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
    trees = load_trees(kb.meta_dir)
    all_geds = [r[0] for r in conn.execute("SELECT DISTINCT ged_file FROM persons")]
    findings: list[Finding] = []
    for path in paths:
        rel = kb.rel(path)
        tree = tree_of(rel, trees, all_geds)
        if trees and rel.replace("\\", "/").split("/", 1)[0] in trees and tree is None:
            findings.append(Finding(rel, None, "error", "trees.yaml names a tree that is not indexed"))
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
                if tree is not None:
                    if tree not in geds:
                        findings.append(Finding(rel, None, "error", f"person id {person.ref} is not in {Path(tree).name}"))
                elif not geds:
                    findings.append(Finding(rel, None, "error", f"person id {person.ref} is not in the tree"))
                elif len(geds) > 1:
                    findings.append(Finding(rel, None, "warn",
                                            f"person id {person.ref} exists in several trees: {', '.join(geds)}"))
            else:
                tokens = normalize(person.ref).split()
                rows = conn.execute("SELECT ged_file, xref FROM persons WHERE "
                                    + " AND ".join("names_norm LIKE ?" for _ in tokens),
                                    [f"%{t}%" for t in tokens]).fetchall() if tokens else []
                rows = [r for r in rows if tree is None or r[0] == tree]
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


def _image_index(conn: sqlite3.Connection) -> dict[str, list[tuple[str, list[str]]]]:
    """Folder (KB-relative) -> [(image stem, keywords)]."""
    import json
    from pathlib import PurePosixPath

    by_dir: dict[str, list[tuple[str, list[str]]]] = {}
    for row in conn.execute("SELECT f.path, i.keywords FROM images i JOIN files f ON f.id = i.file_id"):
        path = PurePosixPath(row["path"])
        by_dir.setdefault(str(path.parent), []).append((path.stem, json.loads(row["keywords"])))
    return by_dir


def _counterparts(kb: KnowledgeBase, md: Path, by_dir: dict) -> list[list[str]]:
    """Keywords of the images that belong to the MD (same folder, same stem or `<stem>_...`)."""
    from pathlib import PurePosixPath

    rel = PurePosixPath(kb.rel(md))
    from genea.tags_backfill import is_counterpart

    return [kws for stem, kws in sorted(by_dir.get(str(rel.parent), [])) if is_counterpart(rel.stem, stem)]


@tags_app.command("backfill")
def backfill(ctx: typer.Context, path: Path | None = typer.Argument(None, help="One .md file or folder; default: whole KB"),
             apply: bool = typer.Option(False, "--apply", help="Write the blocks (default: dry run)")) -> None:
    """Add a block to MD files that have none: from the file name (register records) and from the tags of the
    image next to the MD (doc type, people as quoted names). Never writes tree ids."""
    import time

    from genea.tags_backfill import apply_block, derive

    kb = common.open_kb(ctx)
    if path is None:
        paths = [p for p, kind in scan_files(kb) if p.suffix.lower() == ".md"]
    elif path.is_dir():
        paths = sorted(path.rglob("*.md"))
    else:
        paths = [path]
    vocab = load_vocab(kb.meta_dir)
    conn = open_index(kb, common.get_embedder(kb))
    try:
        by_dir = _image_index(conn)
    finally:
        conn.close()
    changed, log, counts = [], [], {}
    for p in paths:
        try:
            has = parse_block(p.read_text(encoding="utf-8-sig")) is not None
        except TagError:
            has = True  # a broken block is for `tags check`, never overwritten here
        if has:
            continue
        result = derive(p, _counterparts(kb, p, by_dir), vocab)
        counts[result.source] = counts.get(result.source, 0) + 1
        if result.block is None:
            continue
        if not apply or apply_block(p, result.block):
            changed.append(p)
            log.append(f"{kb.rel(p)}\t{result.source}")
    verb = "added to" if apply else "would be added to"
    detail = ", ".join(f"{n} from {k}" for k, n in sorted(counts.items()) if k in ("name", "image", "image (first of several)", "name+image"))
    skipped = ", ".join(f"{n} {k}" for k, n in sorted(counts.items()) if k in ("excluded", "none"))
    common.console.print(f"Tag block {verb} {len(changed)} of {len(paths)} files ({detail or 'none'}).")
    if skipped:
        common.console.print(f"Skipped: {skipped} (none = no doc-type tag on an image, or no image).")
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


@tags_app.command("link")
def link(ctx: typer.Context, path: Path = typer.Argument(..., help="One .md file or a folder"),
         apply: str | None = typer.Option(None, "--apply", help="Numbers of the proposals to write, e.g. 1,3")) -> None:
    """Propose tree ids for the quoted names of tag blocks; write only the proposals you select with --apply."""
    from genea.tags import replace_person
    from genea.tags_link import propose_links

    kb = common.open_kb(ctx)
    files = sorted(path.rglob("*.md")) if path.is_dir() else [path]
    conn = open_index(kb, common.get_embedder(kb))
    proposals = []
    trees = load_trees(kb.meta_dir)
    try:
        geds = [r[0] for r in conn.execute("SELECT DISTINCT ged_file FROM persons")]
        for f in files:
            try:
                block = parse_block(f.read_text(encoding="utf-8-sig"))
            except TagError:
                continue  # for `tags check`
            if block is not None:
                proposals += propose_links(conn, f, block, tree_of(kb.rel(f), trees, geds))
    finally:
        conn.close()
    for n, p in enumerate(proposals, start=1):
        if p.chosen:
            c = p.chosen
            common.console.print(f"{n}. {escape(kb.rel(Path(p.path)))}: \"{escape(p.ref)}\" ({p.role}) -> "
                                 f"{c.xref} {escape(c.name)} b.{escape(c.birth or '?')} score {c.score}")
        else:
            others = ", ".join(f"{c.xref} {c.name} ({c.score})" for c in p.candidates[:4]) or "no candidate"
            common.console.print(f"[dim]{n}. {escape(kb.rel(Path(p.path)))}: \"{escape(p.ref)}\" ({p.role}) "
                                 f"not decided: {escape(others)}[/dim]")
    if apply is None:
        raise typer.Exit(0)
    try:
        numbers = [int(x) for x in apply.split(",") if x.strip()]
    except ValueError:
        numbers = [0]
    if not numbers or any(not 1 <= n <= len(proposals) or proposals[n - 1].chosen is None for n in numbers):
        common.console.print("[red]--apply needs numbers of proposals with a chosen person.[/red]")
        raise typer.Exit(2)
    changed: dict[str, str] = {}
    for n in numbers:
        p = proposals[n - 1]
        text = changed.get(p.path) or Path(p.path).read_text(encoding="utf-8-sig")
        changed[p.path] = replace_person(text, p.ref, p.chosen.xref)
    for file_path, text in changed.items():
        Path(file_path).write_text(text, encoding="utf-8", newline="")
        reviewed = "Review status: reviewed" in text
        common.console.print(f"Written {escape(kb.rel(Path(file_path)))}"
                             + (" (reviewed file: re-check the changed values)" if reviewed else ""))


@tags_app.command("relatives")
def relatives(ctx: typer.Context, path: Path = typer.Argument(..., help="One .md file or a folder"),
              apply: bool = typer.Option(False, "--apply", help="Write the relatives into the People lines")) -> None:
    """Add tree relatives to register records: parents of the child (birth), of groom and bride (marriage), parents
    or spouse of the deceased (death). Dry run unless --apply."""
    from genea.tags_parents import add_relatives, relatives_to_add, targets

    kb = common.open_kb(ctx)
    files = sorted(path.rglob("*.md")) if path.is_dir() else [path]
    trees = load_trees(kb.meta_dir)
    conn = open_index(kb, common.get_embedder(kb))
    changed = 0
    try:
        geds = [r[0] for r in conn.execute("SELECT DISTINCT ged_file FROM persons")]
        for f in files:
            text = f.read_text(encoding="utf-8-sig")
            try:
                block = parse_block(text)
            except TagError:
                continue
            tree = tree_of(kb.rel(f), trees, geds)
            if block is None or tree is None or not targets(block):
                continue
            new = add_relatives(text, block, relatives_to_add(conn, block, tree))
            if new == text:
                continue
            changed += 1
            common.console.print(f"{'Written' if apply else 'Would add to'} {escape(kb.rel(f))}")
            if apply:
                f.write_text(new, encoding="utf-8", newline="")
    finally:
        conn.close()
    common.console.print(f"{changed} file(s) {'changed' if apply else 'would change'}.")
