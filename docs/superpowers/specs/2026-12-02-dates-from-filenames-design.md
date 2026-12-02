# Dates from filenames — design (short)

## Intent and why
The Photo DB (`D:\Foto DB`, an Immich external library) has photos whose filenames start with the date they show.
The user wants that date written into the file's EXIF `DateTimeOriginal` so viewers (and Immich after a rescan) sort the photos by it.
Nothing Immich-specific is built: Immich re-reads the files.

## Prefix rules (from the user)
`YYYY_MM_DD` full date; `YYYY_MM_00` month known; `YYYY_00_00` year known; a trailing `~` (`YYYY_00_00~-`) marks an approximate date.
In the library: 9,088 full, 2,618 `YYYY_MM_00`, 2,869 `YYYY_00_00`, 2,821 `YYYY_00_00~`, 105 `YYYY_MM_00~`, 2 `YYYY_MM_DD~`, 3,594 without prefix (of 21,097 JPEGs).

## Goals
- Write `EXIF:DateTimeOriginal` for `.jpg`/`.jpeg` under `--root` (default `D:\Foto DB`, recursive, `.genea` skipped).
- Keep file modification times (`-P`).

## Non-goals
Calling the Immich API, touching TIFFs, recording precision/approximation in another field, files without a prefix.

## Anti-goals
Overwriting a date the file already has (without `--overwrite`); writing an invalid date; damaging a file.

## Approaches (user was shown three)
A. Missing parts become `01`, time `12:00:00` (recommended, used): sorts by the known part, noon keeps timezone shifts from changing the date. Shows "1 Jan 1968" for a year-only photo.
B. A plus a second field recording the precision: more metadata, no viewer reads it. Not chosen.
C. Middle of the period: partial dates sort among the dated ones. Not chosen.

## Decisions
- `1968_00_00` -> `1968:01:01 12:00:00`; `1915_02_00` -> `1915:02:01 12:00:00`; `~` treated like the same date without it.
- Prefix regex `^(\d{4})_(\d{2})_(\d{2})(~)?-`. Year 0000, month 13, day 31 in a 30-day month, or a day with month `00` are reported as invalid and skipped.
- A file that already has `DateTimeOriginal` keeps it; the summary counts those, and how many differ from the filename date. `--overwrite` replaces it.
- ExifTool writes in batches through a UTF-8 argument file (reusing `genea.exiftool.run_exiftool`), `-overwrite_original -P`; a failed batch is retried file by file; every written value is read back and compared.
- `--dry-run`, log file, summary: updated / kept existing / no prefix / invalid / failed; exit 1 if any failed.

## Left to the builder
Batch size, log name, how existing dates are read in bulk.
