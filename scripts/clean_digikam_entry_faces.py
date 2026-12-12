"""Remove the face regions digiKam made from our matrika entry boxes, from its databases.

digiKam reads XMP-MP regions as faces. The boxes are in the image files and in the .md files ("Entry region:"
line), so the digiKam copies are redundant. A region row is removed only if its rectangle matches the .md box
of that image (a box you moved in digiKam is left alone; use write_entry_regions.py --sync-back for those).
The person tag assigned to the image stays; only the face region (tagRegion) and its face data go.

Dry run unless --apply. --apply needs digiKam closed and copies each database to --backup-dir first.
Usage: python scripts/clean_digikam_entry_faces.py [--apply --backup-dir DIR]
"""
import argparse
import datetime
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(r"D:\Foto DB")
DBS = [ROOT / "digikam4.db", ROOT / "Jakub" / "01 photos scanned" / "digikam4.db"]
TOL = 0.004
LINE = re.compile(r"(?m)^\s*Entry region:\s*x=([\d.]+)\s+y=([\d.]+)\s+w=([\d.]+)\s+h=([\d.]+)")
RECT = re.compile(r'<rect x="(-?\d+)" y="(-?\d+)" width="(\d+)" height="(\d+)"')


def md_box(image: Path):
    md = image.with_suffix(".md")
    if not md.exists():
        return None
    m = LINE.search(md.read_text(encoding="utf-8-sig"))
    return tuple(float(v) for v in m.groups()) if m else None


def candidates(con: sqlite3.Connection, base: Path):
    q = """select p.imageid, p.tagid, p.value, a.relativePath, i.name, inf.width, inf.height
           from ImageTagProperties p join Images i on i.id=p.imageid join Albums a on a.id=i.album
           join ImageInformation inf on inf.imageid=i.id where p.property='tagRegion'"""
    for imageid, tagid, value, rel, name, w, h in con.execute(q):
        m = RECT.search(value or "")
        if not (m and w and h):
            continue
        box = md_box(Path(str(base) + rel) / name)
        if box is None:
            continue
        x, y, rw, rh = int(m[1]) / w, int(m[2]) / h, int(m[3]) / w, int(m[4]) / h
        if all(abs(a - b) <= TOL for a, b in zip((x, y, rw, rh), box)):
            yield imageid, tagid, f"{rel}/{name}"


def digikam_running() -> bool:
    out = subprocess.run(["tasklist"], capture_output=True, text=True).stdout.lower()
    return "digikam.exe" in out


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--backup-dir", type=Path)
    a = p.parse_args()
    if a.apply and (a.backup_dir is None or digikam_running()):
        print("--apply needs --backup-dir and digiKam closed")
        return 2
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    for db in DBS:
        base = ROOT if db == DBS[0] else DBS[1].parent
        con = sqlite3.connect(db if a.apply else f"file:{db.as_posix()}?mode=ro", uri=not a.apply)
        found = list(candidates(con, base))
        print(f"{db}: {len(found)} entry-box faces" + ("" if a.apply else " (dry run)"))
        if a.apply and found:
            a.backup_dir.mkdir(parents=True, exist_ok=True)
            dest = a.backup_dir / f"{db.parent.name}_{stamp}_digikam4.db"
            with sqlite3.connect(dest) as out:
                con.backup(out)
            out.close()
            with con:
                for imageid, tagid, _ in found:
                    for prop in ("tagRegion", "faceTagExtendedData", "faceToTrain"):
                        con.execute("delete from ImageTagProperties where imageid=? and tagid=? and property=?",
                                    (imageid, tagid, prop))
            print(f"  backup: {dest}; removed")
        con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
