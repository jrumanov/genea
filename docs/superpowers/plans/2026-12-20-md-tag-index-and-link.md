# MD tag block: index facets and `tags link` Implementation Plan (spec rollout steps 5-6)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Index the tag block as facets so search and `documents_about` can filter and rank by tree id, role, doc type and place, and propose tree ids for quoted names.

**Architecture:** Three small tables filled in `_ingest_doc` from `genea.tags.parse_block`; `documents_about` and `search_documents` read them; `genea tags link` reuses `find_person`-style name matching plus date plausibility and rewrites only the lines the user confirmed. Index schema bump 3 -> 4 (user rebuilds the index).

**Tech Stack:** Python 3.12, sqlite3 + FTS5 + sqlite-vec (existing), typer, pytest.

**Spec:** `docs/superpowers/specs/2026-12-20-md-tag-block-design.md` (sections 3 `link`, 4 Index). Builds on `docs/superpowers/plans/2026-12-20-md-tag-block.md` (parser `genea.tags`, `tags check`).

## Global Constraints

- `SCHEMA_VERSION` becomes `"4"`; an old index must still give the existing "rebuild needed" behaviour of `connect`.
- Files without a block index exactly as today; a malformed block never fails indexing (status stays `ok`, `error_msg` = `tag block: <TagError text>`).
- Tree ids in a block are xrefs without `@` (`I0123`), matched as `@I0123@`; when several trees have that xref, rows are written for each (same as `tags check` warns).
- Generated summaries stay out of evidence (existing rule): facets attach to the file, never to `kind = 'summary'` chunks.
- `tags link` never writes without an explicit selection, never changes a `Review status:` line, never changes the transcription text.
- Place filters match the block's place reference text exactly (normalized); there is no place id table in the index yet.

## Review Focus

- A block whose person id exists in no tree is ignored by `documents_about` (no crash, no phantom hit) and still reported by `tags check`.
- A file that is both tagged for a person and text-linked appears once, tagged ranking first.
- Re-indexing a changed file replaces its facet rows (no duplicates, removed block leaves none).
- `tags link` on a name with two equally plausible tree persons proposes nothing and lists both.
- `tags link --apply` twice with the same selection changes nothing the second time.

---

### Task 1: Facet tables filled at index time

**Files:**
- Modify: `src/genea/index/db.py` (`SCHEMA_VERSION = "4"`, three tables), `src/genea/index/indexer.py` (`_ingest_doc`, `remove_file` cleanup via `ON DELETE CASCADE`)
- Test: `tests/test_index_tags.py`

**Interfaces:**
- Produces tables: `doc_tags(file_id INTEGER PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE, doc_type TEXT NOT NULL, source TEXT)`; `doc_people(file_id, ged_file TEXT, xref TEXT, ref TEXT NOT NULL, linked INTEGER NOT NULL, role TEXT NOT NULL, target INTEGER NOT NULL)` with index on `(ged_file, xref)`; `doc_places(file_id, ref TEXT NOT NULL, ref_norm TEXT NOT NULL, role TEXT)`; `doc_events(file_id, kind TEXT, date_from TEXT, date_to TEXT)`. For unlinked people `ged_file`/`xref` are NULL.
- Produces `def store_tags(conn, file_id: int, text: str) -> str | None` in `src/genea/index/tagindex.py` (returns the error message for a malformed block, else None).

