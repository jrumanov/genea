# dates_from_filenames: keep filename order within a date (design)

Extends `scripts/dates_from_filenames.py` (see 2026-12-02-dates-from-filenames-design.md).

## Intent
Photos that share a filename date (or have an uncertain one) all get `12:00:00` today, so Immich and other
viewers order them arbitrarily. Give each file its own time so the order follows the filename, and leave room
so files added later do not disturb the order of the others.

## Goals
- Within a day, files sort by filename (the primary order).
- Adding files to a series never moves another series.
- A filename date always wins over an existing EXIF date.
- Adding new dated files later is one rerun of the same command.

## Non-goals / anti-goals
- Files without a date prefix are never written (no guessing from folders or other name parts). They are counted
  and listed in the log only.
- No time zone handling, no state or manifest file, no ordering by anything but filename.
- Anti-goal: silently losing a real camera time. Every replaced value is logged as `old -> new`.

## Approaches considered
- A (chosen): rank all prefixed files under `--root` together, write where the existing value differs from the target.
- B: rank only files about to be written. Rejected: a later run restarts at 12:00 and collides with earlier files.
- Block sizes: 1,000 s per series (only 43 series/day, rejected); 1 minute per series with seconds for parts (chosen).

## Design
- **Group**: all files with the same base date (`YYYY:MM:DD 12:00:00`; unknown month/day become 01, so
  `1968_00_00` and a real `1968_01_01` share a group), across the whole `--root`.
- **Series**: name after the date prefix, cut after its first run of digits (`deni_0541aa` -> `deni_0541`, `jakub_0038a2` -> `jakub_0038`,
  `jakub_004` -> `jakub_004`). A name without digits is its own series.
- **Time**: series in a group sorted by name; the series at position *s* starts at 12:00:00 + *s* minutes. Within a
  series, parts sorted by filename; part *i* gets + *i* seconds. A series with more than 60 files takes
  ceil(n/60) whole minutes. Over 720 minutes in a day: log a warning, clamp the rest to 23:59:59.
- **Writes**: target computed for every prefixed file; written only where the existing DateTimeOriginal differs.
  `--overwrite` is no longer needed (filename dates always override) and is removed. `--dry-run` previews.
- **Immich**: only files written in this run are pushed; `--date-resync` pushes every dated file (full resync,
  e.g. after a failed run). Files not yet in Immich show as "not found" and are picked up by a later run.
- **Known tradeoff**: inserting a file into a series shifts later parts of that series by one second; other
  series do not move.

## Safety: nothing but DateTimeOriginal changes
Never renamed. The file bytes must change (that is how EXIF is stored), but every other tag and the image data
must stay identical, and the script verifies it per file:
1. Snapshot before: `exiftool -json -a -G1 -s` plus `-ImageDataMD5`, leaving out DateTimeOriginal, the File and
   ExifTool groups and derived Composite tags.
2. Write without `-overwrite_original` (ExifTool keeps `<name>_original`) and with `-P` (modified time kept).
3. Snapshot after and compare. Allowed difference: DateTimeOriginal and its derived sub-second tags. The image
   data hash must be equal.
4. Equal: delete the backup. Different: restore the original from the backup, log
   `REVERTED <file>: <differing tags>`, count it as failed.
5. The Immich call keeps sending only `dateTimeOriginal`.

## Tests
- `deni_0541aa`, `ab`, `b` -> :00, :01, :02; `jakub_004` -> 12:01:00.
- Adding `deni_0541ac` leaves `jakub_004` unchanged.
- 61-file series takes two minutes; no-digit name is its own series; `00_00` sorts before a real Jan 1.
- Existing EXIF date is replaced and the old value logged; an unchanged file is not rewritten; rerun is stable.
- Undated files are never written. `--date-resync` pushes unchanged files; default pushes only written ones.

- Sample JPEGs with EXIF, XMP, IPTC, ICC, GPS, MakerNotes and comments: after a run only the date differs, the
  image hash and name are equal. A patched ExifTool that corrupts a tag proves the revert path restores the file.

## Left to the builder
Constant names, exact log wording, where the ranking helper lives.
