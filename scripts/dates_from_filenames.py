"""Write EXIF DateTimeOriginal into JPEGs from the date prefix of their filenames.

Prefix: YYYY_MM_DD, a month or day that is not known is 00, a trailing ~ marks an approximate date
(1968_00_00-name.jpg, 1910_00_00~-name.jpg). Unknown parts become 01 and the time is 12:00:00, so
viewers sort the photos by the part of the date that is known. Files that already have a
DateTimeOriginal keep it unless --overwrite is given.

    uv run python scripts/dates_from_filenames.py --dry-run
    uv run python scripts/dates_from_filenames.py
    uv run python scripts/dates_from_filenames.py --workers 4
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

from genea.exiftool import ExifToolError, run_exiftool

DEFAULT_ROOT = Path(r"D:\Foto DB")
JPEG_SUFFIXES = {".jpg", ".jpeg"}
CHUNK = 200
WORKERS = 4

log = logging.getLogger("dates_from_filenames")
PREFIX = re.compile(r"^(\d{4})_(\d{2})_(\d{2})(~)?-")


class InvalidDate(ValueError):
    """The filename has a date prefix that is not a real date."""


def parse_prefix(name: str) -> str | None:
    m = PREFIX.match(name)
    if m is None:
        return None
    year, month, day = int(m[1]), int(m[2]), int(m[3])
    if month == 0 and day != 0:
        raise InvalidDate(f"day {day:02d} given without a month")
    try:
        date(year, month or 1, day or 1)
    except ValueError as exc:
        raise InvalidDate(f"{m[1]}_{m[2]}_{m[3]}: {exc}") from exc
    return f"{year:04d}:{month or 1:02d}:{day or 1:02d} 12:00:00"


def require_exiftool() -> str:
    exe = shutil.which("exiftool")
    if exe is None:
        raise SystemExit("ExifTool not found on PATH. Install it from https://exiftool.org and try again.")
    return exe


def find_jpegs(root: Path) -> list[Path]:
    found: list[Path] = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        found += [Path(folder) / n for n in files if Path(n).suffix.lower() in JPEG_SUFFIXES]
    return sorted(found)


def read_dates(paths: list[Path], exiftool: str, workers: int = 1, label: str = "") -> dict[Path, str | None]:
    """Existing DateTimeOriginal of each file ("YYYY:MM:DD HH:MM:SS"), None when missing or blank."""
    result: dict[Path, str | None] = {p: None for p in paths}
    chunks = [paths[i:i + CHUNK] for i in range(0, len(paths), CHUNK)]

    def read_chunk(chunk: list[Path]) -> list[dict]:
        out = run_exiftool(["-json", "-charset", "utf8", "-EXIF:DateTimeOriginal", *[str(p) for p in chunk]], exiftool)
        return json.loads(out)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for n, rows in enumerate(pool.map(read_chunk, chunks), 1):
            for row in rows:
                value = str(row.get("DateTimeOriginal") or "").strip()
                result[Path(row["SourceFile"])] = value or None
            if label:
                log.info("%s: %d/%d files", label, min(n * CHUNK, len(paths)), len(paths))
    return result


def _write_one(path: Path, value: str, exiftool: str) -> None:
    run_exiftool(["-overwrite_original", "-P", f"-DateTimeOriginal={value}", str(path)], exiftool)


def write_dates(items: list[tuple[Path, str]], exiftool: str, workers: int = 1) -> dict[Path, Exception | None]:
    """Write each file's own value in batches, read every value back, retry misses one by one.

    Returns None for a file that now holds the value, otherwise the exception that explains why not.
    """
    result: dict[Path, Exception | None] = {p: None for p, _ in items}
    chunks = [items[i:i + CHUNK] for i in range(0, len(items), CHUNK)]

    def write_chunk(chunk: list[tuple[Path, str]]) -> dict[Path, Exception]:
        failures: dict[Path, Exception] = {}
        args: list[str] = []
        for path, value in chunk:
            args += ["-overwrite_original", "-P", f"-DateTimeOriginal={value}", str(path), "-execute"]
        try:
            run_exiftool(args, exiftool, timeout=600)
        except ExifToolError:
            pass  # the read-back below finds out which files did not get their date
        got = read_dates([p for p, _ in chunk], exiftool)
        for path, value in chunk:
            if got.get(path) == value:
                continue
            try:
                _write_one(path, value, exiftool)
                now = read_dates([path], exiftool)[path]
            except ExifToolError as exc:
                failures[path] = exc
                continue
            if now != value:
                failures[path] = ValueError(f"DateTimeOriginal is {now!r} after writing, expected {value!r}")
        return failures

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for n, failures in enumerate(pool.map(write_chunk, chunks), 1):
            result.update(failures)
            log.info("written: %d/%d files", min(n * CHUNK, len(items)), len(items))
    return result


def differs_from_name(existing: str, name: str) -> bool:
    """True when the existing date disagrees with the known parts of the filename date (00 = unknown)."""
    m = PREFIX.match(name)
    year, month, day = existing[0:4], existing[5:7], existing[8:10]
    return not (m[1] == year and (m[2] == "00" or m[2] == month) and (m[3] == "00" or m[3] == day))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    p.add_argument("--dry-run", action="store_true", help="list what would happen, change nothing")
    p.add_argument("--overwrite", action="store_true", help="also replace a DateTimeOriginal the file already has")
    p.add_argument("--workers", type=int, default=WORKERS, help=f"parallel ExifTool processes (default {WORKERS})")
    args = p.parse_args(argv)
    args.workers = max(1, args.workers)

    logfile = Path.cwd() / f"dates_from_filenames_{datetime.now():%Y%m%d_%H%M%S}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(logfile, encoding="utf-8")],
    )
    exiftool = require_exiftool()
    jpegs = find_jpegs(args.root)
    log.info("%d JPEG files under %s%s, %d workers", len(jpegs), args.root, " (dry run)" if args.dry_run else "", args.workers)

    wanted: list[tuple[Path, str]] = []
    no_prefix = invalid = 0
    for path in jpegs:
        try:
            value = parse_prefix(path.name)
        except InvalidDate as exc:
            invalid += 1
            log.warning("invalid date in %s: %s", path, exc)
            continue
        if value is None:
            no_prefix += 1
        else:
            wanted.append((path, value))

    existing = read_dates([p for p, _ in wanted], exiftool, args.workers, "read existing dates")
    to_write: list[tuple[Path, str]] = []
    kept = differ = 0
    for path, value in wanted:
        have = existing[path]
        if have is None or args.overwrite:
            to_write.append((path, value))
            continue
        kept += 1
        if differs_from_name(have, path.name):
            differ += 1
            log.info("kept existing %s, differs from the filename (%s): %s", have, value[:10], path)

    updated = failed = 0
    if args.dry_run:
        updated = len(to_write)
        for path, value in to_write:
            log.info("would update to %s: %s", value, path)
    else:
        values = dict(to_write)
        for path, error in write_dates(to_write, exiftool, args.workers).items():
            if error is None:
                updated += 1
                log.info("updated to %s: %s", values[path], path)
            else:
                failed += 1
                log.error("FAILED %s: %s", path, error)
    log.info("updated %d, kept existing %d (%d differ from the filename date), no prefix %d, invalid %d, failed %d (log: %s)",
             updated, kept, differ, no_prefix, invalid, failed, logfile)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