- [ ] **Step 1: Write failing tests** (kb fixture + a `.md` with the spec example block using a real xref of the sample KB): `test_block_creates_facets` (doc_type, one `doc_people` row with `target=1`), `test_unlinked_name_has_null_xref`, `test_unknown_id_stored_unresolved_not_crash`, `test_no_block_no_rows`, `test_malformed_block_status_ok_with_message`, `test_reindex_replaces_rows`, `test_ambiguous_xref_rows_per_tree`.
- [ ] **Step 2: Run** `uv run pytest tests/test_index_tags.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** the schema and `store_tags`; call it from `_ingest_doc` after chunks are stored, only for `.md` files. Person rows are resolved against `persons` at ingest, so `persons` must be ingested first (GED files are already ordered before documents; check `scan_files` order and, if not, resolve in `rebuild_links` instead and say so in the commit message).
- [ ] **Step 4: Run tests.** Expected: PASS; also `uv run pytest tests/test_index_db.py tests/test_indexer.py -q`.
- [ ] **Step 5: Commit** `git commit -m "Index the tag block as facets (schema 4)"`.

### Task 2: `documents_about` uses tagged files first

**Files:**
- Modify: `src/genea/tools/mentions.py`, `src/genea/tools/models.py` (add `tagged: bool = False` and `roles: list[str] = []` to the per-file mention model)
- Test: `tests/test_mentions_tags.py`

**Interfaces:**
- Consumes: `doc_people` (Task 1).
- Produces: `documents_about(ctx, person_id, page)` unchanged signature; files with a `doc_people` row for the person come first with `tagged=True` and their roles, even when the text has no name match; the text-based rows follow, de-duplicated by file.

- [ ] **Step 1: Write failing tests**: `test_tagged_file_listed_without_name_in_text`, `test_tagged_ranks_before_text_match`, `test_file_in_both_listed_once`, `test_unresolved_id_ignored`, `test_role_reported`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** in `documents_about`: query tagged files first, merge with the existing grouped rows by file path; keep paging and the excluded-paths filter (`excluded_paths`) applied to both.
- [ ] **Step 4: Run** `uv run pytest tests/test_mentions.py tests/test_mentions_tags.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "documents_about ranks tagged files first"`.

### Task 3: Search filters

**Files:**
- Modify: `src/genea/tools/search.py` (`search_documents`), `src/genea/mcp_server.py`, `src/genea/agent/core.py` (pass-through parameters), `tests/test_mcp_server.py` (tool schema expectations if asserted)
- Test: `tests/test_search_tags.py`

**Interfaces:**
- Produces: `search_documents(ctx, query, k=8, per_file=1, doc_type: str | None = None, person_id: str | None = None, place: str | None = None) -> SearchResult`. `doc_type` matches the value or any child (`matrika` matches `birth certificate`); `person_id` uses `parse_person_id`; `place` matches `doc_places.ref_norm`.

- [ ] **Step 1: Write failing tests**: `test_filter_doc_type_parent_matches_children`, `test_filter_person`, `test_filter_place_normalized`, `test_filters_combine_with_and`, `test_filter_with_no_match_returns_empty_not_error`, `test_no_filters_unchanged`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** by restricting candidate chunk ids to files in the facet subquery before ranking; empty facet set short-circuits to an empty result.
- [ ] **Step 4: Run** `uv run pytest tests/test_search.py tests/test_search_compact.py tests/test_search_tags.py tests/test_mcp_server.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Search filters on doc type, person and place"`.

### Task 4: Link proposals

**Files:**
- Create: `src/genea/tags_link.py`, `tests/test_tags_link.py`

**Interfaces:**
- Consumes: `TagBlock`, `PersonRef` (`genea.tags`); `persons`/`events` tables; `normalize` from `genea.text`.
- Produces: `@dataclass(frozen=True) Proposal(path: str, ref: str, role: str, candidates: list[Candidate], chosen: Candidate | None)`, `@dataclass(frozen=True) Candidate(xref: str, ged_file: str, name: str, birth: str | None, score: float)`, and `propose_links(conn, path: Path, block: TagBlock) -> list[Proposal]`.
- Scoring: name-token match (as `find_person`); for `child`/`deceased`/target roles add closeness of the event year to the candidate's birth/death year; for `father`/`mother` require the candidate to be a parent of a linked or uniquely-chosen target in the same block. `chosen` is set only when exactly one candidate has the best score and it clears a fixed threshold constant `MIN_SCORE`.

- [ ] **Step 1: Write failing tests** (analysis fixture tree): `test_unique_name_and_date_chosen`, `test_two_equal_candidates_nothing_chosen`, `test_name_match_wrong_decade_not_chosen`, `test_parent_must_be_parent_of_target`, `test_already_linked_person_skipped`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** `propose_links`.
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Propose tree ids for quoted names"`.

### Task 5: `genea tags link`

**Files:**
- Modify: `src/genea/cli/tagcmds.py`, `src/genea/tags.py` (add `replace_person(text: str, ref: str, tree_id: str) -> str`)
- Test: `tests/test_cli_tags_link.py`

**Interfaces:**
- Consumes: `propose_links` (Task 4).
- Produces: `genea tags link PATH [--apply N[,N...]]`; without `--apply` it prints numbered proposals (`1. <file>: "Name" (role) -> I0123 Name b.1887 score`) and writes nothing; with `--apply 1,3` it rewrites only those quoted refs in the `People:` line to the id, keeping roles and `target`, and prints the changed files so the user can re-check them. Files with a human-set `Review status:` keep the line unchanged and are listed as "changed values, re-check".

- [ ] **Step 1: Write failing tests**: `test_link_lists_without_writing`, `test_apply_replaces_selected_only`, `test_apply_twice_is_noop`, `test_review_status_line_untouched`, `test_apply_unknown_number_exits_2`, `test_ambiguous_listed_not_appliable`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** `replace_person` (pure, string in/out, CRLF-safe) and the command; numbering is stable for the same input (sorted by path, then position in the block).
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all PASS.
- [ ] **Step 5: Commit** `git commit -m "Add genea tags link"`.

## Rollout note

After merge the user rebuilds the index (schema 4). Until then the old index is rejected by `connect` as it is today.

## Self-review

Spec coverage: Index facets (Task 1), `documents_about` exact-first (Task 2), filters (Task 3), `tags link` proposals and confirmed apply (Tasks 4-5). Gap by design: places are matched by reference text, because the index has no place id table; a place table is a later step. Names used across tasks: `store_tags`, `doc_tags/doc_people/doc_places/doc_events`, `propose_links`, `Proposal`, `Candidate`, `replace_person`.
