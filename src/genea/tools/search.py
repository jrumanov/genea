"""Document and image search tools."""

from __future__ import annotations

import json
import re

import sqlite_vec

from genea.index.embed import EmbeddingError
from genea.ingest.docs import DOC_EXTS, extract_document
from genea.ingest.transcript import Segment, format_time
from genea.tags import in_tree, load_trees
from genea.text import PREFIX_MIN, match_span, normalize, snippet
from genea.tools.excluded import excluded_paths
from genea.tools.family import family_key
from genea.tools.base import ToolContext, ToolError, parse_person_id, person_id
from genea.viewer.links import build_link
from genea.tools.models import DocHit, DocumentText, ImageOut, ImageResult, SearchResult, SourceRef

RRF_K = 60
CANDIDATES = 100
FILTERED_CANDIDATES = 1000  # a filter drops candidates after ranking, so rank deeper


def _fts_query(text: str) -> str | None:
    """An FTS5 OR query of the words in `text`. Each word is a quoted phrase (a word never contains a quote, so
    no FTS syntax from the user's query survives); words of PREFIX_MIN+ characters become prefix queries."""
    tokens = re.findall(r"\w+", text)
    return " OR ".join(f'"{t}"*' if len(t) >= PREFIX_MIN else f'"{t}"' for t in tokens) or None


def _filtered_files(ctx: ToolContext, doc_type: str | None, person_id: str | None, place: str | None) -> set[int] | None:
    """File ids that satisfy every given tag filter (AND); None when no filter is given."""
    if not (doc_type or person_id or place):
        return None
    allowed: set[int] | None = None

    def narrow(ids: set[int]) -> None:
        nonlocal allowed
        allowed = ids if allowed is None else allowed & ids

    if doc_type:
        narrow({r[0] for r in ctx.conn.execute("SELECT file_id FROM doc_tags WHERE doc_type = ?",
                                               (doc_type.strip().lower(),))})
    if person_id:
        ged, xref = parse_person_id(ctx, person_id)
        trees = load_trees(ctx.kb.meta_dir)
        geds = [r[0] for r in ctx.conn.execute("SELECT DISTINCT ged_file FROM persons")] if trees else []
        narrow({r[0] for r in ctx.conn.execute(
            "SELECT d.file_id, f.path FROM doc_people d JOIN files f ON f.id = d.file_id "
            "WHERE d.xref = ? AND d.linked = 1", (xref,)) if in_tree(r[1], ged, trees, geds)})
    if place:
        narrow({r[0] for r in ctx.conn.execute("SELECT file_id FROM doc_places WHERE ref_norm = ?",
                                               (normalize(place),))})
    return allowed or set()


