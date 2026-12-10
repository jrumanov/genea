# Matrika Entry Regions Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Write a labelled box per person into matrika images (XMP-MP region), generated from an `Entry region:` line in each `.md`, so digiKam shows where the entry sits and Immich ignores it.

**Architecture:** A new script `scripts/write_entry_regions.py` (same style as `png_to_jpeg.py`: argparse, log file, per-file error isolation) reads each `.md`, takes the rectangle from its `Entry region:` line and the names from the file name, and writes `XMP-MP:RegionInfoMP` with ExifTool. The `extract-register-record` skill learns to write that line. The genea reader is not changed; one test pins that it ignores MP boxes.

**Tech Stack:** Python 3, ExifTool 13.59 (via `genea.exiftool.run_exiftool`), pytest.

**Spec:** `docs/superpowers/specs/2026-12-10-matrika-entry-regions-design.md`

## Global Constraints

- Schema is `XMP-MP:RegionInfoMP` (`Regions` list of `PersonDisplayName` + `Rectangle`). No MWG region is ever written, changed or removed.
- `Rectangle` is `left, top, width, height`, fractions of the page, top-left origin, written as `"0.2, 0.4, 0.6, 0.1"`. In ExifTool struct syntax each comma inside the value is escaped as `|,` (verified in the spike); `|`, `{`, `}`, `[`, `]` also need escaping.
- MD line format, directly under the review flag: `Entry region: x=0.12 y=0.40 w=0.55 h=0.06` (a trailing note such as `(approx)` or `(top-left, fraction of the page)` is allowed).
- A couple: one rectangle, two regions (one per name), same rectangle.
- Dry run is the default; `--apply` writes. Log file `write_entry_regions_<timestamp>.log` in the cwd, like the other scripts.
- PDFs and missing images are skipped and reported. Pixels are never changed.
- File name convention: `<YYYY_MM_DD>-<Surname>_<Given>[-<Surname2>_<Given2>]-<book>[_<suffix>].<ext>`; books: `rodny_zaznam`, `rodny_krstny_zaznam`, `svadobny_zaznam`, `sobasny_zaznam`, `umrtny_zaznam`.

## Review Focus

- Names or paths with diacritics, spaces, commas or `|`: values must round-trip through ExifTool unchanged (Task 2 test).
- Rectangle outside the page (`x+w>1`, negative, non-numeric): that file fails with a clear message, others continue (Task 1 test).
- Two `Entry region:` lines in one `.md`: ambiguous, file fails, nothing written (Task 1 test).
- Re-running after `--apply`: no write, reported as `unchanged` (Task 2 test).
- Image already has MP regions that are not ours, or MWG face regions: foreign MP list is reported and left alone; faces survive byte for byte in value (Task 2 tests).
- `.md` with CRLF line endings or a UTF-8 BOM parses the same (Task 1 test).

---

### Task 1: Parse the MD line, the names and the image

**Files:**
- Create: `scripts/write_entry_regions.py`
- Test: `tests/test_write_entry_regions.py` (load the script with `importlib.util` like `tests/test_png_to_jpeg.py` does)

**Interfaces:**
- Produces:
  - `parse_entry_region(md_text: str) -> tuple[float, float, float, float] | None`: `(x, y, w, h)`; `None` if no line; `ValueError` if two lines, a non-numeric value, a value outside 0..1, or `x+w>1` / `y+h>1`. Accepts CRLF and a leading BOM.
  - `names_from_filename(stem: str) -> list[str]`: `["Pandi Borbala"]` for `1810_06_09-Pandi_Borbala-rodny_zaznam`; two names for a marriage; underscores to spaces; `[]` if the stem does not match the convention (no recognised book token).
  - `find_image(md: Path) -> Path | None`: sibling with the same stem and suffix in `.jpg .jpeg .tif .tiff .png` (case-insensitive); `None` if only a PDF or nothing exists. Same-stem `_a1` parts keep their own stems, so no special case.

- [ ] **Step 1: Write the failing tests.** Names: `test_parse_entry_region_ok`, `_missing_returns_none`, `_two_lines_fails`, `_out_of_bounds_fails` (parametrize `x=1.2`, `w=0.9 x=0.2`, `h=abc`, negative `y`), `_crlf_and_bom`, `test_names_from_filename_single_marriage_and_unparseable` (`1810_06_09-Pandi_Borbala-rodny_zaznam`, `1899-Weiss_Jan-Moncek_Anna-svadobny_zaznam_a1`, `notes`), `test_find_image_prefers_image_and_ignores_pdf`.
- [ ] **Step 2:** Run `uv run pytest tests/test_write_entry_regions.py -v`. Expected: FAIL (module missing).
- [ ] **Step 3:** Implement the three functions above in `scripts/write_entry_regions.py`.
- [ ] **Step 4:** Run the tests again. Expected: PASS.
- [ ] **Step 5:** Commit `feat: parse matrika entry region lines and names`.

---

### Task 2: Write the regions and the CLI

**Files:**
- Modify: `scripts/write_entry_regions.py`
- Test: `tests/test_write_entry_regions.py`

