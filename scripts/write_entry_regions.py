r"""Write a labelled box per person into matrika images, from the `Entry region:` line of each .md.

The box goes into XMP-MP:RegionInfoMP (digiKam shows it, Immich ignores it, so no people are
created there). MWG regions (faces) are never touched.

WARNING: do not edit boxed images in digiKam with metadata write-back on: digiKam then adds an
MWG face region with the same name, and Immich turns that into a person.

    uv run python scripts/write_entry_regions.py --root "D:\Foto DB"                      # dry run, writes nothing
    uv run python scripts/write_entry_regions.py --root "D:\Foto DB" --apply --limit 5 \
        --backup-dir "D:\Foto DB entry-region backup"                                   # trial on the first 5
    uv run python scripts/write_entry_regions.py --root "D:\Foto DB" --restore --backup-dir "..." [--apply]

Safety of --apply: each image is changed on a temp copy; the original is replaced only after the copy keeps
the same image data hash and the same value for every other tag, and a byte-identical backup exists in
--backup-dir (outside --root, never overwritten, manifest.jsonl lists every change). Only JPEGs with
orientation 1 are touched; file times are kept. Any failed check leaves the original as it was.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tiff_to_jpeg import positive_int, require_exiftool  # noqa: E402

from genea.exiftool import run_exiftool  # noqa: E402

DEFAULT_ROOT = Path(r"D:\Foto DB")
log = logging.getLogger("write_entry_regions")

SAFE_SUFFIXES = (".jpg", ".jpeg")  # the only image types the apply step touches
TEMP_SUFFIX = ".eg-tmp"
MANIFEST = "manifest.jsonl"
_EXEMPT_PREFIXES = ("System:", "ExifTool:")  # file system fields and ExifTool's own bookkeeping
# HasExtendedXMP is the digest of the extended-XMP block (XMP over 64 KB); it is recomputed on every rewrite,
# while the XMP tags inside the block are compared like all other tags, so real changes there are still caught.
_EXEMPT_KEYS = {"XMP-xmpNote:HasExtendedXMP"}
TOOLKIT = "XMP-x:XMPToolkit"  # ExifTool stamps its version here on every XMP rewrite; the old value is written back
_manifest_lock = threading.Lock()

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


def snapshot(image: Path, exiftool: str) -> dict:
    """Every tag of the image, all groups, duplicates included."""
    return json.loads(run_exiftool(["-j", "-a", "-G1", "-s", "-struct", str(image)], exiftool))[0]


def comparable(snap: dict) -> dict:
    """A snapshot without what a region write may legitimately change: the MP regions themselves,
    file system fields and ExifTool's bookkeeping. Everything else must stay identical."""
    return {k: v for k, v in snap.items()
            if k != "SourceFile" and not k.startswith(_EXEMPT_PREFIXES) and k not in _EXEMPT_KEYS
            and not k.startswith("XMP-MP:")}


def image_hash(image: Path, exiftool: str) -> str:
    """ExifTool's hash of the image data (not the metadata)."""
    out = run_exiftool(["-s3", "-ImageDataHash", str(image)], exiftool).strip()
    if not out:
        raise RuntimeError(f"cannot hash the image data of {image}")
    return out


def _orientation(image: Path, exiftool: str) -> int | None:
    value = json.loads(run_exiftool(["-j", "-n", "-Orientation", str(image)], exiftool))[0].get("Orientation")
    return int(value) if value is not None else None


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_regions(path: Path, merged: list[dict[str, str]], exiftool: str, toolkit: str | None = None) -> None:
    regions = ",".join(_struct(r) for r in merged)
    args = ["-overwrite_original", "-struct", f"-XMP-MP:RegionInfoMP={{Regions=[{regions}]}}"]
    if toolkit is not None:
        args.append(f"-{TOOLKIT}={toolkit}")  # keep the XMP packet's creator string as it was
    run_exiftool(args + [str(path)], exiftool)


def safe_write(image: Path, merged: list[dict[str, str]], exiftool: str, backup_dir: Path, rel: Path) -> None:
    """Write the MP regions without touching anything else.

    Works on a temp copy; the original is replaced only after the copy passed three checks (image data
    hash, all other metadata, expected regions) and a byte-identical backup exists. Any failure leaves
    the original as it was."""
    backup = backup_dir / rel
    tmp = image.with_name(image.name + TEMP_SUFFIX)
    if backup.exists():
        raise FileExistsError(f"backup already exists, not overwriting it: {backup}")
    if tmp.exists():
        raise FileExistsError(f"leftover temp file from an earlier run, check it first: {tmp}")
    stat = image.stat()
    sha_before = _sha256(image)
    pixels = image_hash(image, exiftool)
    raw = snapshot(image, exiftool)
    before, toolkit = comparable(raw), raw.get(TOOLKIT)
    try:
        shutil.copy2(image, tmp)
        _write_regions(tmp, merged, exiftool, toolkit)
        if image_hash(tmp, exiftool) != pixels:
            raise RuntimeError(f"verification failed, image data changed: {image}")
        after = comparable(snapshot(tmp, exiftool))
        if toolkit is None:
            after.pop(TOOLKIT, None)  # the image had no XMP at all, so ExifTool legitimately adds its stamp
        if after != before:
            raise RuntimeError(f"verification failed, other metadata changed: {image}")
        if _existing_regions(tmp, exiftool) != merged:
            raise RuntimeError(f"verification failed, regions are not as expected: {image}")
        backup.parent.mkdir(parents=True, exist_ok=True)
        with open(image, "rb") as src, open(backup, "xb") as dst:  # 'x': never overwrite a backup
            shutil.copyfileobj(src, dst)
        shutil.copystat(image, backup)
        if _sha256(backup) != sha_before:
            backup.unlink()
            raise RuntimeError(f"backup is not identical to the original: {image}")
        os.replace(tmp, image)
        os.utime(image, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        if image_hash(image, exiftool) != pixels:  # cannot happen after the checks above; undo if it does
            shutil.copy2(backup, image)
            raise RuntimeError(f"verification failed after the replace, original restored: {image}")
    finally:
        tmp.unlink(missing_ok=True)
    with _manifest_lock, open(backup_dir / MANIFEST, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"image": rel.as_posix(), "sha256_before": sha_before,
                             "sha256_after": _sha256(image), "time": datetime.now().isoformat(timespec="seconds")},
                            ensure_ascii=False) + "\n")


