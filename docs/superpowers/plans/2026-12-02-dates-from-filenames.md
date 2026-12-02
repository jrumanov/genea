# Dates from Filenames Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One script that writes `EXIF:DateTimeOriginal` into JPEGs from the date prefix of their filenames, keeping dates the files already have.

**Architecture:** Standalone `scripts/dates_from_filenames.py` in the style of `scripts/tiff_to_jpeg.py`. A pure parser turns a filename into an EXIF date string; ExifTool (through `genea.exiftool.run_exiftool`) reads existing dates in bulk and writes in batches with read-back verification; `main` ties it together with dry run, log and summary.

**Tech Stack:** Python 3.12, ExifTool 13 (on PATH), `genea.exiftool`, pytest.

**Spec:** `docs/superpowers/specs/2026-12-02-dates-from-filenames-design.md`

## Global Constraints
- Prefix regex `^(\d{4})_(\d{2})_(\d{2})(~)?-`; a missing month/day (`00`) becomes `01`; time is always `12:00:00`; tag format `YYYY:MM:DD 12:00:00`.
- Only `EXIF:DateTimeOriginal` is written; files keep their modified time (`-P`) and are written in place (`-overwrite_original`).
- A file that already has a `DateTimeOriginal` keeps it unless `--overwrite`.
- JPEG only (`.jpg`/`.jpeg`, any case), recursive under `--root` (default `D:\Foto DB`); directories whose name starts with a dot (`.genea`, `.dtrash`) are skipped.
- No Immich code. Branch off `main`, one commit per PR (squash-only repo).

## Review Focus
- Invalid dates are skipped and reported, not written: month 13, `1915_00_05` (day without month), year `0000`, 31 June, 29 Feb in a non-leap year (Task 1 tests); 29 Feb in a leap year is valid.
- An empty or whitespace `DateTimeOriginal` counts as "no date" and is filled (Task 2 test).
- Non-ASCII file names and an uppercase `.JPG`/`.JPEG` extension work (Task 3 test).
- A JPEG without any EXIF segment gets one; a file ExifTool cannot write fails alone and the batch continues (Task 3 test).
- The file's modified time is unchanged after writing; `--dry-run` changes nothing, `--overwrite` replaces (Task 4 tests).

---

### Task 1: Filename parser
**Files:** Create `scripts/dates_from_filenames.py`, `tests/test_dates_from_filenames.py` (load the script with `importlib.util.spec_from_file_location`, as `tests/test_tiff_to_jpeg.py` does).

**Interfaces:**
- Produces: `class InvalidDate(ValueError)`; `parse_prefix(name: str) -> str | None` returning `"YYYY:MM:DD 12:00:00"`, `None` when the name has no date prefix, raising `InvalidDate` (message names the reason) for a prefix that is not a real date.

- [ ] **Step 1: Failing tests** (all with `parse_prefix`): `"1903_09_12-x.jpg"` -> `"1903:09:12 12:00:00"`; `"1915_02_00-x.jpg"` -> `"1915:02:01 12:00:00"`; `"1968_00_00-x.jpg"` -> `"1968:01:01 12:00:00"`; `"1910_00_00~-x.jpg"` -> `"1910:01:01 12:00:00"`; `"1942_07_00~-x.jpg"` -> `"1942:07:01 12:00:00"`; `"1975_11_07~-x.jpg"` -> `"1975:11:07 12:00:00"`; `"2024_02_29-x"` valid and `"2023_02_29-x"` raises; `None` for `"deni_0016.jpg"`, `"1968_00-x.jpg"`, `"1968_00_00x.jpg"` (no dash); `InvalidDate` for `"1915_13_01-x"`, `"1915_00_05-x"`, `"0000_01_01-x"`, `"1915_06_31-x"`.
- [ ] **Step 2:** Run `uv run pytest tests/test_dates_from_filenames.py -v`; expect FAIL (no module).
- [ ] **Step 3:** Implement `InvalidDate` and `parse_prefix` with `re` and `datetime.date` for validation.
- [ ] **Step 4:** Run; expect PASS.
- [ ] **Step 5:** `git checkout -b dates-from-filenames`; commit `feat: parse the date prefix of a filename`.

### Task 2: Discovery and existing dates
**Files:** Modify `scripts/dates_from_filenames.py`, `tests/test_dates_from_filenames.py`.

**Interfaces:**
- Produces: `find_jpegs(root: Path) -> list[Path]` (sorted, recursive, `.jpg`/`.jpeg` any case, skips directories whose name starts with `.`); `read_dates(paths: list[Path], exiftool: str) -> dict[Path, str | None]` (existing `DateTimeOriginal` as `"YYYY:MM:DD HH:MM:SS"`, `None` when missing, empty or only whitespace; reads in chunks of 200 through `run_exiftool` with `-json -DateTimeOriginal`, result keyed by the same `Path` objects passed in); `require_exiftool() -> str` (same behaviour as in `scripts/tiff_to_jpeg.py`: `SystemExit` with an install hint).

