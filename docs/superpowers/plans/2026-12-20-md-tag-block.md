# MD tag block Implementation Plan (spec rollout steps 1-4)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Parse, validate, write (via skills) and backfill the tag block in transcription MD files.

**Architecture:** A pure parser module `genea.tags` (no I/O beyond reading a file) is used by `genea tags check` and `genea tags backfill`. The vocabulary lives in `<kb>/.genea/vocab.yaml`, with built-in defaults when the file is missing. Index facets and `tags link` (spec rollout steps 5-6) are a separate plan.

**Tech Stack:** Python 3.12, typer, pytest, PyYAML if already a dependency (else a plain `key: value` reader).

**Spec:** `docs/superpowers/specs/2026-12-20-md-tag-block-design.md`

## Global Constraints

- Block sits directly under `Entry region:` (else under `Review status:`), blank line before and after.
- Keys: `Doc type`, `Event`, `People`, `Places`, `Source`, `Family`; `Doc type` is required; unknown key or malformed line is an error.
- Roles are a closed list: child, father, mother, spouse, groom, bride, godparent, witness, priest, registrar, informant, deceased, sender, recipient, resident, other.
- Doc types: `birth certificate|sobas|umrti`, `census`, `letters`, `kronika`, `school`, `certificate`, `court`, `religious`, `newspaper`, `other`.
- Dates ISO with precision: `1887-03-04`, `1887-03`, `1887`, `~1887`.
- Quoted name = not linked; extraction and backfill never invent ids.
- `backfill` is dry-run by default, never touches a file that already has a block, never changes a `Review status:` line.

## Review Focus

- Windows CRLF line endings and a UTF-8 BOM in an MD file parse the same as LF.
- A file with no block is reported by `check`, not as an error in the block parser (`parse_block` returns `None`).
- A name containing a comma or parenthesis inside quotes does not break `People`.
- Two trees with the same xref: `check` warns about ambiguity instead of picking one.
- `backfill --apply` run twice changes nothing the second time.

---

### Task 1: Parser and vocabulary

**Files:**
- Create: `src/genea/tags.py`, `tests/test_tags_parse.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) PersonRef(ref: str, linked: bool, role: str, target: bool)`
  - `@dataclass(frozen=True) TagBlock(doc_type: str, events: list[str], people: list[PersonRef], places: list[str], source: str | None, family: list[str])`
  - `parse_block(text: str) -> TagBlock | None` (None when no block; raises `TagError(line_no, message)` when malformed)
  - `render_block(block: TagBlock) -> str`
  - `load_vocab(meta_dir: Path) -> Vocab` with `Vocab.doc_types: frozenset[str]`, `Vocab.roles: frozenset[str]`
  - `validate(block: TagBlock, vocab: Vocab) -> list[str]` (problem messages)

- [ ] **Step 1: Write failing tests** in `tests/test_tags_parse.py`: `test_parse_spec_example` (the spec's example gives 4 people, first has `target` True and `linked` True, the quoted godparent `linked` False), `test_no_block_returns_none`, `test_crlf_and_bom`, `test_quoted_name_with_comma_and_paren`, `test_unknown_key_raises`, `test_render_roundtrip`, `test_validate_unknown_doc_type_and_role`, `test_parent_doc_type_accepted` (`matrika` alone is not valid, `birth certificate` is).
- [ ] **Step 2: Run** `uv run pytest tests/test_tags_parse.py -q`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement** `genea/tags.py` per the interfaces. Block starts at the first line starting with `Doc type:` and ends at the first blank line. Split `People` on commas outside quotes and parentheses.
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Add tag block parser and vocabulary"`.

### Task 2: `genea tags check`

**Files:**
- Create: `src/genea/cli/tagcmds.py`, `tests/test_cli_tags.py`
- Modify: `src/genea/cli/app.py` (add `tags_app`), `src/genea/cli/main.py` (import `tagcmds`)

**Interfaces:**
- Consumes: `parse_block`, `validate`, `load_vocab` (Task 1); the index `persons` table (`ged_file`, `xref`).
- Produces: `check_files(kb: KnowledgeBase, paths: list[Path]) -> list[Finding]` with `Finding(path: str, line: int | None, level: "error" | "warn" | "info", message: str)`; command `genea tags check [PATH]` (default: whole KB, all `.md`); exit code 1 when any error.

- [ ] **Step 1: Write failing tests** in `tests/test_cli_tags.py` using the `kb` fixture: `test_check_reports_unknown_doc_type`, `test_check_unknown_person_id_is_error` (`I9999` absent from index), `test_check_known_id_ok`, `test_check_file_without_block_is_info`, `test_check_quoted_name_matching_one_person_is_info`, `test_check_ambiguous_xref_warns`, `test_exit_code_one_on_error`.
- [ ] **Step 2: Run** `uv run pytest tests/test_cli_tags.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** `check_files` and the command. Match tree ids as `@<id>@` against `persons.xref`. Files already marked excluded in KB settings are skipped. Use the `ctx.obj`/`common.open_kb` pattern of `grampscmds.py`.
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Add genea tags check"`.

### Task 3: Extract skills write the block

**Files:**
- Modify: `.claude/skills/extract-register-record/SKILL.md`, `.claude/skills/extract-census-record/SKILL.md`, `.claude/skills/extract-generic-document/SKILL.md`

- [ ] **Step 1:** In each skill add a "Tag block (mandatory)" section after the entry region/review flag text: format from the spec, roles list, "quoted names only, never invent an id", and a check item "tag block present, `Doc type` from the vocabulary".
- [ ] **Step 2:** Verify with `uv run genea tags check` against an MD written by hand following the skill text (spec example). Expected: no errors.
- [ ] **Step 3: Commit** `git commit -m "Extract skills write the tag block"`.

### Task 4: `genea tags backfill`

**Files:**
- Modify: `src/genea/cli/tagcmds.py`
- Create: `src/genea/tags_backfill.py`, `tests/test_tags_backfill.py`

**Interfaces:**
- Consumes: `render_block`, `parse_block`.
- Produces: `derive_block(md_path: Path) -> TagBlock | None` from the file name only (`<YYYY_MM_DD>-<Surname>_<Given>[-<Surname2>_<Given2>]-<book>`): book `rodny_zaznam`/`rodny_krstny_zaznam` → `birth certificate` (role child), `svadobny_zaznam`/`sobasny_zaznam` → `marriage certificate` (groom, bride), `umrtny_zaznam` → `death certificate` (deceased); census-tagged files are not derivable (return None). Command `genea tags backfill [PATH] [--apply]`, log `tags_backfill_<time>.log` in the KB logs dir.

- [ ] **Step 1: Write failing tests**: `test_derive_birth`, `test_derive_marriage_two_targets`, `test_unknown_book_returns_none`, `test_apply_inserts_block_under_entry_region`, `test_apply_is_idempotent`, `test_existing_block_untouched`, `test_review_status_line_unchanged`, `test_dry_run_writes_nothing`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Names go in as quoted strings (`"Surname Given"`), event date as `<kind> <ISO date>` with missing date parts dropped.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all PASS.
- [ ] **Step 5: Commit** `git commit -m "Add genea tags backfill"`.

## Self-review

Spec coverage: block format, vocabulary, `check`, `backfill`, skill changes covered; index facets and `tags link` deliberately left to a second plan (rollout steps 5-6). Open spec questions (block position, multi-target, structured `Source`) are decided as in the spec's proposal: block under the region line, `target` allowed on both spouses, `Source` free text.
