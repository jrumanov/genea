import importlib.util
import json
import shutil
from pathlib import Path

import pytest
from PIL import Image

from genea.exiftool import run_exiftool

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "tiff_to_jpeg.py"
spec = importlib.util.spec_from_file_location("tiff_to_jpeg", SCRIPT)
t2j = importlib.util.module_from_spec(spec)
spec.loader.exec_module(t2j)

HAS_EXIFTOOL = shutil.which("exiftool") is not None
needs_exiftool = pytest.mark.skipif(not HAS_EXIFTOOL, reason="ExifTool not available")

CAPTION = "Fábik, Žilina"
REGION = (
    '{AppliedToDimensions={H=10,W=10,Unit=pixel},'
    'RegionList=[{Area={H=0.5,W=0.5,X=0.5,Y=0.5,Unit=normalized},Name=Anna,Type=Face}]}'
)


def make_tiff(path: Path, mode="RGB", size=(40, 30), meta=True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new(mode, size).save(path)
    if meta and HAS_EXIFTOOL:
        run_exiftool(
            ["-overwrite_original",
             f"-EXIF:ImageDescription={CAPTION}", f"-IPTC:Caption-Abstract={CAPTION}",
             f"-XMP-dc:Description={CAPTION}", f"-XMP-mwg-rs:RegionInfo={REGION}", str(path)]
        )
    return path


def tags(path: Path, *names: str) -> dict:
    out = run_exiftool(["-j", "-charset", "utf8", *[f"-{n}" for n in names], str(path)])
    return json.loads(out)[0]


# ---- Task 1
def test_find_tiffs_recursive_case_insensitive(tmp_path):
    (tmp_path / "a.tif").write_bytes(b"x")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "B.TIFF").write_bytes(b"x")
    (tmp_path / "sub" / "c.jpg").write_bytes(b"x")
    found = t2j.find_tiffs(tmp_path)
    assert found == sorted([tmp_path / "a.tif", tmp_path / "sub" / "B.TIFF"])


def test_find_tiffs_skips_exclude_dir(tmp_path):
    (tmp_path / "a.tif").write_bytes(b"x")
    (tmp_path / "orig").mkdir()
    (tmp_path / "orig" / "b.tif").write_bytes(b"x")
    assert t2j.find_tiffs(tmp_path, exclude=tmp_path / "orig") == [tmp_path / "a.tif"]


def test_dest_path_mirrors_relative(tmp_path):
    root, dest = tmp_path / "root", tmp_path / "dest"
    assert t2j.dest_path(root / "a" / "b.tif", root, dest) == dest / "a" / "b.tif"


# ---- Task 2
def test_convert_same_size_quality95(tmp_path):
    tif = make_tiff(tmp_path / "a.tif", meta=False)
    jpg = tmp_path / "a.jpg"
    t2j.convert(tif, jpg)
    with Image.open(jpg) as im:
        assert im.size == (40, 30) and im.mode == "RGB"
        q95 = tmp_path / "ref.jpg"
        Image.new("RGB", (40, 30)).save(q95, quality=95)
        with Image.open(q95) as ref:
            assert im.quantization == ref.quantization


@pytest.mark.parametrize("mode", ["I;16", "CMYK", "L", "RGBA"])
def test_convert_other_modes(tmp_path, mode):
    tif = make_tiff(tmp_path / "a.tif", mode=mode, meta=False)
    jpg = tmp_path / "a.jpg"
    t2j.convert(tif, jpg)
    with Image.open(jpg) as im:
        assert im.mode == "RGB" and im.size == (40, 30)


@needs_exiftool
def test_metadata_roundtrip_unicode_caption(tmp_path):
    tif = make_tiff(tmp_path / "a.tif")
    jpg = tmp_path / "a.jpg"
    t2j.convert(tif, jpg)
    exe = t2j.require_exiftool()
    t2j.copy_metadata(tif, jpg, exe)
    t2j.verify(tif, jpg, exe)
    got = tags(jpg, "ImageDescription", "Caption-Abstract", "XMP-dc:Description")
    assert got["ImageDescription"] == CAPTION
    assert got["Caption-Abstract"] == CAPTION
    assert got["Description"] == CAPTION


