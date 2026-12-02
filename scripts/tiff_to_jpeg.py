"""Convert every TIFF under a folder to a JPEG (quality 95, same size, all metadata kept).

The JPEG is written next to the TIFF. After it has been verified (opens, same size, captions and
face regions intact) the TIFF is moved to --dest, keeping its path relative to --root.

    uv run python scripts/tiff_to_jpeg.py --dry-run
    uv run python scripts/tiff_to_jpeg.py
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageCms

from genea.exiftool import ExifToolError, run_exiftool

DEFAULT_ROOT = Path(r"D:\Foto DB")
DEFAULT_DEST = Path(r"D:\Foto DB TIFF originals")
TIFF_SUFFIXES = {".tif", ".tiff"}
# (exiftool tag to request, key in the JSON output)
TEXT_FIELDS = [
    ("EXIF:ImageDescription", "ImageDescription"),
    ("IPTC:Caption-Abstract", "Caption-Abstract"),
    ("XMP-dc:Description", "Description"),
]
REGION_FIELD = ("XMP-mwg-rs:RegionInfo", "RegionInfo")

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
    if im.mode == "RGBA":
        background = Image.new("RGB", im.size, "white")
        background.paste(im, mask=im.getchannel("A"))
        return background
    return im.convert("RGB")


def convert(tiff: Path, jpg: Path) -> None:
    with Image.open(tiff) as im:
        im.load()
        _to_rgb(im).save(jpg, "JPEG", quality=95, subsampling=0)


def _was_cmyk(tiff: Path) -> bool:
    with Image.open(tiff) as im:
        return im.mode == "CMYK"


def copy_metadata(tiff: Path, jpg: Path, exiftool: str) -> None:
    args = ["-overwrite_original", "-tagsFromFile", str(tiff), "-all:all", "-icc_profile"]
    if _was_cmyk(tiff):  # pixels were converted to RGB, a CMYK profile would be wrong
        args.append("-ICC_Profile:all=")
    args.append(str(jpg))
    try:
        run_exiftool(args, exiftool)
    except ExifToolError as exc:
        raise RuntimeError(f"metadata copy failed: {exc}") from exc


def _read(path: Path, exiftool: str) -> dict:
    tags = [t for t, _ in TEXT_FIELDS] + [REGION_FIELD[0]]
    out = run_exiftool(["-json", "-struct", "-charset", "utf8", *[f"-{t}" for t in tags], str(path)], exiftool)
    return json.loads(out)[0]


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
    for tag, key in TEXT_FIELDS:
        if src.get(key) not in (None, "") and src.get(key) != dst.get(key):
            raise ValueError(f"{tag} differs: TIFF {src.get(key)!r}, JPEG {dst.get(key)!r}")
    if src.get(REGION_FIELD[1]) and not dst.get(REGION_FIELD[1]):
        raise ValueError(f"{REGION_FIELD[0]} (face regions) lost")


def process(tiff: Path, root: Path, dest: Path, exiftool: str, dry_run: bool) -> str:
    jpg = tiff.with_suffix(".jpg")
    target = dest_path(tiff, root, dest)
    if jpg.exists():
        return "skipped"
    if target.exists():
        raise FileExistsError(f"destination already exists: {target}")
    if dry_run:
        return "converted"
    try:
        convert(tiff, jpg)
        copy_metadata(tiff, jpg, exiftool)
        verify(tiff, jpg, exiftool)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tiff), str(target))
    except BaseException:
        jpg.unlink(missing_ok=True)
        raise
    return "converted"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    p.add_argument("--dest", type=Path, default=DEFAULT_DEST, help="where the TIFF originals are moved")
    p.add_argument("--dry-run", action="store_true", help="list what would happen, change nothing")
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
    log.info("%d TIFF files under %s%s", len(tiffs), root, " (dry run)" if args.dry_run else "")

    counts = {"converted": 0, "skipped": 0, "failed": 0}
    for tiff in tiffs:
        try:
            result = process(tiff, root, dest, exiftool, args.dry_run)
            counts[result] += 1
            log.info("%s: %s", result, tiff)
        except Exception as exc:  # one bad file must not stop the batch
            counts["failed"] += 1
            log.error("FAILED %s: %s", tiff, exc)
    log.info("converted %d, skipped %d, failed %d (log: %s)",
             counts["converted"], counts["skipped"], counts["failed"], logfile)
    return 1 if counts["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
