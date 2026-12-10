"""Safety of the apply step: nothing but the entry box may change in an image."""

import hashlib
import importlib.util
import json
import os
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
FLAG = "Review status: NOT REVIEWED (machine transcription, check every value against the image)"
MWG_FACE = (
    "{AppliedToDimensions={H=30,W=40,Unit=pixel},"
    "RegionList=[{Area={H=0.5,W=0.5,X=0.5,Y=0.5,Unit=normalized},Name=Anna,Type=Face}]}"
)


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_rich(folder: Path, stem: str = STEM) -> tuple[Path, Path]:
    """A JPEG with EXIF, IPTC, XMP, digiKam, MWG face, MP person and comment metadata, plus its .md."""
    folder.mkdir(parents=True, exist_ok=True)
    jpg = folder / f"{stem}.jpg"
    Image.new("RGB", (40, 30), (120, 90, 60)).save(jpg)
    run_exiftool([
        "-overwrite_original", "-struct", "-charset", "iptc=utf8", "-IPTC:CodedCharacterSet=UTF8",
        "-EXIF:Artist=Jakub", "-EXIF:ImageDescription=Birth record, Žilina", "-EXIF:DateTimeOriginal=1810:06:09 00:00:00",
        "-IPTC:Keywords=baptism", "-IPTC:Keywords=Šúľová", "-XMP-dc:Subject=_documents", "-XMP-dc:Subject=Deni",
        "-XMP-digiKam:TagsList=Deni/Pandi Michal", "-XMP-digiKam:TagsList=_documents/birth certificate",
        "-Comment=hand written note", f"-XMP-mwg-rs:RegionInfo={MWG_FACE}",
        "-XMP-MP:RegionInfoMP={Regions=[{PersonDisplayName=Deni}]}", str(jpg)], EXE)
    md = folder / f"{stem}.md"
    md.write_text(f"# H\n\n{FLAG}\n\nEntry region: x=0.12 y=0.40 w=0.55 h=0.06\n\nbody\n", encoding="utf-8")
    return md, jpg


def snap(jpg: Path) -> dict:
    return wer.comparable(wer.snapshot(jpg, EXE))


@needs_exiftool
def test_apply_changes_nothing_but_the_entry_box(tmp_path):
    md, jpg = make_rich(tmp_path / "root")
    before = snap(jpg)
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=tmp_path / "root") == "written"
    assert snap(jpg) == before  # comparable() leaves out only the MP regions and file system fields
    regions = json.loads(run_exiftool(["-j", "-struct", "-XMP-MP:RegionInfoMP", str(jpg)], EXE))[0]["RegionInfoMP"]["Regions"]
    assert regions == [{"PersonDisplayName": "Deni"},
                       {"PersonDisplayName": "Pandi Borbala", "Rectangle": "0.12, 0.4, 0.55, 0.06"}]


@needs_exiftool
def test_comparable_does_not_hide_other_changes(tmp_path):
    _, jpg = make_rich(tmp_path)
    before = snap(jpg)
    run_exiftool(["-overwrite_original", "-EXIF:Artist=Someone else", str(jpg)], EXE)
    assert snap(jpg) != before
    run_exiftool(["-overwrite_original", "-XMP-dc:Subject-=Deni", str(jpg)], EXE)
    assert snap(jpg) != before


@needs_exiftool
def test_pixels_and_mtime_are_kept(tmp_path):
    md, jpg = make_rich(tmp_path / "root")
    os.utime(jpg, ns=(1_000_000_000 * 10**9, 1_000_000_000 * 10**9))
    pixels = wer.image_hash(jpg, EXE)
    wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=tmp_path / "root")
    assert wer.image_hash(jpg, EXE) == pixels
    assert jpg.stat().st_mtime_ns == 1_000_000_000 * 10**9


@needs_exiftool
def test_backup_is_a_byte_identical_copy_of_the_original(tmp_path):
    md, jpg = make_rich(tmp_path / "root" / "a")
    original = sha(jpg)
    wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=tmp_path / "root")
    backup = tmp_path / "bk" / "a" / jpg.name
    assert backup.exists() and sha(backup) == original
    assert sha(jpg) != original


@needs_exiftool
def test_existing_backup_is_never_overwritten(tmp_path):
    md, jpg = make_rich(tmp_path / "root")
    backup = tmp_path / "bk" / jpg.name
    backup.parent.mkdir(parents=True)
    backup.write_bytes(b"older backup")
    original = sha(jpg)
    with pytest.raises(FileExistsError):
        wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=tmp_path / "root")
    assert sha(jpg) == original and backup.read_bytes() == b"older backup"


@needs_exiftool
def test_failed_verification_leaves_original_untouched_and_no_temp_file(tmp_path, monkeypatch):
    md, jpg = make_rich(tmp_path / "root")
    original = sha(jpg)
    real = wer._write_regions

    def sneaky(path, merged, exiftool, *args):  # writes the box AND changes something else
        real(path, merged, exiftool, *args)
        run_exiftool(["-overwrite_original", "-EXIF:Artist=Hacked", str(path)], exiftool)

    monkeypatch.setattr(wer, "_write_regions", sneaky)
    with pytest.raises(RuntimeError, match="verification"):
        wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=tmp_path / "root")
    assert sha(jpg) == original
    assert not list((tmp_path / "root").glob("*.eg-tmp"))
    assert not (tmp_path / "bk").exists() or not list((tmp_path / "bk").rglob("*.jpg"))


@needs_exiftool
def test_dry_run_creates_no_backup_and_no_temp_file(tmp_path):
    md, jpg = make_rich(tmp_path / "root")
    original = sha(jpg)
    assert wer.process(md, EXE, apply=False, backup_dir=tmp_path / "bk", root=tmp_path / "root") == "written"
    assert sha(jpg) == original and not (tmp_path / "bk").exists()
    assert not list((tmp_path / "root").glob("*.eg-tmp"))


