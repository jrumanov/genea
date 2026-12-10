"""Write a labelled box per person into matrika images, from the `Entry region:` line of each .md.

The box goes into XMP-MP:RegionInfoMP (digiKam shows it, Immich ignores it, so no people are
created there). MWG regions (faces) are never touched.

WARNING: do not edit boxed images in digiKam with metadata write-back on: digiKam then adds an
MWG face region with the same name, and Immich turns that into a person.

    uv run python scripts/write_entry_regions.py --root "D:\\Foto DB"          # dry run
    uv run python scripts/write_entry_regions.py --root "D:\\Foto DB" --apply
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tiff_to_jpeg import positive_int, require_exiftool  # noqa: E402

from genea.exiftool import run_exiftool  # noqa: E402

DEFAULT_ROOT = Path(r"D:\Foto DB")
log = logging.getLogger("write_entry_regions")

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
    parts = [p.strip() for p in head.split("-")]
    parts = [p for p in parts if p and not re.fullmatch(r"[0-9_]+", p)]  # dates, wherever they sit
    # anything that is not 'Surname_Given' (a book token, a lone word, a digit) makes the label unreliable
    if not parts or any("_" not in p or re.search(r"[0-9]", p) or any(b in p for b in BOOKS) for p in parts):
        return []
    return [p.replace("_", " ") for p in parts]


def find_image(md: Path) -> Path | None:
    """The image next to the .md with the same stem (a PDF does not count)."""
    for candidate in sorted(md.parent.iterdir()):
        if candidate.stem == md.stem and candidate.suffix.lower() in IMAGE_SUFFIXES:
            return candidate
    return None


def escape_struct(value: str) -> str:
    """Escape the characters that are special in ExifTool's structure syntax."""
    return re.sub(r"[|,{}\[\]]", lambda m: "|" + m.group(0), value)


def _rectangle(rect: tuple[float, float, float, float]) -> str:
    return ", ".join(f"{v:g}" for v in rect)


def _existing_regions(image: Path, exiftool: str) -> list[dict[str, str]]:
    out = run_exiftool(["-j", "-struct", "-XMP-MP:RegionInfoMP", str(image)], exiftool)
    info = json.loads(out)[0].get("RegionInfoMP") or {}
    regions = info.get("Regions") or []
    if isinstance(regions, dict):
        regions = [regions]
    return [{str(k): str(v) for k, v in r.items()} for r in regions]


def _struct(region: dict[str, str]) -> str:
    return "{%s}" % ",".join(f"{k}={escape_struct(v)}" for k, v in region.items())


def process(md: Path, exiftool: str, apply: bool) -> str:
    """"written", "unchanged", "no_region" or "skipped:<reason>"; raises on a bad rectangle.

    Existing MP entries (digiKam keeps its people there) are all kept; only entries that have a
    rectangle and a name of this file are ours and get replaced."""
    rect = parse_entry_region(md.read_text(encoding="utf-8-sig"))
    if rect is None:
        return "no_region"
    image = find_image(md)
    if image is None:
        return "skipped:no image next to the .md (a PDF cannot hold regions)"
    names = names_from_filename(md.stem)
    if not names:
        return "skipped:file name does not follow the register convention"
    existing = _existing_regions(image, exiftool)
    kept = [r for r in existing if not ("Rectangle" in r and r.get("PersonDisplayName") in names)]
    merged = kept + [{"PersonDisplayName": name, "Rectangle": _rectangle(rect)} for name in names]
    if existing == merged:
        return "unchanged"
    if apply:
        regions = ",".join(_struct(r) for r in merged)
        run_exiftool(["-P", "-overwrite_original", "-struct", f"-XMP-MP:RegionInfoMP={{Regions=[{regions}]}}",
                      str(image)], exiftool)
    return "written"


def find_mds(root: Path) -> list[Path]:
    found: list[Path] = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d != ".genea"]
        found.extend(Path(folder) / n for n in files if n.lower().endswith(".md"))
    return sorted(found)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    p.add_argument("--apply", action="store_true", help="write the regions (default: dry run)")
    p.add_argument("--workers", type=positive_int, default=1, help="files handled in parallel (default 1)")
    args = p.parse_args(argv)

    logfile = Path.cwd() / f"write_entry_regions_{datetime.now():%Y%m%d_%H%M%S}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(logfile, encoding="utf-8")],
    )
    exiftool = require_exiftool()
    mds = find_mds(args.root)
    log.info("%d .md files under %s%s", len(mds), args.root, "" if args.apply else " (dry run, use --apply to write)")

    counts = {"written": 0, "unchanged": 0, "no_region": 0, "skipped": 0, "failed": 0}

    def work(md: Path):
        try:
            return md, process(md, exiftool, args.apply)
        except Exception as exc:  # one bad file must not stop the batch
            return md, exc

    interrupted = False
    pool = ThreadPoolExecutor(max_workers=args.workers)
    try:
        futures = [pool.submit(work, md) for md in mds]
        for future in as_completed(futures):
            md, result = future.result()
            if isinstance(result, Exception):
                counts["failed"] += 1
                log.error("FAILED %s: %s", md, result)
            elif result.startswith("skipped"):
                counts["skipped"] += 1
                log.warning("%s: %s", result, md)
            else:
                counts[result] += 1
                if result == "written":
                    log.info("%s: %s", "written" if args.apply else "would write", md)
    except KeyboardInterrupt:
        interrupted = True
        log.warning("interrupted: finishing the files in progress, the rest stay untouched")
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    log.info("written %d, unchanged %d, no region %d, skipped %d, failed %d (log: %s)",
             counts["written"], counts["unchanged"], counts["no_region"], counts["skipped"],
             counts["failed"], logfile)
    return 1 if counts["failed"] or interrupted else 0


if __name__ == "__main__":
    raise SystemExit(main())