@needs_exiftool
def test_verify_fails_on_missing_caption(tmp_path):
    tif = make_tiff(tmp_path / "a.tif")
    jpg = tmp_path / "a.jpg"
    t2j.convert(tif, jpg)
    exe = t2j.require_exiftool()
    t2j.copy_metadata(tif, jpg, exe)
    run_exiftool(["-overwrite_original", "-IPTC:Caption-Abstract=", str(jpg)])
    with pytest.raises(ValueError, match="Caption-Abstract"):
        t2j.verify(tif, jpg, exe)


@needs_exiftool
def test_verify_fails_on_lost_face_region(tmp_path):
    tif = make_tiff(tmp_path / "a.tif")
    jpg = tmp_path / "a.jpg"
    t2j.convert(tif, jpg)
    exe = t2j.require_exiftool()
    t2j.copy_metadata(tif, jpg, exe)
    run_exiftool(["-overwrite_original", "-XMP-mwg-rs:all=", str(jpg)])
    with pytest.raises(ValueError, match="RegionInfo"):
        t2j.verify(tif, jpg, exe)


def test_require_exiftool_missing(monkeypatch):
    monkeypatch.setattr(t2j.shutil, "which", lambda _: None)
    with pytest.raises(SystemExit):
        t2j.require_exiftool()


# ---- Task 3
@needs_exiftool
def test_main_converts_and_moves(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root, dest = tmp_path / "root", tmp_path / "dest"
    make_tiff(root / "x" / "a.tif")
    make_tiff(root / "b.TIF")
    assert t2j.main(["--root", str(root), "--dest", str(dest)]) == 0
    assert (root / "x" / "a.jpg").exists() and (root / "b.jpg").exists()
    assert (dest / "x" / "a.tif").exists() and (dest / "b.TIF").exists()
    assert not (root / "x" / "a.tif").exists()
    assert tags(root / "x" / "a.jpg", "ImageDescription")["ImageDescription"] == CAPTION


@needs_exiftool
def test_dry_run_changes_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root, dest = tmp_path / "root", tmp_path / "dest"
    make_tiff(root / "a.tif")
    assert t2j.main(["--root", str(root), "--dest", str(dest), "--dry-run"]) == 0
    assert (root / "a.tif").exists()
    assert not (root / "a.jpg").exists() and not dest.exists()


@needs_exiftool
def test_existing_jpg_is_skipped(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root, dest = tmp_path / "root", tmp_path / "dest"
    make_tiff(root / "a.tif")
    (root / "a.jpg").write_bytes(b"keep")
    assert t2j.main(["--root", str(root), "--dest", str(dest)]) == 0
    assert (root / "a.tif").exists() and (root / "a.jpg").read_bytes() == b"keep"


@needs_exiftool
def test_failure_keeps_tiff_and_removes_partial_jpg(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root, dest = tmp_path / "root", tmp_path / "dest"
    make_tiff(root / "a.tif")
    make_tiff(root / "b.tif")
    real = t2j.verify

    def flaky(tiff, jpg, exe):
        if tiff.name == "a.tif":
            raise ValueError("boom")
        real(tiff, jpg, exe)

    monkeypatch.setattr(t2j, "verify", flaky)
    assert t2j.main(["--root", str(root), "--dest", str(dest)]) == 1
    assert (root / "a.tif").exists() and not (root / "a.jpg").exists()
    assert (dest / "b.tif").exists() and (root / "b.jpg").exists()


@needs_exiftool
def test_move_never_overwrites(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root, dest = tmp_path / "root", tmp_path / "dest"
    make_tiff(root / "a.tif")
    (dest).mkdir()
    (dest / "a.tif").write_bytes(b"old")
    assert t2j.main(["--root", str(root), "--dest", str(dest)]) == 1
    assert (root / "a.tif").exists() and not (root / "a.jpg").exists()
    assert (dest / "a.tif").read_bytes() == b"old"