def search_documents(ctx: ToolContext, query: str, k: int = 8, per_file: int = 1, doc_type: str | None = None,
                     person_id: str | None = None, place: str | None = None) -> SearchResult:
    """Hybrid search: FTS5 (BM25) + vector KNN, merged with reciprocal rank fusion. Up to `k` files, each with up to
    its best `per_file` chunks as space allows: passages are cut around the match and, if needed, extra chunks and
    then the worst files are dropped so the whole result fits tool_output_chars (more_files/more_chunks count them)."""
    if not query.strip():
        raise ToolError("Give a search query.")
    k = max(1, min(k, 20))
    per_file = max(1, min(per_file, 5))
    allowed = _filtered_files(ctx, doc_type, person_id, place)
    candidates = CANDIDATES if allowed is None else FILTERED_CANDIDATES
    scores: dict[int, float] = {}
    fts = _fts_query(query)
    if fts:
        rows = ctx.conn.execute(
            "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts) LIMIT ?",
            (fts, candidates)).fetchall()
        for rank, row in enumerate(rows, start=1):
            scores[row[0]] = scores.get(row[0], 0.0) + 1 / (RRF_K + rank)
    note = None
    try:
        vector = ctx.embedder.embed([query])[0]
        rows = ctx.conn.execute(
            "SELECT chunk_id FROM chunks_vec WHERE embedding MATCH ? AND k = ? ORDER BY distance",
            (sqlite_vec.serialize_float32(vector), candidates)).fetchall()
        for rank, row in enumerate(rows, start=1):
            scores[row[0]] = scores.get(row[0], 0.0) + 1 / (RRF_K + rank)
    except EmbeddingError as exc:
        note = f"semantic search unavailable, used full-text search only: {exc}"
    ranked = sorted(scores.items(), key=lambda item: -item[1])
    file_of = _chunk_files(ctx, [chunk_id for chunk_id, _ in ranked])
    groups: dict[int, list[tuple[int, float]]] = {}  # file id -> its chunks, best first; files in rank order
    for chunk_id, score in ranked:
        if chunk_id in file_of:  # a vector row without a chunk row is skipped, not a KeyError
            groups.setdefault(file_of[chunk_id], []).append((chunk_id, score))
    if allowed is not None:
        groups = {fid: chunks for fid, chunks in groups.items() if fid in allowed}
    for path in excluded_paths(ctx.conn):
        row = ctx.conn.execute("SELECT id FROM files WHERE path = ?", (path,)).fetchone()
        if row:
            groups.pop(row[0], None)
    also = _fold_families(ctx, groups)
    chosen = [chunks[:per_file] for chunks in list(groups.values())[:k]]
    picked = [hit for chunks in chosen for hit in chunks]
    width = min(1500, max(200, (ctx.kb.settings.tool_output_chars - RESULT_OVERHEAD) // max(len(picked), 1) - 400))
    words = re.findall(r"\w+", normalize(query))  # the same words the FTS query is built from
    # short words ("sa", "v", "o") match almost anywhere and would pull the snippet away from the name
    needles = [w for w in words if len(w) >= PREFIX_MIN] or words
    hits = []
    for chunk_id, score in picked:
        row = ctx.conn.execute(
            "SELECT c.page, c.chunk_no, c.text, c.start_s, c.end_s, c.kind, f.path FROM chunks c "
            "JOIN files f ON f.id = c.file_id WHERE c.id = ?", (chunk_id,)).fetchone()
        shown = snippet(row["text"], needles, width)
        text, fitted = _fit(shown, width)
        # the hit carries the link; the result's `sources` repeat the citation without it
        source = SourceRef(file=row["path"], page=row["page"], chunk=row["chunk_no"], start_s=row["start_s"],
                           linked=False)
        found = match_span(row["text"], needles)
        link = build_link(row["path"], page=row["page"], chunk=row["chunk_no"], start_s=row["start_s"],
                          span=(found[0], found[1] - found[0]) if found else None)
        hits.append(DocHit(file=row["path"], page=row["page"], chunk=row["chunk_no"], start_s=row["start_s"],
                           link=link,
                           end_s=row["end_s"], kind=row["kind"], text=text, cut=fitted or shown != row["text"],
                           score=round(score, 4), source=source))
    first_chunk = {}
    for h in hits:
        first_chunk.setdefault(h.file, h)
    for h in first_chunk.values():
        h.also = also.get(h.file, [])
    result = SearchResult(query=query, hits=hits, note=note)
    # The width floor (200) cannot fit k=20 x per_file=5 passages; drop extra chunks of a file first, then whole
    # files, worst first, until the result fits and the tool runner never has to cut strings.
    while hits and len(_result_json(result, hits)) > ctx.kb.settings.tool_output_chars:
        counts: dict[str, int] = {}
        for h in hits:
            counts[h.file] = counts.get(h.file, 0) + 1
        drop = next((i for i in range(len(hits) - 1, -1, -1) if counts[hits[i].file] > 1), len(hits) - 1)
        del hits[drop]
    returned = {h.file for h in hits}
    result.hits = hits
    result.sources = [h.source for h in hits]
    result.more_files = len(groups) - len(returned)
    result.more_chunks = sum(len(chunks) for chunks in groups.values()) - len(hits)
    return result


def _fold_families(ctx: ToolContext, groups: dict[int, list[tuple[int, float]]]) -> dict[str, list[str]]:
    """Fold the files that are other sides of a better-ranked file's document into it (removed from `groups`).
    Returns the folded paths by the path of the file that stays."""
    paths: dict[int, str] = {}
    ids = list(groups)
    for i in range(0, len(ids), 500):
        batch = ids[i:i + 500]
        rows = ctx.conn.execute(f"SELECT id, path FROM files WHERE id IN ({','.join('?' * len(batch))})", batch)
        paths.update((r[0], r[1]) for r in rows)
    first_of: dict[str, int] = {}
    also: dict[str, list[str]] = {}
    for file_id in ids:
        if file_id not in paths:
            continue
        first = first_of.setdefault(family_key(paths[file_id]), file_id)
        if first != file_id:
            also.setdefault(paths[first], []).append(paths[file_id])
            del groups[file_id]
    return also


def _chunk_files(ctx: ToolContext, chunk_ids: list[int]) -> dict[int, int]:
    file_of: dict[int, int] = {}
    for i in range(0, len(chunk_ids), 500):
        batch = chunk_ids[i:i + 500]
        rows = ctx.conn.execute(f"SELECT id, file_id FROM chunks WHERE id IN ({','.join('?' * len(batch))})", batch)
        file_of.update((r[0], r[1]) for r in rows)
    return file_of


def _result_json(result: SearchResult, hits: list[DocHit]) -> str:
    """What the tool runner renders for `result` with these hits (worst case for the two counts: 3 digits each)."""
    probe = result.model_copy(update={"hits": hits, "sources": [h.source for h in hits],
                                      "more_files": 999, "more_chunks": 999})
    return probe.model_dump_json(exclude_none=True)


RESULT_OVERHEAD = 600  # characters of tool_output_chars kept for the other fields of a DocumentText
TRUNCATED = "\n…[truncated]"


def _json_len(text: str) -> int:
    """Characters `text` takes inside the tool's JSON output (quotes, backslashes and newlines are escaped)."""
    return len(json.dumps(text, ensure_ascii=False)) - 2


def _text_budget(ctx: ToolContext) -> int:
    """Document text larger than this would make the result exceed tool_output_chars, and the tool runner
    would then cut every string to 2,000 characters."""
    return max(ctx.kb.settings.tool_output_chars - RESULT_OVERHEAD, 200)


def _fit(text: str, budget: int) -> tuple[str, bool]:
    """The longest prefix of `text` (plus the truncation marker) whose escaped form fits `budget`."""
    if _json_len(text) <= budget:
        return text, False
    room = budget - _json_len(TRUNCATED)
    cut = text[:room]
    while cut and _json_len(cut) > room:
        cut = cut[:len(cut) - max(1, _json_len(cut) - room)]
    return cut + TRUNCATED, True


def _read_transcript(ctx: ToolContext, rel: str, segments: list[Segment], page: int | None,
                     start_s: float | None) -> DocumentText:
    if page is not None:
        raise ToolError(f"{rel} is a transcript and has no pages; use start_s (seconds) to read from a moment")
    start = 0.0 if start_s is None else start_s
    duration = max(s.end for s in segments)
    if start < 0 or start >= duration:
        raise ToolError(f"start_s must be between 0 and {duration:.0f} (the length of the recording in seconds)")
    budget = _text_budget(ctx)
    lines: list[str] = []
    used, first, next_start = 0, None, None
    for seg in segments:
        if seg.end <= start:
            continue
        line = f"[{format_time(seg.start)}] {seg.text}"
        cost = _json_len(line) + 2  # the line and its escaped newline
        if lines and used + cost > budget:
            next_start = seg.start
            break
        first = seg.start if first is None else first
        lines.append(line)
        used += cost
    return DocumentText(file=rel, start_s=first, next_start_s=next_start, text="\n".join(lines),
                        truncated=next_start is not None, sources=[SourceRef(file=rel, start_s=first)])


def read_document(ctx: ToolContext, path: str, page: int | None = None,
                  start_s: float | None = None) -> DocumentText:
    try:
        full_path = ctx.kb.resolve_inside(path)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    if not full_path.is_file() or full_path.suffix.lower() not in DOC_EXTS:
        raise ToolError(f"Not a readable document: {path} (use search_documents to find documents)")
    rel = ctx.kb.rel(full_path)
    if rel in excluded_paths(ctx.conn):
        raise ToolError(f"{rel} is an excluded identity document")
    extract = extract_document(full_path)
    if extract.segments:
        return _read_transcript(ctx, rel, extract.segments, page, start_s)
    if start_s is not None:
        raise ToolError(f"{rel} is not a transcript, so start_s does not apply (use page for PDFs)")
    pages = extract.pages if page is None else [p for p in extract.pages if p.number == page]
    if page is not None and not pages:
        raise ToolError(f"Page {page} was not found or has no text in {path}")
    text = "\n\n".join((f"[page {p.number}]\n" if p.number else "") + p.text for p in pages)
    text, truncated = _fit(text, _text_budget(ctx))  # before: text[:limit] overflowed and was cut to 2,000
    return DocumentText(file=rel, page=page, text=text, truncated=truncated,
                        sources=[SourceRef(file=rel, page=page)])


def find_images(ctx: ToolContext, person: str | None = None, place: str | None = None,
                year_from: int | None = None, year_to: int | None = None,
                text: str | None = None, limit: int = 20) -> ImageResult:
    where: list[str] = []
    params: list = []
    link_person: str | None = None
    if person:
        if "#" in person or person.strip().startswith("@"):
            ged, xref = parse_person_id(ctx, person)
            link_person = person_id(ged, xref)
            where.append("i.id IN (SELECT source_id FROM links WHERE source_kind = 'image' "
                         "AND person_ged_file = ? AND person_xref = ?)")
            params += [ged, xref]
        else:
            text = f"{person} {text or ''}"
    for value in (place, text):
        for token in normalize(value or "").split():
            where.append("i.search_norm LIKE ?")
            params.append(f"%{token}%")
    if year_from is not None:
        where.append("CAST(substr(i.date_taken, 1, 4) AS INTEGER) >= ?")
        params.append(year_from)
    if year_to is not None:
        where.append("CAST(substr(i.date_taken, 1, 4) AS INTEGER) <= ?")
        params.append(year_to)
    sql = ("SELECT i.*, f.path FROM images i JOIN files f ON f.id = i.file_id"
           + (" WHERE " + " AND ".join(where) if where else "")
           + " ORDER BY i.date_taken, f.path LIMIT ?")
    banned = excluded_paths(ctx.conn)
    rows = [r for r in ctx.conn.execute(sql, [*params, max(1, min(limit, 100)) + len(banned)])
            if r["path"] not in banned][:max(1, min(limit, 100))]
    images = [ImageOut(
        file=r["path"], sidecar=r["sidecar_path"], title=r["title"], description=r["description"],
        date_taken=r["date_taken"], keywords=json.loads(r["keywords"]),
        persons_shown=json.loads(r["persons_shown"]), place=r["place"],
        gps_lat=r["gps_lat"], gps_lon=r["gps_lon"], source=SourceRef(file=r["path"], person=link_person),
    ) for r in rows]
    return ImageResult(images=images, sources=[i.source for i in images])
