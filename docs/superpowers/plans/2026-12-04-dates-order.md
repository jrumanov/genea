# dates_from_filenames: filename order within a date — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give files that share a filename date distinct times that follow filename order (series get a minute, parts a second), always override existing dates, write only what differs, and never alter anything but DateTimeOriginal.

**Architecture:** A pure `assign_times` ranks all prefixed files together. `write_dates` keeps ExifTool's `_original` backup, compares a before/after snapshot (all tags except the date, plus `ImageDataMD5`) and reverts on any difference. `main` writes only where the existing value differs from the target and pushes only written files to Immich unless `--date-resync`.

**Tech Stack:** Python, ExifTool, httpx, pytest, Pillow (tests). Everything in `scripts/dates_from_filenames.py`, tests in `tests/test_dates_from_filenames.py`.

**Spec:** `docs/superpowers/specs/2026-12-04-dates-order-design.md`

## Global Constraints

- Base time `12:00:00`; series = one minute, parts = one second; clamp to `23:59:59` after 720 minutes in a day.
- Series = name after the date prefix, cut after its first run of digits; no digits = own series.
- Undated files are never written.
- File names are never changed; only `DateTimeOriginal` may change; image data hash must be equal.
- Immich call sends only `dateTimeOriginal`.
- Flag names: `--date-resync` (new), `--overwrite` removed.

## Review Focus

- A stale `<name>.jpg_original` left by a crashed run: the write must not fail on it or lose data.
- Non-ASCII file names and `.JPG` extension with the backup/restore path.
- A read-only file: fails alone, is not reverted wrongly, other files continue.
- A file with no EXIF block at all (ExifTool creates one): other tags equal, hash equal.
- A day with more than 720 series and a series with exactly 60 / 61 files (minute boundaries).

---

### Task 1: Time assignment

**Files:**
- Modify: `scripts/dates_from_filenames.py` (new functions after `parse_prefix`)
- Test: `tests/test_dates_from_filenames.py`

**Interfaces:**
- Consumes: `parse_prefix(name) -> str | None`, `InvalidDate`.
- Produces: `series_key(name: str) -> str` (prefix + rest cut after its last digit run, extension dropped) and `assign_times(files: list[Path]) -> dict[Path, str]` (only files with a valid prefix; value `"YYYY:MM:DD HH:MM:SS"`; logs a warning when clamping).

- [ ] **Step 1: Write failing tests** in `tests/test_dates_from_filenames.py`: `test_series_key` (parametrized: `2000_02_03-deni_0541aa.jpg`→`2000_02_03-deni_0541`, `2000_02_03-jakub_004.jpg`→`2000_02_03-jakub_004`, `2000_02_03-adresa.jpg`→`2000_02_03-adresa`, `1910_00_00~-x_12b_copy.jpg`→`1910_00_00~-x_12`); `test_assign_times_parts_and_series` (`deni_0541aa/ab/b`, `jakub_004` in different folders → `12:00:00`, `12:00:01`, `12:00:02`, `12:01:00`); `test_adding_a_part_does_not_move_other_series` (adds `deni_0541ac`, `jakub_004` stays `12:01:00`); `test_series_of_61_takes_two_minutes` (next series at `12:02:00`; 60 files → next at `12:01:00`); `test_unknown_month_sorts_before_real_jan_1` (`1968_00_00-a_1` before `1968_01_01-a_1`, both 1968:01:01); `test_undated_and_invalid_files_are_skipped`; `test_overflow_clamps_to_235959_and_warns` (721 single-file series).
- [ ] **Step 2: Run** `uv run pytest tests/test_dates_from_filenames.py -k "series or assign" -v` → FAIL (names undefined).
- [ ] **Step 3: Implement** both functions. Group by base value from `parse_prefix`; sort series by `series_key` then files by name; minute offset accumulates `ceil(n/60)` per series.
- [ ] **Step 4: Run** the same command → PASS.
- [ ] **Step 5: Commit** `git add scripts tests && git commit -m "Assign one-minute series blocks and one-second parts within a date"`

### Task 2: Verified write

