"""Convert every PNG under a folder to a JPEG (quality 95, same size, all metadata kept).

The JPEG is written next to the PNG. After it has been verified (opens, same size, captions and
face regions intact) the PNG is moved to --dest, keeping its path relative to --root.
Shares the metadata copy and verification with tiff_to_jpeg.py.

    uv run python scripts/png_to_jpeg.py --dry-run
    uv run python scripts/png_to_jpeg.py --workers 4
"""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tiff_to_jpeg import _to_rgb, copy_metadata, dest_path, group_by_name, positive_int, require_exiftool, verify  # noqa: E402

DEFAULT_ROOT = Path(r"D:\Foto DB")
DEFAULT_DEST = Path(r"D:\Foto DB PNG originals")
PNG_SUFFIXES = {".png"}

log = logging.getLogger("png_to_jpeg")


def find_pngs(root: Path, exclude: Path | None = None) -> list[Path]:
    exclude_resolved = exclude.resolve() if exclude else None
    found: list[Path] = []
    for folder, dirs, files in os.walk(root):
        if exclude_resolved is not None:
            dirs[:] = [d for d in dirs if (Path(folder) / d).resolve() != exclude_resolved]
        for name in files:
            if Path(name).suffix.lower() in PNG_SUFFIXES:
                found.append(Path(folder) / name)
    return sorted(found)


def convert(png: Path, jpg: Path) -> None:
    with Image.open(png) as im:
        if getattr(im, "n_frames", 1) > 1:
            raise ValueError("animated PNG is not supported")
        im.load()
        _to_rgb(im).save(jpg, "JPEG", quality=95, subsampling=0)


def process(png: Path, root: Path, dest: Path, exiftool: str, dry_run: bool) -> str:
    jpg = png.with_suffix(".jpg")
    part = png.with_name(png.stem + ".part.jpg")  # the JPEG only gets its final name once verified
    target = dest_path(png, root, dest)
    if jpg.exists():
        return "skipped"
    if target.exists():
        raise FileExistsError(f"destination already exists: {target}")
    if dry_run:
        return "converted"
    part.unlink(missing_ok=True)
    try:
        convert(png, part)
        copy_metadata(png, part, exiftool)
        verify(png, part, exiftool)
        os.replace(part, jpg)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(png), str(target))
    except BaseException:
        part.unlink(missing_ok=True)
        jpg.unlink(missing_ok=True)
        raise
    return "converted"


def run_group(group: list[Path], root: Path, dest: Path, exiftool: str, dry_run: bool) -> list[tuple[Path, str | Exception]]:
    results: list[tuple[Path, str | Exception]] = []
    for png in group:
        try:
            results.append((png, process(png, root, dest, exiftool, dry_run)))
        except Exception as exc:  # one bad file must not stop the batch
            results.append((png, exc))
    return results


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    p.add_argument("--dest", type=Path, default=DEFAULT_DEST, help="where the PNG originals are moved")
    p.add_argument("--dry-run", action="store_true", help="list what would happen, change nothing")
    p.add_argument("--workers", type=positive_int, default=1, help="files converted in parallel (default 1)")
    args = p.parse_args(argv)

    logfile = Path.cwd() / f"png_to_jpeg_{datetime.now():%Y%m%d_%H%M%S}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(logfile, encoding="utf-8")],
    )
    exiftool = require_exiftool()
    root, dest = args.root, args.dest
    exclude = dest if dest.resolve().is_relative_to(root.resolve()) else None
    pngs = find_pngs(root, exclude)
    log.info("%d PNG files under %s%s, %d worker(s)", len(pngs), root, " (dry run)" if args.dry_run else "", args.workers)

    counts = {"converted": 0, "skipped": 0, "failed": 0}
    interrupted = False
    pool = ThreadPoolExecutor(max_workers=args.workers)
    try:
        futures = [pool.submit(run_group, g, root, dest, exiftool, args.dry_run) for g in group_by_name(pngs)]
        for future in as_completed(futures):
            for png, result in future.result():
                if isinstance(result, Exception):
                    counts["failed"] += 1
                    log.error("FAILED %s: %s", png, result)
                    continue
                counts[result] += 1
                if result == "skipped":
                    log.warning("skipped (a .jpg already exists, the PNG stays in place): %s", png)
                else:
                    log.info("%s: %s", result, png)
    except KeyboardInterrupt:
        interrupted = True
        log.warning("interrupted: finishing the files in progress, the rest stay untouched")
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    log.info("converted %d, skipped %d, failed %d (log: %s)",
             counts["converted"], counts["skipped"], counts["failed"], logfile)
    return 1 if counts["failed"] or interrupted else 0


if __name__ == "__main__":
    raise SystemExit(main())
