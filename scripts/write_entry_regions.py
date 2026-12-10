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
import difflib
import hashlib
import json
import logging
import os
import re
import shutil
import sys
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tiff_to_jpeg import positive_int, require_exiftool  # noqa: E402

from genea.exiftool import run_exiftool  # noqa: E402

DEFAULT_ROOT = Path(r"D:\Foto DB")
DEFAULT_BACKUP = Path(r"D:\Foto DB entry-region backup")
log = logging.getLogger("write_entry_regions")

RECT_TOLERANCE = 0.0015  # boxes are written with 3 decimals; digiKam rounds differently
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


# One register book word: rodny / krstny / krsny / rodny_krstny / svadobny / sobasny / umrtny, then 'zaznam'.
# Matched on an accent-folded copy of the stem, with '-' or '_' as separators ('rodny-zaznam' is a typo seen in the archive).
_BOOK_WORD = re.compile(r"(?:^|(?<=[-_]))(?:rodny[-_](?:krstny|krsny)|rodny|krstny|krsny|svadobny|sobasny|umrtny)[-_]zaznam",
                        re.IGNORECASE)


def _fold(text: str) -> str:
    """Lower-case-able copy of the same length with accents removed (so indexes stay valid)."""
    return "".join(unicodedata.normalize("NFD", c)[0] for c in text)


def names_from_filename(stem: str) -> list[str]:
    """Names of the file name convention `<date>-<Surname>_<Given>[-<Surname2>_<Given2>]-<book>[_suffix]`.

    Returns [] whenever the label would be unreliable: no or several book words, a part that is not
    'Surname_Given' (a lone word, a digit), or a suffix with a space other than ' - Copy'."""
    matches = list(_BOOK_WORD.finditer(_fold(stem)))
    if len(matches) != 1:
        return []
    m = matches[0]
    suffix = stem[m.end():]
    if " " in re.sub(r"^ - Copy(?: \(\d+\))?$", "", suffix):
        return []
    head = stem[:m.start()]
    parts = [p.strip() for p in head.replace("_-", "-").split("-")]
    parts = [p for p in parts if p and not re.fullmatch(r"[0-9_]+", p)]  # dates, wherever they sit
    if not parts or any("_" not in p or re.search(r"[0-9]", p) for p in parts):
        return []
    names = [p.replace("_", " ").strip() for p in parts]
    # a marriage file name may join bride and groom with '_' in one part: 'Polyak_Adamus_Hazucha_Maria'
    if len(names) == 1 and re.search(r"svadobny|sobasny", m.group(0), re.IGNORECASE) and len(names[0].split()) == 4:
        words = names[0].split()
        names = [" ".join(words[:2]), " ".join(words[2:])]
    return names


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