- [ ] **Step 1: Failing tests:** `test_find_jpegs_recursive_case_insensitive_skips_dot_dirs` (`a.jpg`, `s/B.JPEG`, `s/c.tif`, `.genea/d.jpg`, `.dtrash/e.jpg` -> first two); `test_read_dates` (exiftool-marked: three JPEGs made with Pillow, one with date, one with `-DateTimeOriginal=` empty written via `run_exiftool`, one without EXIF -> `{p1: "2016:07:15 15:01:27", p2: None, p3: None}`); `test_read_dates_more_than_one_chunk` (250 tiny JPEGs, all keys present); `test_require_exiftool_missing` (monkeypatch `shutil.which`).
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement; ExifTool's JSON `SourceFile` is matched back to the input paths with `Path` comparison (normalise slashes).
- [ ] **Step 4:** Run; expect PASS.
- [ ] **Step 5:** Commit `feat: find JPEGs and read existing dates`.

### Task 3: Batch writing with read-back
**Files:** Modify `scripts/dates_from_filenames.py`, `tests/test_dates_from_filenames.py`.

**Interfaces:**
- Consumes: `read_dates`.
- Produces: `write_dates(items: list[tuple[Path, str]], exiftool: str) -> dict[Path, Exception | None]` writes each file's own value with `-overwrite_original -P -DateTimeOriginal=<value>` in batches of 200 through one UTF-8 argument file per batch (builder's choice: `-execute` sections with `-common_args`, or one `run_exiftool` per file); after writing, reads every file back with `read_dates` and reports a mismatch as an `Exception` for that file; if a batch call raises, retries that batch file by file so one bad file fails alone. Value `None` for a file means success.

- [ ] **Step 1: Failing tests** (exiftool-marked): `test_write_dates_sets_value_and_keeps_mtime` (set mtime to a fixed past time with `os.utime`; after writing, value equal and `st_mtime` unchanged within 1 s); `test_write_dates_jpeg_without_exif`; `test_write_dates_non_ascii_name_and_uppercase_extension` (`Šťastná ľúbica.JPG`); `test_one_bad_file_fails_alone` (a file containing text bytes named `.jpg` plus two good files -> bad one has an `Exception`, good two are `None` and written); `test_write_dates_more_than_one_batch` (250 files).
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement `write_dates` as described; no extra tags are written.
- [ ] **Step 4:** Run; expect PASS.
- [ ] **Step 5:** Commit `feat: write DateTimeOriginal in verified batches`.

### Task 4: CLI, logging, summary
**Files:** Modify `scripts/dates_from_filenames.py`, `tests/test_dates_from_filenames.py`.

**Interfaces:**
- Consumes: Tasks 1-3.
- Produces: `main(argv: list[str] | None = None) -> int` with `--root` (default `Path(r"D:\Foto DB")`), `--dry-run`, `--overwrite`; log file `dates_from_filenames_<YYYYmmdd_HHMMSS>.log` in the current directory plus console; per file one log line (`updated`, `kept existing`, `no prefix` is counted only, `invalid: <reason>` and `FAILED` logged); final line `updated N, kept existing N (M differ from the filename date), no prefix N, invalid N, failed N (log: <path>)`; returns 1 if any failed, else 0. "Differ" means the existing value's year/month/day disagree with the filename's known parts (a `00` part is not compared). With `--dry-run` the same lines and counts are produced (`updated` means "would update") and nothing is written.

- [ ] **Step 1: Failing tests** (exiftool-marked, files in tmp folders, `monkeypatch.chdir(tmp_path)`): `test_main_writes_dates_and_counts` (full date, month-only, year-only `~`, no prefix, invalid `1915_13_01-x.jpg`, one with existing matching date -> read back values and exact summary line via `caplog`); `test_existing_date_is_kept_and_counted_as_differing` (existing 2022:04:16 vs prefix 2017_08_15 -> unchanged, "1 differ"); `test_overwrite_replaces_existing`; `test_dry_run_changes_nothing` (values unchanged, mtime unchanged, counts show would-update); `test_failure_returns_one` (monkeypatch `write_dates` to return an `Exception` for one file).
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement `main` (logging set up as in `scripts/tiff_to_jpeg.py`).
- [ ] **Step 4:** Run the file, expect PASS; then `uv run pytest -q`, expect no regressions.
- [ ] **Step 5:** Commit `feat: dates_from_filenames script with dry run and summary`.

### Task 5: Real-data check and docs
**Files:** Modify `README.md` (section "Dates from filenames": usage, the filling rules, keep-existing default, "rescan the library in Immich afterwards").

- [ ] **Step 1:** Copy about 12 real JPEGs to a scratch folder (full date, month-only, year-only, `~`, no prefix, one with an existing date that differs, one camera photo); run the script with `--dry-run`, then for real. Expected: no `FAILED`; the summary counts match what you picked.
- [ ] **Step 2:** `exiftool -DateTimeOriginal -FileModifyDate` on the copies before and after: dates as the rules say, modified times unchanged, existing dates untouched.
- [ ] **Step 3:** Add the README section; commit `docs: document dates_from_filenames`.
- [ ] **Step 4:** Tell the user the real run is theirs: `--dry-run` on `D:\Foto DB` (or on the `01 photos scanned` folders with `--root`), then for real, then rescan the library in Immich.

## Self-review
Spec coverage: prefix rules, fill-with-01 at noon, JPEG scope with dot directories skipped, keep-existing and `--overwrite`, `-P`, batches with fallback and read-back, dry run, log, summary, differ count, exit code: all mapped to tasks. Names match across tasks (`parse_prefix`, `InvalidDate`, `find_jpegs`, `read_dates`, `write_dates`, `require_exiftool`, `main`).
