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
spec = importlib.util.spec_from_file_location("png_to_jpeg", SCRIPTS / "png_to_jpeg.py")
p2j = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p2j)

needs_exiftool = pytest.mark.skipif(shutil.which("exiftool") is None, reason="ExifTool not available")

CAPTION = "Fábik, Žilina"
REGION = (
    '{AppliedToDimensions={H=10,W=10,Unit=pixel},'
    'RegionList=[{Area={H=0.5,W=0.5,X=0.5,Y=0.5,Unit=normalized},Name=Anna,Type=Face}]}'
)


def make_png(path: Path, mode="RGB", size=(40, 30), meta=True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new(mode, size).save(path)
    if meta:
        run_exiftool(["-overwrite_original", f"-XMP-dc:Description={CAPTION}",
                      f"-XMP-mwg-rs:RegionInfo={REGION}", str(path)])
    return path


def test_find_pngs_recursive_case_insensitive_and_exclude(tmp_path):
    (tmp_path / "a.png").write_bytes(b"x")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "B.PNG").write_bytes(b"x")
    (tmp_path / "sub" / "c.jpg").write_bytes(b"x")
    (tmp_path / "orig").mkdir()
    (tmp_path / "orig" / "d.png").write_bytes(b"x")
    assert p2j.find_pngs(tmp_path, exclude=tmp_path / "orig") == sorted(
        [tmp_path / "a.png", tmp_path / "sub" / "B.PNG"])


@pytest.mark.parametrize("mode", ["RGB", "RGBA", "L", "LA", "P", "I;16"])
def test_convert_modes_same_size(tmp_path, mode):
    png = make_png(tmp_path / "a.png", mode=mode, meta=False)
    p2j.convert(png, tmp_path / "a.jpg")
    with Image.open(tmp_path / "a.jpg") as im:
        assert im.mode == "RGB" and im.size == (40, 30)


def test_transparent_png_goes_on_white(tmp_path):
    png = tmp_path / "t.png"
    Image.new("RGBA", (4, 4), (0, 0, 0, 0)).save(png)
    p2j.convert(png, tmp_path / "t.jpg")
    with Image.open(tmp_path / "t.jpg") as im:
        assert im.getpixel((1, 1))[0] > 250


def test_animated_png_is_refused(tmp_path):
    png = tmp_path / "m.png"
    Image.new("RGB", (8, 8)).save(png, save_all=True, append_images=[Image.new("RGB", (8, 8), "red")])
    with pytest.raises(ValueError, match="animated"):
        p2j.convert(png, tmp_path / "m.jpg")


@needs_exiftool
def test_main_converts_moves_and_keeps_metadata(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root, dest = tmp_path / "root", tmp_path / "dest"
    make_png(root / "x" / "a.png")
    make_png(root / "b.PNG")
    assert p2j.main(["--root", str(root), "--dest", str(dest)]) == 0
    assert (root / "x" / "a.jpg").exists() and (root / "b.jpg").exists()
    assert (dest / "x" / "a.png").exists() and (dest / "b.PNG").exists()
    assert not list(root.rglob("*.png")) and not list(root.rglob("*.PNG"))
    got = json.loads(run_exiftool(["-j", "-charset", "utf8", "-XMP-dc:Description",
                                   "-XMP-mwg-rs:RegionName", str(root / "x" / "a.jpg")]))[0]
    assert got["Description"] == CAPTION and got["RegionName"] == "Anna"


@needs_exiftool
def test_dry_run_and_existing_jpg_change_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root, dest = tmp_path / "root", tmp_path / "dest"
    make_png(root / "a.png")
    make_png(root / "k.png")
    (root / "k.jpg").write_bytes(b"keep")
    assert p2j.main(["--root", str(root), "--dest", str(dest), "--dry-run"]) == 0
    assert not (root / "a.jpg").exists() and not dest.exists()
    assert p2j.main(["--root", str(root), "--dest", str(dest)]) == 0
    assert (root / "k.png").exists() and (root / "k.jpg").read_bytes() == b"keep"
    assert (dest / "a.png").exists()


@needs_exiftool
def test_failure_keeps_png_and_removes_partial_jpg(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root, dest = tmp_path / "root", tmp_path / "dest"
    make_png(root / "a.png")
    make_png(root / "b.png")
    real = p2j.verify

    def flaky(png, jpg, exe):
        if png.name == "a.png":
            raise ValueError("boom")
        real(png, jpg, exe)

    monkeypatch.setattr(p2j, "verify", flaky)
    assert p2j.main(["--root", str(root), "--dest", str(dest)]) == 1
    assert (root / "a.png").exists() and not (root / "a.jpg").exists() and not (root / "a.part.jpg").exists()
    assert (dest / "b.png").exists() and (root / "b.jpg").exists()


@needs_exiftool
def test_move_never_overwrites(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root, dest = tmp_path / "root", tmp_path / "dest"
    make_png(root / "a.png")
    dest.mkdir()
    (dest / "a.png").write_bytes(b"old")
    assert p2j.main(["--root", str(root), "--dest", str(dest)]) == 1
    assert (root / "a.png").exists() and not (root / "a.jpg").exists()
    assert (dest / "a.png").read_bytes() == b"old"
