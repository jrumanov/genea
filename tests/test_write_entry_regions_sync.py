"""Boxes edited in digiKam: never overwrite them, and sync them back into the .md."""

import hashlib
import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pytest
from PIL import Image

from genea.exiftool import run_exiftool

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("write_entry_regions", SCRIPTS / "write_entry_regions.py")
wer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wer)

needs_exiftool = pytest.mark.skipif(shutil.which("exiftool") is None, reason="ExifTool not available")
EXE = shutil.which("exiftool") or "exiftool"
STEM = "1810_06_09-Pandi_Borbala-rodny_zaznam"
NAME = "Pandi Borbala"
FLAG = "Review status: NOT REVIEWED (machine transcription, check every value against the image)"
ANNA = "{Area={H=0.5,W=0.5,X=0.5,Y=0.5,Unit=normalized},Name=Anna,Type=Face}"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_boxed(root: Path, tmp_path: Path, line="Entry region: x=0.12 y=0.40 w=0.55 h=0.06") -> tuple[Path, Path]:
    """Image with metadata, a real face of someone else, a 'Deni' MP entry, and our box written by the script."""
    root.mkdir(parents=True, exist_ok=True)
    jpg = root / f"{STEM}.jpg"
    Image.new("RGB", (40, 30), (120, 90, 60)).save(jpg)
    run_exiftool([
        "-overwrite_original", "-struct", "-EXIF:Artist=Jakub", "-XMP-dc:Subject=Deni", "-XMP-digiKam:TagsList=Deni/Pandi Michal",
        "-XMP-mwg-rs:RegionInfo={AppliedToDimensions={H=30,W=40,Unit=pixel},RegionList=[%s]}" % ANNA,
        "-XMP-MP:RegionInfoMP={Regions=[{PersonDisplayName=Deni}]}", str(jpg)], EXE)
    md = root / f"{STEM}.md"
    md.write_text(f"# H\n\n{FLAG}\n\n{line}\n\nbody\n", encoding="utf-8")
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=root) == "written"
    return md, jpg


def digikam_edit(jpg: Path, box: tuple[float, float, float, float]) -> None:
    """What digiKam does when a box is adjusted: moves our MP box, adds an MWG face with the same name, and a person tag."""
    x, y, w, h = box
    rect = wer.escape_struct(f"{x:.7g}, {y:.7g}, {w:.7g}, {h:.7g}")
    mp = "{Regions=[{PersonDisplayName=Deni},{PersonDisplayName=%s,Rectangle=%s}]}" % (NAME, rect)
    face = "{Area={H=%.7g,W=%.7g,X=%.7g,Y=%.7g,Unit=normalized},Name=%s,Type=Face}" % (h, w, x + w / 2, y + h / 2, NAME)
    mwg = "{AppliedToDimensions={H=30,W=40,Unit=pixel},RegionList=[%s,%s]}" % (ANNA, face)
    run_exiftool(["-overwrite_original", "-struct", f"-XMP-MP:RegionInfoMP={mp}", f"-XMP-mwg-rs:RegionInfo={mwg}",
                  f"-XMP-digiKam:TagsList+=Jakub/{NAME}", f"-XMP-dc:Subject+={NAME}", str(jpg)], EXE)


def mwg_names(jpg: Path) -> list[str]:
    info = json.loads(run_exiftool(["-j", "-struct", "-XMP-mwg-rs:RegionInfo", str(jpg)], EXE))[0].get("RegionInfo") or {}
    regions = info.get("RegionList") or []
    return [r["Name"] for r in (regions if isinstance(regions, list) else [regions])]


def mp_regions(jpg: Path) -> list[dict]:
    return json.loads(run_exiftool(["-j", "-struct", "-XMP-MP:RegionInfoMP", str(jpg)], EXE))[0]["RegionInfoMP"]["Regions"]


def snap_without_mwg(jpg: Path) -> dict:
    return {k: v for k, v in wer.comparable(wer.snapshot(jpg, EXE)).items() if not k.startswith("XMP-mwg-rs:")}


# ---- the guard ----

@needs_exiftool
def test_box_edited_outside_is_not_overwritten(tmp_path):
    root = tmp_path / "root"
    md, jpg = make_boxed(root, tmp_path)
    digikam_edit(jpg, (0.10, 0.38, 0.60, 0.09))
    edited = sha(jpg)
    result = wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk2", root=root)
    assert result.startswith("skipped") and "differs" in result
    assert sha(jpg) == edited
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk2", root=root, force=True) == "written"
    assert mp_regions(jpg)[-1]["Rectangle"] == "0.12, 0.4, 0.55, 0.06"


@needs_exiftool
def test_rounding_noise_in_the_box_counts_as_unchanged(tmp_path):
    root = tmp_path / "root"
    md, jpg = make_boxed(root, tmp_path)
    run_exiftool(["-overwrite_original", "-struct",
                  "-XMP-MP:RegionInfoMP={Regions=[{PersonDisplayName=Deni},{PersonDisplayName=%s,Rectangle=%s}]}"
                  % (NAME, wer.escape_struct("0.1200004, 0.4000002, 0.5500001, 0.06")), str(jpg)], EXE)
    before = sha(jpg)
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk2", root=root) == "unchanged"
    assert sha(jpg) == before