def comparable(snap: dict, extra_exempt: tuple[str, ...] = ()) -> dict:
    """A snapshot without what a region write may legitimately change: the MP regions themselves,
    file system fields and ExifTool's bookkeeping (plus extra_exempt prefixes). Everything else must stay identical."""
    return {k: v for k, v in snap.items()
            if k != "SourceFile" and not k.startswith(_EXEMPT_PREFIXES + extra_exempt) and k not in _EXEMPT_KEYS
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


def _expect(condition: bool, what: str, image: Path) -> None:
    if not condition:
        raise RuntimeError(f"verification failed, {what}: {image}")


def _safe_rewrite(image: Path, exiftool: str, backup_dir: Path, rel: Path, write, check,
                  extra_exempt: tuple[str, ...] = ()) -> None:
    """Change an image's metadata without touching anything else.

    `write(tmp, toolkit)` changes a temp copy; the original is replaced only after the copy passed the checks
    (image data hash, all other metadata, `check(tmp)`) and a byte-identical backup exists. Any failure leaves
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
    before, toolkit = comparable(raw, extra_exempt), raw.get(TOOLKIT)
    try:
        shutil.copy2(image, tmp)
        write(tmp, toolkit)
        _expect(image_hash(tmp, exiftool) == pixels, "image data changed", image)
        after = comparable(snapshot(tmp, exiftool), extra_exempt)
        if toolkit is None:
            after.pop(TOOLKIT, None)  # the image had no XMP at all, so ExifTool legitimately adds its stamp
        _expect(after == before, "other metadata changed", image)
        check(tmp)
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


def safe_write(image: Path, merged: list[dict[str, str]], exiftool: str, backup_dir: Path, rel: Path) -> None:
    """Write the MP regions (see _safe_rewrite)."""
    _safe_rewrite(image, exiftool, backup_dir, rel,
                  write=lambda tmp, toolkit: _write_regions(tmp, merged, exiftool, toolkit),
                  check=lambda tmp: _expect(_existing_regions(tmp, exiftool) == merged,
                                            "regions are not as expected", image))


def _rect_of(value: str) -> tuple[float, float, float, float]:
    x, y, w, h = (float(v) for v in value.split(","))
    return x, y, w, h


def _close(a, b, tol: float = RECT_TOLERANCE) -> bool:
    return all(abs(p - q) <= tol for p, q in zip(a, b))


def _ours(existing: list[dict[str, str]], names: list[str]) -> list[dict[str, str]]:
    """The entries this script writes: a rectangle and a name of the file."""
    return [r for r in existing if "Rectangle" in r and r.get("PersonDisplayName") in names]


def _same_box(ours: list[dict[str, str]], rect) -> bool:
    try:
        return bool(ours) and all(_close(_rect_of(r["Rectangle"]), rect) for r in ours)
    except ValueError:
        return False


def _iou(a, b) -> float:
    """Overlap of two (x, y, w, h) boxes, 0 to 1."""
    ix = max(0.0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union > 0 else 0.0


def _boxes_at(existing: list[dict[str, str]], rect) -> list[dict[str, str]]:
    """MP entries sitting on this rectangle (strong overlap), whatever their name: digiKam renames our box."""
    found = []
    for r in existing:
        try:
            if "Rectangle" in r and _iou(_rect_of(r["Rectangle"]), rect) >= 0.5:
                found.append(r)
        except ValueError:
            continue
    return found


_NAME_NOISE = {"st", "nst", "ml", "jr", "sr", "sen", "jun"}


def person_tags_of(snap: dict) -> list[str]:
    """The person tags of an image: the leaf of every digiKam tag path that is not a system tag ('_year', '_documents' ...)."""
    tags = snap.get("XMP-digiKam:TagsList", snap.get("TagsList")) or []
    tags = [tags] if isinstance(tags, str) else tags
    people: list[str] = []
    for tag in tags:
        parts = str(tag).split("/")
        if len(parts) < 2 or parts[0].startswith("_") or parts[-1].startswith("_"):
            continue
        leaf = parts[-1].strip()
        if leaf and leaf not in people:
            people.append(leaf)
    return people


def person_tags(image: Path, exiftool: str) -> list[str]:
    return person_tags_of(json.loads(run_exiftool(["-j", "-struct", "-XMP-digiKam:TagsList", str(image)], exiftool))[0])


def _name_tokens(text: str) -> list[str]:
    words = re.findall(r"[a-z]+", _fold(text).lower())
    return [w for w in words if w not in _NAME_NOISE]


_GIVEN_GROUPS = [
    "jozef josephus jozsef josef joseph", "jan joannes johannes janos johann ivan ioannes", "stefan stephanus istvan stephan stepan",
    "michal michael mihaly", "juraj georgius gyorgy georg jiri", "andrej andreas andras", "pavol paulus pal paul",
    "peter petrus", "frantisek franciscus ferenc franz", "karol carolus karoly", "adam adamus", "anton antonius antal",
    "ignac ignatius ignatz", "martin martinus marton", "tomas thomas tamas", "mikulas nicolaus miklos",
    "alojz aloysius alajos", "vojtech adalbertus adalbert", "ludovit ludovicus lajos", "rudolf rodolphus rudolph",
    "maria mari", "anna anka", "katarina catharina katharina katalin kata kati", "alzbeta elisabeth elisabetha erzsebet erzsebeth elizabeth erzebet",
    "zuzana susanna zsuzsanna zsuzsa", "zofia sophia zsofia sofia", "helena ilona", "margita margit margaretha margareta",
    "rozalia rosalia", "juliana julianna julia", "barbora barbara borbala", "judita judith judit", "terezia theresia terezie tereza",
    "dorota dorothea", "vilemina wilhelmina",
]
_GIVEN_CANON = {alias: group.split()[0] for group in _GIVEN_GROUPS for alias in group.split()}


def match_tag(name: str, tags: list[str], year: int | None = None) -> str | None:
    """The person tag that is this name in another spelling (Borbala/Barbora, Josephus/Jozef), or None when unsure.

    The surname must be close; the given name must be a known variant or a close spelling; a tag with a birth year
    after the record's year cannot be its subject."""
    want = _name_tokens(name)
    if len(want) < 2:
        return None
    scored = []
    for tag in tags:
        have = _name_tokens(tag)
        if len(have) < 2:
            continue
        born = re.search(r"\b(1[6-9]\d\d|20\d\d)\b", tag)
        if year and born and int(born.group(1)) > year + 1:
            continue
        sur = difflib.SequenceMatcher(None, want[0], have[0]).ratio()
        if _GIVEN_CANON.get(want[1], want[1]) == _GIVEN_CANON.get(have[1], have[1]):
            giv = 1.0
        else:
            giv = difflib.SequenceMatcher(None, want[1], have[1]).ratio()
        if sur >= 0.7 and giv >= 0.7:
            scored.append((0.6 * sur + 0.4 * giv, tag))
    if not scored:
        return None
    scored.sort(reverse=True)
    if len(scored) > 1 and scored[0][0] - scored[1][0] < 0.05:
        return None  # two tags fit equally well: do not guess
    return scored[0][1]


def _record_year(stem: str) -> int | None:
    m = re.search(r"(?<!\d)(1[6-9]\d\d|20\d\d)(?!\d)", stem)
    return int(m.group(1)) if m else None


def _labels_for(image: Path, names: list[str], exiftool: str, year: int | None = None) -> list[str]:
    """Box labels: the person tag of the image for each name, the file name's own spelling when no tag fits."""
    tags = person_tags(image, exiftool)
    labels: list[str] = []
    for name in names:
        label = match_tag(name, tags, year) or name
        if label not in labels:
            labels.append(label)
    return labels


def load_written(backup_root: Path) -> set[str]:
    """Archive-relative paths (lower case, '/') of every image a manifest under backup_root says was written."""
    written: set[str] = set()
    if not backup_root.is_dir():
        return written
    for manifest in backup_root.rglob(MANIFEST):
        base = manifest.parent.relative_to(backup_root)
        for line in manifest.read_text(encoding="utf-8").splitlines():
            if line.strip():
                written.add((base / json.loads(line)["image"]).as_posix().lower())
    return written


def _prepare(md: Path, exiftool: str, names_override: list[str] | None = None):
    """Shared checks: (rect, image, names) or a skip/no_region message string.
    names_override gives the label names for a file whose name has no person in it."""
    rect = parse_entry_region(md.read_text(encoding="utf-8-sig"))
    if rect is None:
        return "no_region"
    image = find_image(md)
    if image is None:
        return "skipped:no image next to the .md (a PDF cannot hold regions)"
    names = names_override or names_from_filename(md.stem)
    if not names:
        return "skipped:file name does not follow the register convention"
    if image.suffix.lower() not in SAFE_SUFFIXES:
        return "skipped:only JPEG images are written"
    orientation = _orientation(image, exiftool)
    if orientation not in (None, 1):
        return f"skipped:image is stored rotated (EXIF orientation {orientation}), the box would not match"
    return rect, image, names


def _entry_key(r: dict[str, str]):
    return (r.get("PersonDisplayName") or "", r.get("Rectangle") or "")


def process(md: Path, exiftool: str, apply: bool, backup_dir: Path | None = None, root: Path | None = None,
            force: bool = False, names_override: list[str] | None = None, written_before: set[str] | None = None) -> str:
    """"written", "unchanged", "no_region" or "skipped:<reason>"; raises on a bad rectangle.

    The label of a box is the person tag of the image that matches the name (the file name's spelling when no tag
    fits). Existing MP entries (digiKam keeps its people there) are all kept; only entries on our rectangle are ours.
    A box that no longer matches the .md was edited outside (digiKam): left alone unless force. A box that was
    written earlier (written_before) and is gone now was removed on purpose: not added again. Needs a backup_dir."""
    prepared = _prepare(md, exiftool, names_override)
    if isinstance(prepared, str):
        return prepared
    rect, image, names = prepared
    existing = _existing_regions(image, exiftool)
    labels = _labels_for(image, names, exiftool, _record_year(md.stem))
    ours = _ours(existing, names + labels)
    if ours:
        if _same_box(ours, rect):
            return "unchanged"
        if not force:
            return ("skipped:the box in the image differs from the .md (edited in digiKam?); "
                    "--sync-back takes the image box over, --force-from-md overwrites it")
    else:
        renamed = _boxes_at(existing, rect)  # digiKam renames our box
        if renamed:
            if all(_close(_rect_of(r["Rectangle"]), rect) for r in renamed):
                return "unchanged"
            if not force:
                return ("skipped:the box in the image differs from the .md (edited in digiKam?); "
                        "--sync-back takes the image box over, --force-from-md overwrites it")
        rel_key = (image.relative_to(root) if root else Path(image.name)).as_posix().lower()
        if written_before and rel_key in written_before and not force:
            return "skipped:the box was written earlier and is gone from the image (removed on purpose?); not added again"
    kept = [r for r in existing if r not in ours]
    merged = kept + [{"PersonDisplayName": label, "Rectangle": _rectangle(rect)} for label in labels]
    if apply:
        if backup_dir is None:
            raise ValueError("a backup_dir is required to write")
        safe_write(image, merged, exiftool, backup_dir, image.relative_to(root) if root else Path(image.name))
    return "written"


def relabel(md: Path, exiftool: str, apply: bool, backup_dir: Path | None = None, root: Path | None = None,
            names_override: list[str] | None = None) -> str:
    """Rename the boxes this script wrote with a file name spelling to the person tags of the image.

    "relabelled", "unchanged", "no_region" or "skipped:<reason>". Only entries on the .md rectangle that carry the
    file name's labels are renamed; boxes you made or renamed in digiKam, and every other tag, stay as they are.
    A joined marriage label becomes one box per person."""
    prepared = _prepare(md, exiftool, names_override)
    if isinstance(prepared, str):
        return prepared
    rect, image, names = prepared
    existing = _existing_regions(image, exiftool)
    file_labels = set(names) | {" ".join(names)}
    old = []
    for r in existing:
        try:
            if "Rectangle" in r and r.get("PersonDisplayName") in file_labels and _close(_rect_of(r["Rectangle"]), rect):
                old.append(r)
        except ValueError:
            continue
    if not old:
        return "unchanged"
    tags = person_tags(image, exiftool)
    year = _record_year(md.stem)
    matched = [match_tag(n, tags, year) for n in names]
    if not any(matched):
        return "skipped:no person tag of the image matches the name"
    new_labels: list[str] = []
    for name, tag in zip(names, matched):
        label = tag or name
        if label not in new_labels:
            new_labels.append(label)
    rectangle = old[0]["Rectangle"]
    present = {r.get("PersonDisplayName") for r in existing if r not in old and "Rectangle" in r
               and _close(_rect_of(r["Rectangle"]), rect)}
    merged: list[dict[str, str]] = []
    inserted = False
    for r in existing:
        if r in old:
            if not inserted:
                merged += [{"PersonDisplayName": label, "Rectangle": rectangle} for label in new_labels if label not in present]
                inserted = True
            continue
        merged.append(r)
    if sorted(map(_entry_key, merged)) == sorted(map(_entry_key, existing)):
        return "unchanged"
    if apply:
        if backup_dir is None:
            raise ValueError("a backup_dir is required to write")
        safe_write(image, merged, exiftool, backup_dir, image.relative_to(root) if root else Path(image.name))
    return "relabelled"


def _as_list(value) -> list:
    return value if isinstance(value, list) else ([value] if value else [])


def _read_mwg(image: Path, exiftool: str) -> dict:
    return json.loads(run_exiftool(["-j", "-struct", "-XMP-mwg-rs:RegionInfo", str(image)], exiftool))[0].get("RegionInfo") or {}


def _faces_to_drop(info: dict, names: list[str], rect) -> list[int]:
    """Indexes of the MWG faces digiKam added for our box: a Face with a name of this file and the same area."""
    drop = []
    for i, reg in enumerate(_as_list(info.get("RegionList"))):
        area = reg.get("Area") or {}
        if reg.get("Type") == "Face" and reg.get("Name") in names and all(k in area for k in "XYWH"):
            top_left = (area["X"] - area["W"] / 2, area["Y"] - area["H"] / 2, area["W"], area["H"])
            if _close(top_left, rect, 0.003):
                drop.append(i)
    return drop


def _ex_value(value) -> str:
    """A nested value in ExifTool's structure syntax."""
    if isinstance(value, dict):
        return "{%s}" % ",".join(f"{k}={_ex_value(v)}" for k, v in value.items())
    if isinstance(value, list):
        return "[%s]" % ",".join(_ex_value(v) for v in value)
    return escape_struct(str(value))


def _remove_faces(path: Path, drop: set[int], exiftool: str, toolkit: str | None = None) -> None:
    info = _read_mwg(path, exiftool)
    keep = [r for i, r in enumerate(_as_list(info.get("RegionList"))) if i not in drop]
    arg = f"-XMP-mwg-rs:RegionInfo={_ex_value({**info, 'RegionList': keep})}" if keep else "-XMP-mwg-rs:RegionInfo="
    args = ["-overwrite_original", "-struct", arg]
    if toolkit is not None:
        args.append(f"-{TOOLKIT}={toolkit}")
    run_exiftool(args + [str(path)], exiftool)


def _backup_file(path: Path, backup_dir: Path, rel: Path) -> None:
    backup = backup_dir / rel
    backup.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "rb") as src, open(backup, "xb") as dst:  # 'x': never overwrite a backup
        shutil.copyfileobj(src, dst)
    shutil.copystat(path, backup)


