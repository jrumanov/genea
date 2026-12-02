"""Write EXIF DateTimeOriginal into JPEGs from the date prefix of their filenames.

Prefix: YYYY_MM_DD, a month or day that is not known is 00, a trailing ~ marks an approximate date
(1968_00_00-name.jpg, 1910_00_00~-name.jpg). Unknown parts become 01 and the time is 12:00:00, so
viewers sort the photos by the part of the date that is known. Files that already have a
DateTimeOriginal keep it unless --overwrite is given.

    uv run python scripts/dates_from_filenames.py --dry-run
    uv run python scripts/dates_from_filenames.py
"""

from __future__ import annotations

import json
import os
import re
import shutil
from datetime import date
from pathlib import Path

from genea.exiftool import ExifToolError, run_exiftool

DEFAULT_ROOT = Path(r"D:\Foto DB")
JPEG_SUFFIXES = {".jpg", ".jpeg"}
CHUNK = 200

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


def read_dates(paths: list[Path], exiftool: str) -> dict[Path, str | None]:
    """Existing DateTimeOriginal of each file ("YYYY:MM:DD HH:MM:SS"), None when missing or blank."""
    result: dict[Path, str | None] = {p: None for p in paths}
    for i in range(0, len(paths), CHUNK):
        chunk = paths[i:i + CHUNK]
        out = run_exiftool(["-json", "-charset", "utf8", "-DateTimeOriginal", *[str(p) for p in chunk]], exiftool)
        for row in json.loads(out):
            value = str(row.get("DateTimeOriginal") or "").strip()
            result[Path(row["SourceFile"])] = value or None
    return result


def _write_one(path: Path, value: str, exiftool: str) -> None:
    run_exiftool(["-overwrite_original", "-P", f"-DateTimeOriginal={value}", str(path)], exiftool)


def write_dates(items: list[tuple[Path, str]], exiftool: str) -> dict[Path, Exception | None]:
    """Write each file's own value in batches, read every value back, retry misses one by one.

    Returns None for a file that now holds the value, otherwise the exception that explains why not.
    """
    result: dict[Path, Exception | None] = {p: None for p, _ in items}
    for i in range(0, len(items), CHUNK):
        chunk = items[i:i + CHUNK]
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
                result[path] = exc
                continue
            if now != value:
                result[path] = ValueError(f"DateTimeOriginal is {now!r} after writing, expected {value!r}")
    return result
