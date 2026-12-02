# TIFF to JPEG Batch Conversion Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One script that converts every TIFF under a root to a metadata-preserving JPEG and moves the original TIFF to a mirror tree.

**Architecture:** Standalone `scripts/tiff_to_jpeg.py` (Pillow for pixels, ExifTool subprocess for metadata). Small functions: find, convert, copy metadata, verify, move, and a `main` loop with per-file error isolation.

**Tech Stack:** Python 3.12, Pillow, ExifTool 13 (on PATH), pytest.

**Spec:** `docs/superpowers/specs/2026-12-02-tiff-to-jpeg-design.md`

## Global Constraints
- JPEG quality `95`, dimensions identical to the TIFF.
- Defaults: `--root "D:\Foto DB"`, `--dest "D:\Foto DB TIFF originals"`.
- Never overwrite or delete an original; move only after verification passes.
- Metadata copied with `-tagsFromFile src -all:all -icc_profile`; descriptions/captions verified.
- Branch off `main`, one commit per PR (squash-only repo).

## Review Focus
- Uppercase `.TIF`/`.TIFF` extensions are found (Task 1 test).
- Files under `--dest` (if inside root) are not re-processed (Task 1 test).
- Non-ASCII (Czech/Slovak) captions and folder names survive (Task 2 test).
- 16-bit and CMYK TIFFs convert to 8-bit RGB without crashing (Task 2 test).
- A TIFF whose destination file already exists is not overwritten; the run reports a failure (Task 3 test).

---

### Task 1: Discovery and path mapping
**Files:** Create `scripts/tiff_to_jpeg.py`, `tests/test_tiff_to_jpeg.py` (load the script with `importlib.util.spec_from_file_location`).

**Interfaces:**
- Produces: `find_tiffs(root: Path, exclude: Path | None = None) -> list[Path]` (sorted, recursive, case-insensitive `.tif`/`.tiff`, skips anything under `exclude`); `dest_path(tiff: Path, root: Path, dest: Path) -> Path`.

- [ ] **Step 1: Failing tests** `test_find_tiffs_recursive_case_insensitive` (a.tif, sub/B.TIFF, sub/c.jpg -> first two only), `test_find_tiffs_skips_exclude_dir` (dest inside root), `test_dest_path_mirrors_relative` (`root/a/b.tif` -> `dest/a/b.tif`).
- [ ] **Step 2:** Run `uv run pytest tests/test_tiff_to_jpeg.py -v`; expect FAIL (no module).
- [ ] **Step 3:** Implement the two functions with `os.walk` and `Path.relative_to`.
- [ ] **Step 4:** Run tests; expect PASS.
- [ ] **Step 5:** `git checkout -b tiff-to-jpeg`; commit `feat: find TIFFs and map destination paths`.

### Task 2: Convert, copy metadata, verify
**Files:** Modify `scripts/tiff_to_jpeg.py`, `tests/test_tiff_to_jpeg.py`.

**Interfaces:**
- Produces: `require_exiftool() -> str` (path; raises `SystemExit` with an install hint if missing); `convert(tiff: Path, jpg: Path) -> None` (8-bit RGB, quality 95, same size); `copy_metadata(tiff: Path, jpg: Path, exiftool: str) -> None` (raises `RuntimeError` on nonzero exit); `verify(tiff: Path, jpg: Path, exiftool: str) -> None` (raises `ValueError` naming the problem: unopenable, size mismatch, a non-empty `ImageDescription` / `Caption-Abstract` / `XMP-dc:Description` differs or is missing, or `XMP-mwg-rs:RegionList` lost).

- [ ] **Step 1: Failing tests** (fixtures build TIFFs with Pillow and add metadata with exiftool; skip if exiftool is missing): `test_convert_same_size_quality95`, `test_convert_16bit_and_cmyk` (modes `I;16`, `CMYK`), `test_metadata_roundtrip_unicode_caption` (all three description fields = "Fábik, Žilina"; verify passes), `test_verify_fails_on_missing_caption` (strip caption from JPEG -> `ValueError`), `test_verify_fails_on_lost_face_region`, `test_require_exiftool_missing` (monkeypatch `shutil.which` -> `SystemExit`).
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement. `convert`: `Image.open`, scale 16-bit to 8-bit, convert to RGB, `save(quality=95, subsampling=0)`, no Pillow EXIF. `copy_metadata`: `exiftool -overwrite_original -tagsFromFile <tiff> -all:all -icc_profile <jpg>` via `subprocess.run` (UTF-8 safe). Do not rotate pixels; the Orientation tag is copied as is.
- [ ] **Step 4:** Run; expect PASS.
- [ ] **Step 5:** Commit `feat: convert TIFF to JPEG with metadata and verification`.

### Task 3: Per-file pipeline, CLI, logging
**Files:** Modify `scripts/tiff_to_jpeg.py`, `tests/test_tiff_to_jpeg.py`.

**Interfaces:**
- Consumes: Tasks 1-2 functions.
- Produces: `process(tiff: Path, root: Path, dest: Path, exiftool: str, dry_run: bool) -> str` returning `"converted"` or `"skipped"`, raising on failure; `main(argv: list[str] | None = None) -> int` (0 all ok, 1 any failure); log file `tiff_to_jpeg_<YYYYmmdd_HHMMSS>.log` in the current directory plus console output.

- [ ] **Step 1: Failing tests** `test_main_converts_and_moves` (JPEG at the TIFF's old path, TIFF under dest with the same relative path, summary counts), `test_dry_run_changes_nothing`, `test_existing_jpg_is_skipped` (TIFF untouched), `test_failure_keeps_tiff_and_removes_partial_jpg` (monkeypatch `verify` to raise; exit code 1; other files still processed), `test_move_never_overwrites` (dest file exists -> failure, TIFF kept, JPEG removed).
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement `process` in spec order (skip check, convert, copy, verify, existence check, `shutil.move`) with cleanup in `except`; `main` with argparse `--root --dest --dry-run`, excluding dest when it is under root, and a converted/skipped/failed summary.
- [ ] **Step 4:** Run the file, expect PASS; then `uv run pytest -q` for regressions.
- [ ] **Step 5:** Commit `feat: batch TIFF to JPEG script with dry run and logging`.

### Task 4: Real-data check and docs
**Files:** Modify `README.md` (short "Convert TIFF scans to JPEG" section: usage, and a note to rebuild the genea index afterwards).

- [ ] **Step 1:** Copy 3 real TIFFs (one with captions, one with face regions) to a scratch folder; run `uv run python scripts/tiff_to_jpeg.py --root <scratch> --dest <scratch_dest> --dry-run`, then again without `--dry-run`. Expected summary: `converted 3, skipped 0, failed 0`.
- [ ] **Step 2:** Run `exiftool -a -G1 -s` on an original (now in dest) and on its JPEG; confirm captions and face regions match.
- [ ] **Step 3:** Add the README section; commit `docs: document TIFF to JPEG script`.
- [ ] **Step 4:** Tell the user the real run is theirs: `--dry-run` first, then the real run, then rebuild the genea index.

## Self-review
Spec coverage: discovery, quality and size, metadata and captions, verification, mirror-path move, no overwrite, dry run, log, exit code, exiftool check, tests: all mapped to tasks. Names are consistent across tasks.