# ---- the sync ----

@needs_exiftool
def test_sync_back_copies_the_box_into_the_md_and_removes_only_digikams_face(tmp_path):
    root = tmp_path / "root"
    md, jpg = make_boxed(root, tmp_path, "Entry region: x=0.12 y=0.40 w=0.55 h=0.06 (approx)")
    digikam_edit(jpg, (0.10, 0.38, 0.60, 0.09))
    assert mwg_names(jpg) == ["Anna", NAME]
    before_tags = snap_without_mwg(jpg)  # includes the person tag digiKam added
    before_image, before_md = sha(jpg), md.read_bytes()
    assert wer.sync_back(md, EXE, apply=True, backup_dir=tmp_path / "bk2", root=root) == "synced"
    rect = wer.parse_entry_region(md.read_text(encoding="utf-8"))
    assert rect == pytest.approx((0.10, 0.38, 0.60, 0.09), abs=1e-3)
    assert "(approx)" not in md.read_text(encoding="utf-8")
    assert mwg_names(jpg) == ["Anna"]  # someone else's face stays
    assert snap_without_mwg(jpg) == before_tags  # digiKam's person tag and everything else untouched
    assert mp_regions(jpg)[-1]["PersonDisplayName"] == NAME and mp_regions(jpg)[0] == {"PersonDisplayName": "Deni"}
    assert sha(tmp_path / "bk2" / jpg.name) == before_image
    assert (tmp_path / "bk2" / md.name).read_bytes() == before_md


@needs_exiftool
def test_sync_back_dry_run_and_nothing_to_do_change_nothing(tmp_path):
    root = tmp_path / "root"
    md, jpg = make_boxed(root, tmp_path)
    assert wer.sync_back(md, EXE, apply=True, backup_dir=tmp_path / "bk2", root=root) == "unchanged"
    digikam_edit(jpg, (0.10, 0.38, 0.60, 0.09))
    image, text = sha(jpg), md.read_bytes()
    assert wer.sync_back(md, EXE, apply=False, backup_dir=tmp_path / "bk2", root=root) == "synced"
    assert sha(jpg) == image and md.read_bytes() == text and not (tmp_path / "bk2").exists()


@needs_exiftool
def test_sync_back_keeps_bom_and_windows_line_endings_of_the_md(tmp_path):
    root = tmp_path / "root"
    md, jpg = make_boxed(root, tmp_path)
    md.write_bytes("﻿# H\r\n\r\nEntry region: x=0.12 y=0.40 w=0.55 h=0.06\r\n\r\nbody\r\n".encode("utf-8"))
    digikam_edit(jpg, (0.10, 0.38, 0.60, 0.09))
    wer.sync_back(md, EXE, apply=True, backup_dir=tmp_path / "bk2", root=root)
    raw = md.read_bytes()
    assert raw.startswith("﻿".encode("utf-8")) and raw.count(b"\r\n") == 5 and raw.count(b"\n") == 5
    assert b"x=0.100 y=0.380 w=0.600 h=0.090" in raw


@needs_exiftool
def test_failed_sync_verification_changes_neither_image_nor_md(tmp_path, monkeypatch):
    root = tmp_path / "root"
    md, jpg = make_boxed(root, tmp_path)
    digikam_edit(jpg, (0.10, 0.38, 0.60, 0.09))
    image, text = sha(jpg), md.read_bytes()
    real = wer._remove_faces

    def sneaky(path, drop, exiftool, *args):
        real(path, drop, exiftool, *args)
        run_exiftool(["-overwrite_original", "-EXIF:Artist=Hacked", str(path)], exiftool)

    monkeypatch.setattr(wer, "_remove_faces", sneaky)
    with pytest.raises(RuntimeError, match="verification"):
        wer.sync_back(md, EXE, apply=True, backup_dir=tmp_path / "bk2", root=root)
    assert sha(jpg) == image and md.read_bytes() == text
    assert not list(root.glob("*.eg-tmp"))


