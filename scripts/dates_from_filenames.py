"""Write EXIF DateTimeOriginal into JPEGs from the date prefix of their filenames.

Prefix: YYYY_MM_DD, a month or day that is not known is 00, a trailing ~ marks an approximate date
(1968_00_00-name.jpg, 1910_00_00~-name.jpg). Unknown parts become 01. Files with the same date get distinct
times so viewers keep the filename order: a series (the name up to its first digits, deni_0541 for deni_0541aa
and deni_0541b) gets one minute from 12:00:00 on, its parts one second each, so files can be added to a series
later without moving another one. The filename date always replaces an existing DateTimeOriginal (the old value
is logged) and only files whose date differs are written, so running it again after adding files is cheap.
Files without a date prefix are never touched. Nothing but DateTimeOriginal may change: every other tag and the
image data are compared before and after, and a file that differs is restored.

    uv run python scripts/dates_from_filenames.py --dry-run
    uv run python scripts/dates_from_filenames.py
    uv run python scripts/dates_from_filenames.py --workers 4

With --immich-url the date of the files written in this run is also set in Immich (only the date of the asset,
through its API); --date-resync sets it for every dated file. The API key is read from the IMMICH_API_KEY environment variable and
--immich-root is the folder that --root is on the server (Immich finds assets by their server-side path):

    uv run python scripts/dates_from_filenames.py --immich-url http://server:2283 --immich-root /mnt/photos
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import re
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path, PurePosixPath

import httpx

from genea.exiftool import ExifToolError, run_exiftool

DEFAULT_ROOT = Path(r"D:\Foto DB")
JPEG_SUFFIXES = {".jpg", ".jpeg"}
CHUNK = 200
WORKERS = 4
DAY_SECONDS = 12 * 3600  # 12:00:00 .. 23:59:59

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


def series_key(name: str) -> str:
    """Date prefix plus the rest of the name cut after its first run of digits, extension dropped.

    deni_0541aa, deni_0541b and deni_0541a2-k01 are parts of one series; a name without digits is a series of its own.
    """
    m = PREFIX.match(name)
    prefix, rest = (m[0], name[m.end():]) if m else ("", name)
    rest = rest.rsplit(".", 1)[0] if "." in rest else rest
    first = re.search(r"\d+", rest)
    return prefix + (rest[:first.end()] if first else rest)


def assign_times(files: list[Path]) -> dict[Path, str]:
    """Time for every file with a valid date prefix, in filename order within each date.

    Files with the same base date are one group (across folders). Series of a group are sorted by name and
    get one minute each (ceil(parts / 60) minutes when bigger); the parts of a series get one second each.
    A day holds 720 minutes after 12:00; the rest is clamped to 23:59:59 with a warning.
    """
    groups: dict[str, list[Path]] = {}
    for path in files:
        try:
            base = parse_prefix(path.name)
        except InvalidDate:
            continue
        if base is not None:
            groups.setdefault(base, []).append(path)
    times: dict[Path, str] = {}
    for base, members in groups.items():
        series: dict[str, list[Path]] = {}
        for path in sorted(members, key=lambda p: p.name):
            series.setdefault(series_key(path.name), []).append(path)
        minute = 0
        for key in sorted(series):
            for i, path in enumerate(series[key]):
                seconds = minute * 60 + i
                if seconds >= DAY_SECONDS:
                    log.warning("more than %d minutes of files on %s, clamping %s to 23:59:59", DAY_SECONDS // 60, base[:10], path)
                    seconds = DAY_SECONDS - 1
                total = 12 * 3600 + seconds
                times[path] = f"{base[:10]} {total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"
            minute += math.ceil(len(series[key]) / 60)
    return times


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


def camera_timed(paths: list[Path], exiftool: str, workers: int = 1) -> set[Path]:
    """Files whose time was written by a camera or phone (they carry a sub-second or time-zone offset tag)."""
    found: set[Path] = set()
    chunks = [paths[i:i + CHUNK] for i in range(0, len(paths), CHUNK)]

    def read_chunk(chunk: list[Path]) -> list[dict]:
        out = run_exiftool(["-json", "-charset", "utf8", "-EXIF:SubSecTimeOriginal", "-EXIF:OffsetTimeOriginal",
                            *[str(p) for p in chunk]], exiftool)
        return json.loads(out)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for rows in pool.map(read_chunk, chunks):
            for row in rows:
                if str(row.get("SubSecTimeOriginal") or "").strip() or str(row.get("OffsetTimeOriginal") or "").strip():
                    found.add(Path(row["SourceFile"]))
    return found


DEFAULT_CACHE = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "genea" / "dates_from_filenames_cache.json"


def load_cache(path: Path) -> dict[str, dict]:
    """Per file: size, mtime, existing DateTimeOriginal and whether it is a camera time. Empty when unreadable."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_cache(path: Path, cache: dict[str, dict]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        log.warning("could not save the cache %s: %s", path, exc)