def process(md: Path, exiftool: str, apply: bool, backup_dir: Path | None = None, root: Path | None = None) -> str:
    """"written", "unchanged", "no_region" or "skipped:<reason>"; raises on a bad rectangle.

    Existing MP entries (digiKam keeps its people there) are all kept; only entries that have a
    rectangle and a name of this file are ours and get replaced. Writing needs a backup_dir."""
    rect = parse_entry_region(md.read_text(encoding="utf-8-sig"))
    if rect is None:
        return "no_region"
    image = find_image(md)
    if image is None:
        return "skipped:no image next to the .md (a PDF cannot hold regions)"
    names = names_from_filename(md.stem)
    if not names:
        return "skipped:file name does not follow the register convention"
    if image.suffix.lower() not in SAFE_SUFFIXES:
        return "skipped:only JPEG images are written"
    orientation = _orientation(image, exiftool)
    if orientation not in (None, 1):
        return f"skipped:image is stored rotated (EXIF orientation {orientation}), the box would not match"
    existing = _existing_regions(image, exiftool)
    kept = [r for r in existing if not ("Rectangle" in r and r.get("PersonDisplayName") in names)]
    merged = kept + [{"PersonDisplayName": name, "Rectangle": _rectangle(rect)} for name in names]
    if existing == merged:
        return "unchanged"
    if apply:
        if backup_dir is None:
            raise ValueError("a backup_dir is required to write")
        safe_write(image, merged, exiftool, backup_dir, image.relative_to(root) if root else Path(image.name))
    return "written"


def restore(backup_dir: Path, root: Path, apply: bool) -> dict[str, int]:
    """Put every backed-up original back (dry run unless apply)."""
    counts = {"restored": 0, "already original": 0, "missing": 0}
    for backup in sorted(backup_dir.rglob("*")):
        if not backup.is_file() or backup.name == MANIFEST:
            continue
        target = root / backup.relative_to(backup_dir)
        if not target.exists():
            counts["missing"] += 1
            log.warning("not restored, the file is gone: %s", target)
        elif _sha256(target) == _sha256(backup):
            counts["already original"] += 1
        else:
            counts["restored"] += 1
            log.info("%s: %s", "restoring" if apply else "would restore", target)
            if apply:
                tmp = target.with_name(target.name + TEMP_SUFFIX)
                try:
                    shutil.copy2(backup, tmp)
                    os.replace(tmp, target)
                finally:
                    tmp.unlink(missing_ok=True)
    return counts


def _has_region_line(md: Path) -> bool:
    return re.search(r"^\s*Entry region:", md.read_text(encoding="utf-8-sig"), re.MULTILINE) is not None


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
    p.add_argument("--backup-dir", type=Path, help="where originals are copied before they are changed "
                   "(required with --apply; must be outside --root; never overwritten)")
    p.add_argument("--limit", type=positive_int, help="handle only the first N files that have an Entry region line")
    p.add_argument("--restore", action="store_true",
                   help="put the originals from --backup-dir back (dry run unless --apply)")
    p.add_argument("--workers", type=positive_int, default=1, help="files handled in parallel (default 1)")
    args = p.parse_args(argv)
    if (args.apply or args.restore) and args.backup_dir is None:
        p.error("--backup-dir is required with --apply and --restore")
    if args.backup_dir is not None and args.backup_dir.resolve().is_relative_to(args.root.resolve()):
        p.error("--backup-dir must be outside --root (a backup inside would be rescanned and mirrored)")

    logfile = Path.cwd() / f"write_entry_regions_{datetime.now():%Y%m%d_%H%M%S}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(logfile, encoding="utf-8")],
    )
    exiftool = require_exiftool()
    if args.restore:
        counts = restore(args.backup_dir, args.root, args.apply)
        log.info("%s%s (log: %s)", ", ".join(f"{k} {v}" for k, v in counts.items()),
                 "" if args.apply else " (dry run, use --apply to restore)", logfile)
        return 1 if counts["missing"] else 0
    mds = find_mds(args.root)
    if args.limit:
        mds = [m for m in mds if _has_region_line(m)][:args.limit]
    log.info("%d .md files under %s%s", len(mds), args.root, "" if args.apply else " (dry run, use --apply to write)")

    counts = {"written": 0, "unchanged": 0, "no_region": 0, "skipped": 0, "failed": 0}

    def work(md: Path):
        try:
            return md, process(md, exiftool, args.apply, args.backup_dir, args.root)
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