def _set_region_line(md: Path, rect) -> None:
    """Replace only the numbers of the Entry region line; BOM, line endings and everything else stay."""
    text = md.read_bytes().decode("utf-8")
    new, n = re.subn(r"(?m)^([ \t]*)Entry region:[^\r\n]*",
                     lambda m: m.group(1) + "Entry region: x=%.3f y=%.3f w=%.3f h=%.3f" % tuple(rect), text, count=1)
    if n != 1:
        raise RuntimeError(f"no Entry region line to update in {md}")
    md.write_bytes(new.encode("utf-8"))


def _remove_region_line(md: Path) -> None:
    """Remove the Entry region line and the blank line after it; BOM, line endings and everything else stay."""
    text = md.read_bytes().decode("utf-8")
    new, n = re.subn(r"(?m)^[ \t]*Entry region:[^\r\n]*(?:\r?\n){1,2}", lambda m: "", text, count=1)
    if n != 1:
        raise RuntimeError(f"no Entry region line to remove in {md}")
    md.write_bytes(new.encode("utf-8"))


def sync_back(md: Path, exiftool: str, apply: bool, backup_dir: Path | None = None, root: Path | None = None,
              names_override: list[str] | None = None, written_before: set[str] | None = None) -> str:
    """Take over what was done to a box in digiKam.

    "synced" (a box you adjusted, even renamed: its rectangle goes into the .md and the face region digiKam added
    is removed), "removed" (the box is gone from the image although it was written earlier: its Entry region line
    is removed from the .md), "unchanged", "no_region" or "skipped:<reason>". The image is changed first (verified,
    backed up), then the .md (backed up). digiKam's person tags and everything else in the image stay as they are."""
    prepared = _prepare(md, exiftool, names_override)
    if isinstance(prepared, str):
        return prepared
    md_rect, image, names = prepared
    existing = _existing_regions(image, exiftool)
    names = names + [label for label in _labels_for(image, names, exiftool, _record_year(md.stem)) if label not in names]
    ours = _ours(existing, names) or _boxes_at(existing, md_rect)  # by name, else by position (digiKam renames boxes)
    rel = image.relative_to(root) if root else Path(image.name)
    if not ours:
        if not (written_before and rel.as_posix().lower() in written_before):
            return "skipped:there is no box of ours in the image and none was written earlier"
        if apply:
            if backup_dir is None:
                raise ValueError("a backup_dir is required to write")
            _backup_file(md, backup_dir, md.relative_to(root) if root else Path(md.name))
            _remove_region_line(md)
        return "removed"
    try:
        rects = [_rect_of(r["Rectangle"]) for r in ours]
    except ValueError:
        return "skipped:the box in the image cannot be read"
    if any(not _close(r, rects[0]) for r in rects):
        return "skipped:the boxes of this file's people differ from each other"
    box = rects[0]
    info = _read_mwg(image, exiftool)
    drop = _faces_to_drop(info, names + [r.get("PersonDisplayName", "") for r in ours], box)
    md_differs = not _close(box, md_rect)
    if not md_differs and not drop:
        return "unchanged"
    if apply:
        if backup_dir is None:
            raise ValueError("a backup_dir is required to write")
        if drop:
            keep = [r for i, r in enumerate(_as_list(info.get("RegionList"))) if i not in set(drop)]
            _safe_rewrite(
                image, exiftool, backup_dir, rel,
                write=lambda tmp, toolkit: _remove_faces(tmp, set(drop), exiftool, toolkit),
                check=lambda tmp: (_expect(_existing_regions(tmp, exiftool) == existing, "MP regions changed", image),
                                   _expect(_as_list(_read_mwg(tmp, exiftool).get("RegionList")) == keep,
                                           "MWG regions are not as expected", image)),
                extra_exempt=("XMP-mwg-rs:",))
        if md_differs:
            _backup_file(md, backup_dir, md.relative_to(root) if root else Path(md.name))
            _set_region_line(md, box)
    return "synced"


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
    p.add_argument("--relabel", action="store_true", help="rename the boxes written with a file name spelling to the person "
                   "tags of the image (dry run unless --apply)")
    p.add_argument("--history-dir", type=Path, default=DEFAULT_BACKUP,
                   help="backup folder whose manifests say which boxes were written earlier (default: the main backup folder)")
    p.add_argument("--sync-back", action="store_true", help="take boxes adjusted in digiKam over into the .md files and "
                   "remove the face regions digiKam added (dry run unless --apply)")
    p.add_argument("--force-from-md", action="store_true",
                   help="overwrite a box that was edited in the image with the one from the .md")
    p.add_argument("--only-list", type=Path, help="text file with the .md paths to handle (one per line, optionally "
                   "'path|Name One;Name Two' to give the label names); all others are left alone")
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
    written_before = load_written(args.history_dir) if args.history_dir else set()
    if args.restore:
        counts = restore(args.backup_dir, args.root, args.apply)
        log.info("%s%s (log: %s)", ", ".join(f"{k} {v}" for k, v in counts.items()),
                 "" if args.apply else " (dry run, use --apply to restore)", logfile)
        return 1 if counts["missing"] else 0
    mds = find_mds(args.root)
    overrides: dict[Path, list[str]] = {}
    if args.only_list:
        wanted = set()
        for line in args.only_list.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            path, _, label = line.partition("|")
            wanted.add(Path(path.strip()).resolve())
            if label.strip():
                overrides[Path(path.strip()).resolve()] = [n.strip() for n in label.split(";") if n.strip()]
        mds = [m for m in mds if m.resolve() in wanted]
        log.info("--only-list: %d of the %d listed files found", len(mds), len(wanted))
    if args.limit:
        mds = [m for m in mds if _has_region_line(m)][:args.limit]
    log.info("%d .md files under %s%s", len(mds), args.root, "" if args.apply else " (dry run, use --apply to write)")

    counts = {"written": 0, "synced": 0, "removed": 0, "relabelled": 0, "unchanged": 0, "no_region": 0, "skipped": 0, "failed": 0}

    def work(md: Path):
        try:
            if args.relabel:
                return md, relabel(md, exiftool, args.apply, args.backup_dir, args.root, overrides.get(md.resolve()))
            if args.sync_back:
                return md, sync_back(md, exiftool, args.apply, args.backup_dir, args.root, overrides.get(md.resolve()),
                                     written_before)
            return md, process(md, exiftool, args.apply, args.backup_dir, args.root, args.force_from_md,
                               overrides.get(md.resolve()), written_before)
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
                if result in ("written", "synced", "relabelled", "removed"):
                    verb = {"written": "write", "synced": "sync", "relabelled": "relabel", "removed": "remove the line of"}[result]
                    log.info("%s: %s", result if args.apply else "would " + verb, md)
    except KeyboardInterrupt:
        interrupted = True
        log.warning("interrupted: finishing the files in progress, the rest stay untouched")
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    log.info("written %d, synced %d, removed %d, relabelled %d, unchanged %d, no region %d, skipped %d, failed %d (log: %s)",
             counts["written"], counts["synced"], counts["removed"], counts["relabelled"], counts["unchanged"], counts["no_region"], counts["skipped"],
             counts["failed"], logfile)
    return 1 if counts["failed"] or interrupted else 0


if __name__ == "__main__":
    raise SystemExit(main())