**Files:**
- Modify: `scripts/dates_from_filenames.py` (`_write_one`, `write_dates`; new `snapshot_files`, `MetadataChanged`)
- Test: `tests/test_dates_from_filenames.py`

**Interfaces:**
- Produces: `snapshot_files(paths: list[Path], exiftool: str) -> dict[Path, dict[str, object]]` (`exiftool -json -a -G1 -s -ImageDataMD5`, minus `DateTimeOriginal`, derived sub-second date tags, and the File, ExifTool, Composite groups); `class MetadataChanged(RuntimeError)`; `write_dates(items, exiftool, workers=1)` keeps its signature and result meaning, now also `MetadataChanged` for a reverted file.

- [ ] **Step 1: Write failing tests**: a helper builds a JPEG with EXIF (Make, GPS), XMP, IPTC, comment and ICC using ExifTool; `test_write_changes_only_the_date` (snapshot equal before/after, name equal, mtime kept, no `_original` left); `test_corrupting_write_is_reverted` (monkeypatch `_write_one` and the batch call so ExifTool also sets `-Make=X`; file is byte-equal to the original afterwards, result is `MetadataChanged`, log has `REVERTED`); `test_stale_backup_does_not_block_write`; `test_file_without_exif_block`; `test_non_ascii_name_uppercase_extension_with_backup`; update `test_write_dates_*` and `test_one_bad_file_fails_alone` for the backup behavior.
- [ ] **Step 2: Run** `-k "write"` → FAIL.
- [ ] **Step 3: Implement**: drop `-overwrite_original` (keep `-P`), delete any stale `<name>_original` first, snapshot before the batch and after it, on equal delete the backup, on difference `os.replace(backup, path)` and report `MetadataChanged("REVERTED: <differing tags>")`. The read-back of `DateTimeOriginal` stays.
- [ ] **Step 4: Run** `-k "write"` → PASS.
- [ ] **Step 5: Commit** `git commit -am "Verify that only DateTimeOriginal changes and revert otherwise"`

### Task 3: Diff-only runs, override, resync

**Files:**
- Modify: `scripts/dates_from_filenames.py` (`main`, `push_to_immich` call, module docstring, remove `--overwrite`, add `--date-resync`)
- Test: `tests/test_dates_from_filenames.py`

**Interfaces:**
- Consumes: `assign_times`, verified `write_dates`, `read_dates`.

- [ ] **Step 1: Update/write tests**: replace `test_existing_date_is_kept_and_counted_as_differing` and `test_overwrite_replaces_existing` with `test_existing_date_is_replaced_and_old_value_logged` (log contains `old -> new`); add `test_unchanged_file_is_not_rewritten` (second run writes 0, mtime and bytes equal); `test_new_file_in_series_writes_only_changed_files`; `test_undated_files_never_written_and_counted`; `test_dry_run_changes_nothing` still passes; `test_immich_pushes_only_written_files` and `test_date_resync_pushes_all_dated_files` (stub `push_to_immich`); `test_overwrite_flag_is_gone`; adapt the IPTC test.
- [ ] **Step 2: Run** the file → FAIL where expected.
- [ ] **Step 3: Implement** in `main`: `targets = assign_times(files)`; `to_write` = files whose existing value differs from target; log `old -> new`; Immich dict is the written files, or all of `targets` (existing value or target when failed excluded) with `--date-resync`. Summary line reports written, unchanged, undated, invalid, reverted, failed. Update the docstring examples.
- [ ] **Step 4: Run** `uv run pytest tests/test_dates_from_filenames.py -v` → all PASS.
- [ ] **Step 5: Manual check** `uv run python scripts/dates_from_filenames.py --dry-run` against `D:\Foto DB`, then on a copy of a few folders: read the log, confirm series ordering and `old -> new`. Run without `--dry-run` only after you approve the dry-run log.
- [ ] **Step 6: Commit** `git commit -am "Write only changed dates, always override, add --date-resync"`

---

Self-review: every section of the spec maps to a task (time layout → 1, safety → 2, override/diff-only/undated/Immich/flags → 3). Names match across tasks (`series_key`, `assign_times`, `snapshot_files`, `MetadataChanged`, `--date-resync`).