@needs_exiftool
def test_main_sync_back_needs_a_backup_dir_and_works_end_to_end(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "root"
    md, jpg = make_boxed(root, tmp_path)
    digikam_edit(jpg, (0.10, 0.38, 0.60, 0.09))
    with pytest.raises(SystemExit):
        wer.main(["--root", str(root), "--sync-back", "--apply"])
    assert wer.main(["--root", str(root), "--sync-back"]) == 0  # dry run
    assert mwg_names(jpg) == ["Anna", NAME]
    assert wer.main(["--root", str(root), "--sync-back", "--apply", "--backup-dir", str(tmp_path / "bk2")]) == 0
    assert mwg_names(jpg) == ["Anna"]
    assert wer.main(["--root", str(root), "--sync-back", "--apply", "--backup-dir", str(tmp_path / "bk3")]) == 0
    assert not (tmp_path / "bk3").exists()  # second run had nothing to do


@needs_exiftool
def test_a_box_that_digikam_renamed_still_counts_as_present(tmp_path):
    root = tmp_path / "root"
    md, jpg = make_boxed(root, tmp_path)
    run_exiftool(["-overwrite_original", "-struct",
                  "-XMP-MP:RegionInfoMP={Regions=[{PersonDisplayName=Deni},{PersonDisplayName=%s,Rectangle=%s}]}"
                  % (wer.escape_struct("Pandi Borbala 1810, Somebody"), wer.escape_struct("0.1200004, 0.4, 0.55, 0.06")),
                  str(jpg)], EXE)
    before = sha(jpg)
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk2", root=root) == "unchanged"
    assert sha(jpg) == before and not (tmp_path / "bk2").exists()


@needs_exiftool
def test_only_list_handles_just_the_listed_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "root"
    # two images with a box line but no box in the image yet
    names = ["1810_06_09-Aaa_Bbb-rodny_zaznam", "1811_06_09-Ccc_Ddd-rodny_zaznam"]
    jpgs = []
    for n in names:
        root.mkdir(exist_ok=True)
        jpg = root / f"{n}.jpg"
        Image.new("RGB", (40, 30)).save(jpg)
        (root / f"{n}.md").write_text(f"{FLAG}\n\nEntry region: x=0.1 y=0.1 w=0.2 h=0.2\n", encoding="utf-8")
        jpgs.append(jpg)
    listed = tmp_path / "only.txt"
    listed.write_text(str(root / f"{names[0]}.md") + "\n", encoding="utf-8")
    other = sha(jpgs[1])
    assert wer.main(["--root", str(root), "--apply", "--backup-dir", str(tmp_path / "bk"), "--only-list", str(listed)]) == 0
    assert mp_regions(jpgs[0])[0]["PersonDisplayName"] == "Aaa Bbb" and sha(jpgs[1]) == other


@needs_exiftool
def test_explicit_names_label_a_file_whose_name_has_no_person(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    stem = "1907_04_23-zao165_inv_c_12535_sign_o_iii_49_olomouc_0047"
    jpg = root / f"{stem}.jpg"
    Image.new("RGB", (40, 30)).save(jpg)
    md = root / f"{stem}.md"
    md.write_text(f"{FLAG}\n\nEntry region: x=0.1 y=0.1 w=0.2 h=0.2\n", encoding="utf-8")
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=root).startswith("skipped")
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=root, names_override=["Srkal Zora"]) == "written"
    assert mp_regions(jpg) == [{"PersonDisplayName": "Srkal Zora", "Rectangle": "0.1, 0.1, 0.2, 0.2"}]
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=root, names_override=["Srkal Zora"]) == "unchanged"


@needs_exiftool
def test_only_list_lines_can_carry_names(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "root"
    root.mkdir()
    jpg = root / "1886_01_05-Bielik_Micuch_Agnes.jpg"
    Image.new("RGB", (40, 30)).save(jpg)
    md = root / "1886_01_05-Bielik_Micuch_Agnes.md"
    md.write_text(f"{FLAG}\n\nEntry region: x=0.1 y=0.1 w=0.2 h=0.2\n", encoding="utf-8")
    listed = tmp_path / "only.txt"
    listed.write_text(f"{md}|Bielik Micuch Agnes\n", encoding="utf-8")
    assert wer.main(["--root", str(root), "--apply", "--backup-dir", str(tmp_path / "bk"), "--only-list", str(listed)]) == 0
    assert mp_regions(jpg)[0]["PersonDisplayName"] == "Bielik Micuch Agnes"


@needs_exiftool
def test_a_renamed_and_resized_box_is_skipped_not_duplicated(tmp_path):
    root = tmp_path / "root"
    md, jpg = make_boxed(root, tmp_path)
    # digiKam renamed our box (merged person tags) and the user resized it
    run_exiftool(["-overwrite_original", "-struct",
                  "-XMP-MP:RegionInfoMP={Regions=[{PersonDisplayName=Deni},{PersonDisplayName=%s,Rectangle=%s}]}"
                  % (wer.escape_struct("Pandi Borbala 1810, Somebody"), wer.escape_struct("0.1, 0.38, 0.58, 0.09")), str(jpg)], EXE)
    before = sha(jpg)
    result = wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk2", root=root)
    assert result.startswith("skipped") and "differs" in result
    assert sha(jpg) == before and len(mp_regions(jpg)) == 2


@needs_exiftool
def test_a_box_elsewhere_on_the_page_is_not_mistaken_for_ours(tmp_path):
    root = tmp_path / "root"
    md, jpg = make_boxed(root, tmp_path)
    run_exiftool(["-overwrite_original", "-struct",
                  "-XMP-MP:RegionInfoMP={Regions=[{PersonDisplayName=Somebody,Rectangle=%s}]}"
                  % wer.escape_struct("0.6, 0.1, 0.2, 0.1"), str(jpg)], EXE)
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk2", root=root) == "written"
    assert len(mp_regions(jpg)) == 2
