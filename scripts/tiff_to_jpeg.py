"""Convert every TIFF under a folder to a JPEG (quality 95, same size, all metadata kept).

The JPEG is written next to the TIFF. After it has been verified (opens, same size, captions and
face regions intact) the TIFF is moved to --dest, keeping its path relative to --root.

    uv run python scripts/tiff_to_jpeg.py --dry-run
    uv run python scripts/tiff_to_jpeg.py --workers 4
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageCms

from genea.exiftool import ExifToolError, run_exiftool

DEFAULT_ROOT = Path(r"D:\Foto DB")
DEFAULT_DEST = Path(r"D:\Foto DB TIFF originals")
TIFF_SUFFIXES = {".tif", ".tiff"}
# Metadata that verify() compares: every IPTC and XMP tag plus these EXIF text tags (read with -G1 group names).
EXIF_TEXT_KEYS = {"IFD0:ImageDescription", "ExifIFD:UserComment"}
# Written by ExifTool itself or describing the container, so they legitimately differ.
IGNORED_KEYS = {"IPTC:CodedCharacterSet", "XMP-x:XMPToolkit", "SourceFile"}

log = logging.getLogger("tiff_to_jpeg")


def find_tiffs(root: Path, exclude: Path | None = None) -> list[Path]:
    exclude_resolved = exclude.resolve() if exclude else None
    found: list[Path] = []
    for folder, dirs, files in os.walk(root):
        if exclude_resolved is not None:
            dirs[:] = [d for d in dirs if (Path(folder) / d).resolve() != exclude_resolved]
        for name in files:
            if Path(name).suffix.lower() in TIFF_SUFFIXES:
                found.append(Path(folder) / name)
    return sorted(found)


def dest_path(tiff: Path, root: Path, dest: Path) -> Path:
    return dest / tiff.relative_to(root)


def require_exiftool() -> str:
    exe = shutil.which("exiftool")
    if exe is None:
        raise SystemExit("ExifTool not found on PATH. Install it from https://exiftool.org and try again.")
    return exe


def _to_rgb(im: Image.Image) -> Image.Image:
    if im.mode in ("I;16", "I;16L", "I;16B", "I"):
        im = im.convert("I").point(lambda v: v / 256).convert("L")
    if im.mode == "CMYK" and im.info.get("icc_profile"):
        try:
            import io

            src = ImageCms.ImageCmsProfile(io.BytesIO(im.info["icc_profile"]))
            return ImageCms.profileToProfile(im, src, ImageCms.createProfile("sRGB"), outputMode="RGB")
        except ImageCms.PyCMSError:
            pass
    if im.mode in ("RGBA", "LA", "PA"):
        rgba = im.convert("RGBA")
        background = Image.new("RGB", im.size, "white")
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    return im.convert("RGB")


def convert(tiff: Path, jpg: Path) -> None:
    with Image.open(tiff) as im:
        for page in range(1, getattr(im, "n_frames", 1)):
            im.seek(page)
            if not im.tag_v2.get(254, 0) & 1:  # NewSubfileType bit 0: reduced-resolution preview of page 1
                raise ValueError(f"multi-page TIFF (page {page + 1} is a separate image) is not supported")
        im.seek(0)
        im.load()
        _to_rgb(im).save(jpg, "JPEG", quality=95, subsampling=0)


def _was_cmyk(tiff: Path) -> bool:
    with Image.open(tiff) as im:
        return im.mode == "CMYK"


def _has_iptc(tiff: Path, exiftool: str) -> bool:
    out = run_exiftool(["-json", "-G1", "-IPTC:all", str(tiff)], exiftool)
    return any(k.startswith("IPTC:") and k != "IPTC:CodedCharacterSet" for k in json.loads(out)[0])


def copy_metadata(tiff: Path, jpg: Path, exiftool: str) -> None:
    args = ["-overwrite_original", "-tagsFromFile", str(tiff), "-all:all", "-icc_profile"]
    if _has_iptc(tiff, exiftool):  # store IPTC as UTF-8: Slovak/Czech letters outside Latin-1 survive
        args.append("-IPTC:CodedCharacterSet=UTF8")
    if _was_cmyk(tiff):  # pixels were converted to RGB, a CMYK profile would be wrong
        args.append("-ICC_Profile:all=")
    args.append(str(jpg))
    try:
        run_exiftool(args, exiftool)
    except ExifToolError as exc:
        raise RuntimeError(f"metadata copy failed: {exc}") from exc


def _read(path: Path, exiftool: str) -> dict:
    out = run_exiftool(
        ["-json", "-G1", "-struct", "-charset", "utf8", "-IFD0:ImageDescription", "-ExifIFD:UserComment",
         "-IPTC:all", "-XMP:all", str(path)],
        exiftool,
    )
    return {k: v for k, v in json.loads(out)[0].items() if k not in IGNORED_KEYS}


def _cut_by_iptc_limit(key: str, src: object, dst: object) -> bool:
    """IPTC fields have a maximum length (OriginatingProgram: 32), so ExifTool writes a shortened start of the text."""
    return (key.startswith("IPTC:") and isinstance(src, str) and isinstance(dst, str)
            and 0 < len(dst) < len(src) and src.startswith(dst))


def verify(tiff: Path, jpg: Path, exiftool: str) -> None:
    try:
        with Image.open(tiff) as a, Image.open(jpg) as b:
            b.load()
            if a.size != b.size:
                raise ValueError(f"size mismatch: TIFF {a.size}, JPEG {b.size}")
    except OSError as exc:
        raise ValueError(f"JPEG cannot be opened: {exc}") from exc
    try:
        src, dst = _read(tiff, exiftool), _read(jpg, exiftool)
    except ExifToolError as exc:
        raise ValueError(f"cannot read metadata: {exc}") from exc
    for key, value in src.items():
        if not (key.startswith(("IPTC:", "XMP")) or key in EXIF_TEXT_KEYS) or value in (None, ""):
            continue
        if dst.get(key) != value and not _cut_by_iptc_limit(key, value, dst.get(key)):
            raise ValueError(f"{key} differs: TIFF {value!r}, JPEG {dst.get(key)!r}")


def process(tiff: Path, root: Path, dest: Path, exiftool: str, dry_run: bool) -> str:
    jpg = tiff.with_suffix(".jpg")
    part = tiff.with_name(tiff.stem + ".part.jpg")  # the JPEG only gets its final name once verified
    target = dest_path(tiff, root, dest)
    if jpg.exists():
        return "skipped"
    if target.exists():
        raise FileExistsError(f"destination already exists: {target}")
    if dry_run:
        return "converted"
    part.unlink(missing_ok=True)  # leftover of a crashed run
    try:
        convert(tiff, part)
        copy_metadata(tiff, part, exiftool)
        verify(tiff, part, exiftool)
        os.replace(part, jpg)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tiff), str(target))
    except BaseException:
        part.unlink(missing_ok=True)
        jpg.unlink(missing_ok=True)
        raise
    return "converted"


def positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def group_by_name(tiffs: list[Path]) -> list[list[Path]]:
    """Files that would write the same JPEG (a.tif and a.tiff) form one group, so they never run at the same time."""
    groups: dict[tuple[Path, str], list[Path]] = {}
    for tiff in tiffs:
        groups.setdefault((tiff.parent, tiff.stem.lower()), []).append(tiff)
    return list(groups.values())


def run_group(group: list[Path], root: Path, dest: Path, exiftool: str, dry_run: bool) -> list[tuple[Path, str | Exception]]:
    results: list[tuple[Path, str | Exception]] = []
    for tiff in group:
        try:
            results.append((tiff, process(tiff, root, dest, exiftool, dry_run)))
        except Exception as exc:  # one bad file must not stop the batch
            results.append((tiff, exc))
    return results


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    p.add_argument("--dest", type=Path, default=DEFAULT_DEST, help="where the TIFF originals are moved")
    p.add_argument("--dry-run", action="store_true", help="list what would happen, change nothing")
    p.add_argument("--workers", type=positive_int, default=1, help="files converted in parallel (default 1)")
    args = p.parse_args(argv)

    logfile = Path.cwd() / f"tiff_to_jpeg_{datetime.now():%Y%m%d_%H%M%S}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(logfile, encoding="utf-8")],
    )
    exiftool = require_exiftool()
    root, dest = args.root, args.dest
    exclude = dest if dest.resolve().is_relative_to(root.resolve()) else None
    tiffs = find_tiffs(root, exclude)
    log.info("%d TIFF files under %s%s, %d worker(s)", len(tiffs), root, " (dry run)" if args.dry_run else "", args.workers)

    counts = {"converted": 0, "skipped": 0, "failed": 0}
    interrupted = False
    pool = ThreadPoolExecutor(max_workers=args.workers)
    try:
        futures = [pool.submit(run_group, g, root, dest, exiftool, args.dry_run) for g in group_by_name(tiffs)]
        for future in as_completed(futures):  # counting and logging happen only in this thread
            for tiff, result in future.result():
                if isinstance(result, Exception):
                    counts["failed"] += 1
                    log.error("FAILED %s: %s", tiff, result)
                    continue
                counts[result] += 1
                if result == "skipped":
                    log.warning("skipped (a .jpg already exists, the TIFF stays in place): %s", tiff)
                else:
                    log.info("%s: %s", result, tiff)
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
