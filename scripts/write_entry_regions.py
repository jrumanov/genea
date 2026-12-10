"""Write a labelled box per person into matrika images, from the `Entry region:` line of each .md.

The box goes into XMP-MP:RegionInfoMP (digiKam shows it, Immich ignores it, so no people are
created there). MWG regions (faces) are never touched.

    uv run python scripts/write_entry_regions.py --root "D:\\Foto DB"          # dry run
    uv run python scripts/write_entry_regions.py --root "D:\\Foto DB" --apply
"""

from __future__ import annotations

import re
from pathlib import Path

IMAGE_SUFFIXES = (".jpg", ".jpeg", ".tif", ".tiff", ".png")
BOOKS = ("rodny_krstny_zaznam", "rodny_zaznam", "svadobny_zaznam", "sobasny_zaznam", "umrtny_zaznam")

_LINE = re.compile(r"^\s*Entry region:\s*(.*)$", re.MULTILINE)
_FIELDS = ("x", "y", "w", "h")


def parse_entry_region(md_text: str) -> tuple[float, float, float, float] | None:
    """(x, y, w, h) from the `Entry region:` line; None if there is none; ValueError if invalid."""
    lines = _LINE.findall(md_text.lstrip("\ufeff").replace("\r\n", "\n"))
    if not lines:
        return None
    if len(lines) > 1:
        raise ValueError("two Entry region lines")
    values = {}
    for field in _FIELDS:
        m = re.search(rf"\b{field}=(\S+)", lines[0])
        if not m:
            raise ValueError(f"Entry region: {field} missing")
        try:
            values[field] = float(m.group(1))
        except ValueError:
            raise ValueError(f"Entry region: {field} is not a number: {m.group(1)}") from None
    x, y, w, h = (values[f] for f in _FIELDS)
    if not all(0 <= v <= 1 for v in (x, y, w, h)) or x + w > 1 or y + h > 1:
        raise ValueError(f"Entry region outside the page: x={x} y={y} w={w} h={h}")
    return x, y, w, h


def names_from_filename(stem: str) -> list[str]:
    """Names of the file name convention `<date>-<Surname>_<Given>[-<Surname2>_<Given2>]-<book>[_suffix]`."""
    for book in BOOKS:
        m = re.search(rf"-{book}(_[A-Za-z0-9]+)?$", stem)
        if m:
            head = stem[:m.start()]
            break
    else:
        return []
    parts = [p for p in head.split("-") if p]
    while parts and re.fullmatch(r"[0-9_]+", parts[0]):  # the date, which may itself contain '-'
        parts.pop(0)
    return [p.replace("_", " ") for p in parts]


def find_image(md: Path) -> Path | None:
    """The image next to the .md with the same stem (a PDF does not count)."""
    for candidate in sorted(md.parent.iterdir()):
        if candidate.stem == md.stem and candidate.suffix.lower() in IMAGE_SUFFIXES:
            return candidate
    return None