def file_stamp(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_size, st.st_mtime_ns


class MetadataChanged(RuntimeError):
    """ExifTool changed something besides DateTimeOriginal; the file was restored."""


IGNORED_GROUPS = {"ExifTool", "System", "Composite"}
IGNORED_TAGS = {
    "ExifIFD:DateTimeOriginal",  # the only tag a write may change; an XMP or maker-note copy is not touched
    # A byte offset ExifTool recomputes whenever it rewrites the EXIF block. In JPEGs exported from a Sony ARW it
    # already points past the end of the file (no hidden data exists), so it is a stale pointer, not metadata.
    # HiddenDataLength and HiddenData stay compared.
    "Sony:HiddenDataOffset",
    # Where the embedded thumbnail starts in the file. ExifTool recomputes it whenever the EXIF block changes size,
    # for example when it adds DateTimeOriginal to a JPEG that had none (a PNG converted to JPG). The thumbnail
    # itself (ThumbnailLength, ThumbnailImage) stays compared.
    "IFD1:ThumbnailOffset",
}
# Tags ExifTool adds when it has to create the EXIF block of a JPEG that had none. Allowed only as additions
# (the tag was absent before); a changed or removed tag is always a difference.
STRUCTURE_TAGS = {
    "File:ExifByteOrder", "ExifIFD:ExifVersion", "ExifIFD:ComponentsConfiguration", "ExifIFD:ColorSpace",
    "IFD0:XResolution", "IFD0:YResolution", "IFD0:ResolutionUnit", "IFD0:YCbCrPositioning",
}


def snapshot_files(paths: list[Path], exiftool: str) -> dict[Path, dict[str, object]]:
    """Every tag of each file plus the hash of its image data, minus what a date write may change."""
    out = run_exiftool(["-json", "-charset", "utf8", "-a", "-G1", "-s", "-all", "-ImageDataMD5",
                        *[str(p) for p in paths]], exiftool)
    result: dict[Path, dict[str, object]] = {}
    for row in json.loads(out):
        tags = {}
        for key, value in row.items():
            group, _, tag = key.partition(":")
            if key == "SourceFile" or group in IGNORED_GROUPS or key in IGNORED_TAGS:
                continue
            tags[key] = value
        result[Path(row["SourceFile"])] = tags
    return result


def _backup(path: Path) -> Path:
    return path.with_name(path.name + "_original")


def _write_args(path: Path, value: str) -> list[str]:
    # No -overwrite_original: ExifTool keeps <name>_original until the result is verified. -P keeps the mtime.
    return ["-P", f"-EXIF:DateTimeOriginal={value}", str(path)]


def _write_one(path: Path, value: str, exiftool: str) -> None:
    run_exiftool(_write_args(path, value), exiftool)


def _retry(action, attempts: int = 4):
    """Run action(); a file briefly locked by a scanner or indexer gets a few more tries."""
    for n in range(attempts):
        try:
            return action()
        except PermissionError:
            if n == attempts - 1:
                raise
            time.sleep(0.5 * (n + 1))


def _drop_backup(path: Path, backup: Path) -> None:
    """Delete the backup; the file keeps the permissions of the original (ExifTool may write a new file)."""
    if not backup.exists():
        return
    shutil.copymode(backup, path)

    def unlink() -> None:
        try:
            backup.unlink()
        except PermissionError:  # a read-only original was renamed to the backup
            os.chmod(backup, 0o666)
            backup.unlink()

    _retry(unlink)


def _verify(items: list[tuple[Path, str]], before: dict[Path, dict[str, object]], exiftool: str) -> dict[Path, Exception | None]:
    """Per file: None when it holds its value and nothing else changed (backup removed), else restored and why."""
    paths = [p for p, _ in items]
    try:
        dates = read_dates(paths, exiftool)
        after = snapshot_files(paths, exiftool)
    except ExifToolError as exc:
        dates, after, error = {}, {}, exc
    else:
        error = None
    result: dict[Path, Exception | None] = {}
    for path, value in items:
        backup = _backup(path)
        problem: Exception | None = error
        if problem is None and dates.get(path) != value:
            problem = ValueError(f"DateTimeOriginal is {dates.get(path)!r} after writing, expected {value!r}")
        elif problem is None:
            was, now = before.get(path, {}), after.get(path, {})
            changed = sorted(k for k in was.keys() | now.keys()
                             if was.get(k) != now.get(k) and not (k in STRUCTURE_TAGS and k not in was))
            if changed:
                problem = MetadataChanged(f"REVERTED {path}: {', '.join(changed)} changed")
                log.error("%s", problem)
        try:
            if problem is None:
                _drop_backup(path, backup)
            elif backup.exists():
                _retry(lambda: os.replace(backup, path))
        except OSError as exc:  # never lose the backup, never stop the run
            problem = OSError(f"{path}: could not finish, the original is kept at {backup}: {exc}")
        result[path] = problem
    return result


def write_dates(items: list[tuple[Path, str]], exiftool: str, workers: int = 1) -> dict[Path, Exception | None]:
    """Write each file's own value in batches and verify every file; only DateTimeOriginal may change.

    ExifTool keeps <name>_original during the write. A file whose date is wrong or whose other tags or image data
    differ is restored from it. A leftover <name>_original from an earlier run makes that file fail untouched.
    Returns None for a file that now holds the value, otherwise the exception that explains why not.
    """
    result: dict[Path, Exception | None] = {p: None for p, _ in items}
    chunks = [items[i:i + CHUNK] for i in range(0, len(items), CHUNK)]

    def write_chunk(chunk: list[tuple[Path, str]]) -> dict[Path, Exception]:
        failures: dict[Path, Exception] = {}
        ready = []
        for path, value in chunk:
            if _backup(path).exists():
                failures[path] = FileExistsError(f"{_backup(path)} exists from an earlier run; check it and remove it")
            else:
                ready.append((path, value))
        if not ready:
            return failures
        try:
            before = snapshot_files([p for p, _ in ready], exiftool)
        except ExifToolError as exc:
            return {**failures, **{p: exc for p, _ in ready}}
        args: list[str] = []
        for path, value in ready:
            args += [*_write_args(path, value), "-execute"]
        try:
            run_exiftool(args, exiftool, timeout=600)
        except ExifToolError:
            pass  # the verification below finds out which files did not get their date
        for path, problem in _verify(ready, before, exiftool).items():
            if problem is not None and not isinstance(problem, MetadataChanged):
                value = dict(ready)[path]
                try:  # one more try on its own
                    _write_one(path, value, exiftool)
                except ExifToolError as exc:
                    problem = exc
                else:
                    problem = _verify([(path, value)], before, exiftool)[path]
            if problem is not None:
                failures[path] = problem
        return failures

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for n, failures in enumerate(pool.map(write_chunk, chunks), 1):
            result.update(failures)
            log.info("written: %d/%d files", min(n * CHUNK, len(items)), len(items))
    return result


class ImmichError(RuntimeError):
    """Immich refused a request or could not be reached."""


def immich_path(path: Path, root: Path, server_root: str) -> str:
    """Path of a local file as Immich knows it, with server_root standing in for root."""
    return str(PurePosixPath(server_root) / PurePosixPath(*path.relative_to(root).parts))


def immich_iso(value: str) -> str:
    """EXIF "YYYY:MM:DD HH:MM:SS" as the ISO timestamp Immich takes."""
    return f"{value[0:4]}-{value[5:7]}-{value[8:10]}T{value[11:19]}.000Z"


def immich_set_date(client: httpx.Client, server_path: str, value: str) -> bool:
    """Set dateTimeOriginal of the asset stored at server_path. False when Immich has no such asset."""
    try:
        found = client.post("/api/search/metadata", json={"originalPath": server_path, "size": 10})
        found.raise_for_status()
        items = found.json().get("assets", {}).get("items", [])
        match = next((a for a in items if a.get("originalPath") == server_path), None)
        if match is None:
            return False
        done = client.put(f"/api/assets/{match['id']}", json={"dateTimeOriginal": immich_iso(value)})
        done.raise_for_status()
    except httpx.HTTPError as exc:
        raise ImmichError(str(exc)) from exc
    return True


def push_to_immich(dates: dict[Path, str], root: Path, server_root: str, url: str, key: str,
                   workers: int, dry_run: bool) -> tuple[int, int, int]:
    """Set the date of every file in Immich. Returns (updated, not found in Immich, failed)."""
    updated = missing = failed = 0
    if dry_run:
        for path, value in dates.items():
            log.info("would set Immich date to %s: %s", value, immich_path(path, root, server_root))
        return len(dates), 0, 0
    with httpx.Client(base_url=url.rstrip("/"), headers={"x-api-key": key}, timeout=60) as client:
        def one(item: tuple[Path, str]) -> tuple[Path, bool | Exception]:
            path, value = item
            try:
                return path, immich_set_date(client, immich_path(path, root, server_root), value)
            except ImmichError as exc:
                return path, exc

        with ThreadPoolExecutor(max_workers=workers) as pool:
            for n, (path, outcome) in enumerate(pool.map(one, dates.items()), 1):
                if outcome is True:
                    updated += 1
                elif outcome is False:
                    missing += 1
                    log.warning("not found in Immich: %s", immich_path(path, root, server_root))
                else:
                    failed += 1
                    log.error("Immich FAILED %s: %s", path, outcome)
                if n % 200 == 0:
                    log.info("immich: %d/%d files", n, len(dates))
    return updated, missing, failed


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    p.add_argument("--dry-run", action="store_true", help="list what would happen, change nothing")
    p.add_argument("--workers", type=int, default=WORKERS, help=f"parallel ExifTool processes (default {WORKERS})")
    p.add_argument("--cache", type=Path, help=f"file that remembers each file's existing date (default {DEFAULT_CACHE})")
    p.add_argument("--no-cache", action="store_true", help="read every file and do not save the cache")
    p.add_argument("--immich-url", help="also set the date of each file in Immich through its API (key in IMMICH_API_KEY)")
    p.add_argument("--date-resync", action="store_true",
                   help="with --immich-url: set the date in Immich for every dated file, not only the ones written in this run")
    p.add_argument("--immich-root", help="folder that --root is on the Immich server, e.g. /mnt/photos")
    args = p.parse_args(argv)
    args.workers = max(1, args.workers)
    immich_key = os.environ.get("IMMICH_API_KEY", "")
    if args.immich_url and not (args.immich_root and (immich_key or args.dry_run)):
        p.error("--immich-url needs --immich-root and the IMMICH_API_KEY environment variable")
    if args.date_resync and not args.immich_url:
        p.error("--date-resync needs --immich-url")

    logfile = Path.cwd() / f"dates_from_filenames_{datetime.now():%Y%m%d_%H%M%S}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(logfile, encoding="utf-8")],
    )
    exiftool = require_exiftool()
    jpegs = find_jpegs(args.root)
    log.info("%d JPEG files under %s%s, %d workers", len(jpegs), args.root, " (dry run)" if args.dry_run else "", args.workers)

    dated: list[Path] = []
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
            dated.append(path)

    targets = assign_times(dated)
    # The existing date of a file is read from the file only when its size or modification time is not the one
    # the cache saw last time; the cache lives outside the photo folders.
    cache_path = args.cache or DEFAULT_CACHE
    cache: dict[str, dict] = {} if args.no_cache else load_cache(cache_path)
    stamps = {p: file_stamp(p) for p in dated}
    existing: dict[Path, str | None] = {}
    reread: list[Path] = []
    for path in dated:
        hit = cache.get(str(path))
        if hit and stamps[path] is not None and (hit.get("s"), hit.get("m")) == stamps[path]:
            existing[path] = hit.get("d")
        else:
            reread.append(path)
    existing.update(read_dates(reread, exiftool, args.workers, "read existing dates"))
    for path in reread:
        if stamps[path] is None:
            cache.pop(str(path), None)
        else:
            cache[str(path)] = {"s": stamps[path][0], "m": stamps[path][1], "d": existing[path], "c": None}
    log.info("existing dates: %d from the cache, %d read from the files", len(dated) - len(reread), len(reread))
    to_write = [(p, targets[p]) for p in dated if existing[p] != targets[p]]
    unchanged = len(dated) - len(to_write)
    file_dates: dict[Path, str] = {p: targets[p] for p in dated if existing[p] == targets[p]}  # already correct
    # A phone or camera photo whose own time is already on the filename's date keeps it (the filename of such a
    # photo carries the date; replacing the time would throw away the real capture time).
    same_day = [p for p, value in to_write if existing[p] and existing[p][:10] == value[:10]]
    unknown = [p for p in same_day if str(p) in cache and cache[str(p)].get("c") is None]
    if unknown:
        cameras = camera_timed(unknown, exiftool, args.workers)
        for path in unknown:
            cache[str(path)]["c"] = path in cameras
    kept = {p for p in same_day if cache.get(str(p), {}).get("c")}
    for path in sorted(kept):
        file_dates[path] = existing[path]
        log.info("kept camera time %s: %s", existing[path], path)
    to_write = [(p, v) for p, v in to_write if p not in kept]

    updated = failed = 0
    written: dict[Path, str] = {}
    if args.dry_run:
        written = dict(to_write)
        updated = len(to_write)
        for path, value in to_write:
            log.info("would update %s -> %s: %s", existing[path] or "no date", value, path)
    else:
        values = dict(to_write)
        for path, error in write_dates(to_write, exiftool, args.workers).items():
            if error is None:
                updated += 1
                written[path] = values[path]
                log.info("updated %s -> %s: %s", existing[path] or "no date", values[path], path)
            else:
                failed += 1
                log.error("FAILED %s: %s", path, error)
        for path, value in written.items():  # the write changed size and maybe mtime: remember what we wrote
            stamp = file_stamp(path)
            if stamp is not None:
                cache[str(path)] = {"s": stamp[0], "m": stamp[1], "d": value, "c": cache.get(str(path), {}).get("c")}
    if not args.no_cache:
        save_cache(cache_path, cache)
    log.info("updated %d, unchanged %d, no prefix %d, invalid %d, failed %d, kept camera time %d (log: %s)",
             updated, unchanged, no_prefix, invalid, failed, len(kept), logfile)
    if args.immich_url:
        to_push = {**file_dates, **written} if args.date_resync else written
        done, missing, immich_failed = push_to_immich(to_push, args.root, args.immich_root, args.immich_url,
                                                      immich_key, args.workers, args.dry_run)
        log.info("immich: set %d%s, not found %d, failed %d", done, " (dry run)" if args.dry_run else "", missing, immich_failed)
        failed += immich_failed
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