**Interfaces:**
- Consumes: Task 1 functions; `genea.exiftool.run_exiftool(args, exe)`, `genea.exiftool.read_metadata` or `run_exiftool` with `-j -struct` to read back; `require_exiftool` from `tiff_to_jpeg` (same import trick as `png_to_jpeg.py`).
- Produces:
  - `escape_struct(value: str) -> str`: escapes `|`, `,`, `{`, `}`, `[`, `]` with a leading `|`.
  - `process(md: Path, exiftool: str, apply: bool) -> str`: returns `"written"`, `"unchanged"`, `"no_region"` (no `Entry region:` line), or `"skipped:<reason>"` (no image / PDF only / unparseable name / foreign MP regions). Raises on bad rectangle or ExifTool failure. With `apply=False` returns what it would do (`"written"` when a write is needed) and touches nothing.
  - `main(argv: list[str] | None = None) -> int`: options `--root` (default `D:\Foto DB`), `--apply`, `--workers` (positive int, default 1). Walks `*.md` under root, skipping the `.genea` folder; logs per file; final line `written N, unchanged N, no region N, skipped N, failed N (log: ...)`; exit 1 if any failed.

**Decisions:** a file's existing MP list counts as ours when empty or when every region's `PersonDisplayName` is among the names from this file name; otherwise `skipped:foreign MP regions` and nothing is written. ExifTool call: `-overwrite_original -struct -XMP-MP:RegionInfoMP=<struct>` (the full replacement list in one call) and no other tags; never touch `XMP-mwg-rs`.

- [ ] **Step 1: Write the failing tests** (real ExifTool and a tiny `Image.new("RGB", (40, 30))` JPEG in `tmp_path`, like the existing script tests; skip if ExifTool is missing the way they do):
  - `test_escape_struct`: `"a,b|c{d}"` round-trips through a write and read-back unchanged.
  - `test_apply_writes_mp_region`: after `process(..., apply=True)` the read-back has one region, `PersonDisplayName == "Pandi Borbala"`, `Rectangle == "0.12, 0.4, 0.55, 0.06"`; result `"written"`.
  - `test_marriage_two_regions_same_rectangle`.
  - `test_dry_run_changes_nothing`: file bytes identical, result `"written"`.
  - `test_rerun_is_unchanged`: second `apply=True` returns `"unchanged"`.
  - `test_mwg_faces_untouched`: write an MWG face region first; after apply the MWG `RegionList` read-back is identical.
  - `test_foreign_mp_regions_skipped`: image holds an MP region named "Somebody Else"; result starts with `"skipped"`, region unchanged.
  - `test_no_image_and_pdf_only_skipped`, `test_no_region_line`.
  - `test_main_counts_and_exit_code`: one good md, one md with a bad rectangle; exit code 1, good file written, bad file's image untouched (use `--apply`, `monkeypatch.chdir(tmp_path)` for the log).
  - `test_diacritics_in_path`: folder and name with `ú`, `š`, space; written and read back.
- [ ] **Step 2:** Run the new tests. Expected: FAIL.
- [ ] **Step 3:** Implement `escape_struct`, `process`, `main` per the Interfaces and Decisions above, modelled on `png_to_jpeg.py` (`ThreadPoolExecutor`, one bad file never stops the batch, log file in cwd).
- [ ] **Step 4:** Run `uv run pytest tests/test_write_entry_regions.py -v`. Expected: PASS.
- [ ] **Step 5:** Commit `feat: write matrika entry regions into image metadata`.

---

### Task 3: Skill update and the reader pin

**Files:**
- Modify: `.claude/skills/extract-register-record/SKILL.md` (section 3, content item 1; section 4 checklist)
- Test: `tests/test_images.py`

**Interfaces:**
- Consumes: `genea.ingest.images.parse_regions(md: dict) -> list[FaceRegion]` (unchanged).

- [ ] **Step 1: Write the test** `test_mp_regions_are_not_faces` in `tests/test_images.py`: write a real JPEG with only an MP region (ExifTool, as in the spike), run `extract_image`, assert `record.regions == []`. Run it; it should PASS already (it pins behaviour, no reader change).
- [ ] **Step 2: Edit the skill.** In section 3 add item "Entry region": a line `Entry region: x=<left> y=<top> w=<width> h=<height>` directly under the review flag, fractions of the full page with top-left origin, estimated from the full-resolution crop and the page size; append `(approx)` when not sure; for a marriage still one line. In section 4 add: "The `Entry region:` line is present and the box covers only the target's entry." Mention that `uv run python scripts/write_entry_regions.py --apply` later writes the boxes into the images; the skill itself never touches the image.
- [ ] **Step 3: Manual check** (user, digiKam): run `uv run python scripts/write_entry_regions.py --root <folder with one hand-added Entry region line>` (dry run, shows `written 1`), then with `--apply`, then open the image in digiKam. Expected: labelled box at the right place; Immich shows no new person.
- [ ] **Step 4:** Run the full suite `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5:** Commit `docs: record matrika entry regions in the extract skill`.

---

## Self-review

- Spec coverage: MD line (T1, T3), script with dry run/apply, idempotence, foreign regions, MWG untouched, PDFs/missing skipped (T1, T2), skill step (T3), no reader change plus pinning test (T3). Backfill, census/generic documents and the Immich keyword are explicitly out of scope per the spec.
- Types: `parse_entry_region` returns `(x, y, w, h)` and `process` consumes that order; `names_from_filename` and `find_image` are used by `process` only.
- Calls made beyond the spec: "ours" rule for existing MP regions (name match), image suffix list, `--workers` option, folder `.genea` excluded.