@needs_exiftool
def test_rotated_and_non_jpeg_images_are_skipped_untouched(tmp_path):
    md, jpg = make_rich(tmp_path / "root")
    run_exiftool(["-overwrite_original", "-n", "-EXIF:Orientation=6", str(jpg)], EXE)
    original = sha(jpg)
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=tmp_path / "root").startswith("skipped")
    assert sha(jpg) == original
    md2 = tmp_path / "root" / "1811_01_01-Png_Case-rodny_zaznam.md"
    md2.write_text(f"{FLAG}\n\nEntry region: x=0.1 y=0.1 w=0.2 h=0.2\n", encoding="utf-8")
    png = md2.with_suffix(".png")
    Image.new("RGB", (10, 10)).save(png)
    original = sha(png)
    assert wer.process(md2, EXE, apply=True, backup_dir=tmp_path / "bk", root=tmp_path / "root").startswith("skipped")
    assert sha(png) == original


@needs_exiftool
def test_apply_without_backup_dir_is_refused(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    make_rich(tmp_path / "root")
    with pytest.raises(SystemExit):
        wer.main(["--root", str(tmp_path / "root"), "--apply"])
    with pytest.raises(SystemExit):  # a backup inside the scanned tree would be mirrored and rescanned
        wer.main(["--root", str(tmp_path / "root"), "--apply", "--backup-dir", str(tmp_path / "root" / "bk")])


@needs_exiftool
def test_limit_processes_only_the_first_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "root"
    _, a = make_rich(root / "a", "1810_06_09-Aaa_Bbb-rodny_zaznam")
    _, b = make_rich(root / "b", "1811_06_09-Ccc_Ddd-rodny_zaznam")
    before_a, before_b = sha(a), sha(b)
    assert wer.main(["--root", str(root), "--apply", "--backup-dir", str(tmp_path / "bk"), "--limit", "1"]) == 0
    assert sha(a) != before_a and sha(b) == before_b


@needs_exiftool
def test_restore_puts_the_original_back_and_dry_runs_by_default(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "root"
    md, jpg = make_rich(root / "a")
    original = sha(jpg)
    assert wer.main(["--root", str(root), "--apply", "--backup-dir", str(tmp_path / "bk")]) == 0
    assert sha(jpg) != original
    assert wer.main(["--root", str(root), "--restore", "--backup-dir", str(tmp_path / "bk")]) == 0  # dry run
    assert sha(jpg) != original
    assert wer.main(["--root", str(root), "--restore", "--apply", "--backup-dir", str(tmp_path / "bk")]) == 0
    assert sha(jpg) == original


@needs_exiftool
def test_extended_xmp_digest_change_is_accepted_but_real_xmp_is_compared(tmp_path):
    md, jpg = make_rich(tmp_path / "root")
    big = [f"-XMP-dc:Subject+=tag{i:05d}_padding_padding_padding_padding" for i in range(2600)]
    run_exiftool(["-overwrite_original"] + big + [str(jpg)], EXE)
    assert "XMP-xmpNote:HasExtendedXMP" in wer.snapshot(jpg, EXE), "test image must carry extended XMP"
    before = snap(jpg)
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=tmp_path / "root") == "written"
    assert snap(jpg) == before


def test_comparable_ignores_only_the_extended_xmp_digest():
    a = {"XMP-xmpNote:HasExtendedXMP": "AAAA", "IFD0:Artist": "x", "XMP-dc:Subject": ["a"]}
    b = {"XMP-xmpNote:HasExtendedXMP": "BBBB", "IFD0:Artist": "x", "XMP-dc:Subject": ["a"]}
    assert wer.comparable(a) == wer.comparable(b)
    assert wer.comparable(a) != wer.comparable({**b, "XMP-dc:Subject": ["a", "b"]})


@needs_exiftool
def test_xmp_toolkit_string_is_kept_as_it_was(tmp_path):
    md, jpg = make_rich(tmp_path / "root")
    run_exiftool(["-overwrite_original", "-XMP-x:XMPToolkit=Image::ExifTool 99.9", str(jpg)], EXE)
    assert wer.snapshot(jpg, EXE)["XMP-x:XMPToolkit"] == "Image::ExifTool 99.9"
    wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=tmp_path / "root")
    assert wer.snapshot(jpg, EXE)["XMP-x:XMPToolkit"] == "Image::ExifTool 99.9"


def test_comparable_no_longer_hides_the_toolkit_string():
    a = {"XMP-x:XMPToolkit": "Image::ExifTool 13.64", "IFD0:Artist": "x"}
    b = {"XMP-x:XMPToolkit": "Image::ExifTool 13.59", "IFD0:Artist": "x"}
    assert wer.comparable(a) != wer.comparable(b)


@needs_exiftool
def test_image_without_any_xmp_gets_only_the_box(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    jpg = root / f"{STEM}.jpg"
    Image.new("RGB", (40, 30)).save(jpg)
    run_exiftool(["-overwrite_original", "-EXIF:Artist=Jakub", "-Comment=old note", str(jpg)], EXE)
    md = root / f"{STEM}.md"
    md.write_text(f"{FLAG}\n\nEntry region: x=0.12 y=0.40 w=0.55 h=0.06\n", encoding="utf-8")
    before = snap(jpg)
    assert "XMP-x:XMPToolkit" not in wer.snapshot(jpg, EXE)
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=root) == "written"
    after = snap(jpg)
    assert after.pop("XMP-x:XMPToolkit")  # a new XMP packet is needed for the box, so it carries ExifTool's stamp
    assert after == before
