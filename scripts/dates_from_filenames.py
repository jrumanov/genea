"""Write EXIF DateTimeOriginal into JPEGs from the date prefix of their filenames.

Prefix: YYYY_MM_DD, a month or day that is not known is 00, a trailing ~ marks an approximate date
(1968_00_00-name.jpg, 1910_00_00~-name.jpg). Unknown parts become 01 and the time is 12:00:00, so
viewers sort the photos by the part of the date that is known. Files that already have a
DateTimeOriginal keep it unless --overwrite is given.

    uv run python scripts/dates_from_filenames.py --dry-run
    uv run python scripts/dates_from_filenames.py
"""

from __future__ import annotations

import re
from datetime import date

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
