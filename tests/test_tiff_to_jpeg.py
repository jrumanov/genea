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


# ---- Review fixes
def make_iptc_tiff(path: Path) -> Path:
    make_tiff(path, meta=False)
    run_exiftool(["-overwrite_original", "-IPTC:CodedCharacterSet=UTF8", "-charset", "iptc=utf8",
                  "-IPTC:Keywords=Ďurčo", "-IPTC:ObjectName=Svadba Ľubice",
                  "-IPTC:Caption-Abstract=Ľudmila Čierna", "-XMP-dc:Subject=Ťažký", str(path)])
    return path


@needs_exiftool
def test_non_latin_iptc_text_survives(tmp_path):
    tif = make_iptc_tiff(tmp_path / "a.tif")
    jpg = tmp_path / "a.jpg"
    t2j.convert(tif, jpg)
    exe = t2j.require_exiftool()
    t2j.copy_metadata(tif, jpg, exe)
    t2j.verify(tif, jpg, exe)
    got = tags(jpg, "IPTC:Keywords", "IPTC:ObjectName", "IPTC:Caption-Abstract", "XMP-dc:Subject")
    assert got["Keywords"] == "Ďurčo" and got["ObjectName"] == "Svadba Ľubice"
    assert got["Caption-Abstract"] == "Ľudmila Čierna" and got["Subject"] == "Ťažký"


@needs_exiftool
def test_verify_fails_when_a_keyword_differs(tmp_path):
    tif = make_iptc_tiff(tmp_path / "a.tif")
    jpg = tmp_path / "a.jpg"
    t2j.convert(tif, jpg)
    exe = t2j.require_exiftool()
    t2j.copy_metadata(tif, jpg, exe)
    run_exiftool(["-overwrite_original", "-IPTC:Keywords=Durco", str(jpg)])
    with pytest.raises(ValueError, match="Keywords"):
        t2j.verify(tif, jpg, exe)


@needs_exiftool
def test_leftover_partial_file_does_not_cause_skip(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root, dest = tmp_path / "root", tmp_path / "dest"
    make_tiff(root / "a.tif")
    (root / "a.part.jpg").write_bytes(b"junk from a crashed run")
    assert t2j.main(["--root", str(root), "--dest", str(dest)]) == 0
    assert (dest / "a.tif").exists() and (root / "a.jpg").exists()
    assert not (root / "a.part.jpg").exists()


@needs_exiftool
def test_final_jpg_does_not_exist_until_verified(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root, dest = tmp_path / "root", tmp_path / "dest"
    make_tiff(root / "a.tif")
    seen = {}

    def spy(tiff, jpg, exe):
        seen["final_exists"] = (root / "a.jpg").exists()
        raise ValueError("stop")

    monkeypatch.setattr(t2j, "verify", spy)
    assert t2j.main(["--root", str(root), "--dest", str(dest)]) == 1
    assert seen["final_exists"] is False
    assert not list(root.glob("*.jpg"))


def test_multipage_tiff_fails_and_stays(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root, dest = tmp_path / "root", tmp_path / "dest"
    root.mkdir()
    a, b = Image.new("RGB", (10, 10)), Image.new("RGB", (10, 10), "red")
    a.save(root / "m.tif", save_all=True, append_images=[b])
    monkeypatch.setattr(t2j, "require_exiftool", lambda: "exiftool")
    assert t2j.main(["--root", str(root), "--dest", str(dest)]) == 1
    assert (root / "m.tif").exists() and not list(root.glob("*.jpg"))


def test_grey_alpha_goes_on_white(tmp_path):
    tif = tmp_path / "la.tif"
    Image.new("LA", (4, 4), (0, 0)).save(tif)
    jpg = tmp_path / "la.jpg"
    t2j.convert(tif, jpg)
    with Image.open(jpg) as im:
        assert im.getpixel((1, 1))[0] > 250


# ---- Real-library findings
def test_multipage_with_reduced_resolution_preview_converts_page_one(tmp_path):
    tif = tmp_path / "p.tif"
    big, small = Image.new("RGB", (40, 30), "red"), Image.new("RGB", (20, 15), "blue")
    big.save(tif, save_all=True, append_images=[small], tiffinfo={254: 1})  # NewSubfileType: reduced
    jpg = tmp_path / "p.jpg"
    t2j.convert(tif, jpg)
    with Image.open(jpg) as im:
        assert im.size == (40, 30)


def _verify_with(monkeypatch, tmp_path, src, dst):
    tif, jpg = make_tiff(tmp_path / "a.tif", meta=False), tmp_path / "a.jpg"
    t2j.convert(tif, jpg)
    monkeypatch.setattr(t2j, "_read", lambda path, exe: src if path == tif else dst)
    t2j.verify(tif, jpg, "exiftool")


LONG = "Microsoft Windows Photo Viewer 10.0.22621.1"  # IPTC OriginatingProgram holds only 32 characters


def test_iptc_value_cut_by_the_format_limit_passes_verify(monkeypatch, tmp_path):
    _verify_with(monkeypatch, tmp_path, {"IPTC:OriginatingProgram": LONG}, {"IPTC:OriginatingProgram": LONG[:32]})


@pytest.mark.parametrize("dst", [{}, {"IPTC:OriginatingProgram": ""}, {"IPTC:OriginatingProgram": "Other program"}])
def test_iptc_value_missing_or_different_still_fails(monkeypatch, tmp_path, dst):
    with pytest.raises(ValueError, match="OriginatingProgram"):
        _verify_with(monkeypatch, tmp_path, {"IPTC:OriginatingProgram": LONG}, dst)


def test_xmp_value_cut_still_fails(monkeypatch, tmp_path):
    with pytest.raises(ValueError, match="Subject"):
        _verify_with(monkeypatch, tmp_path, {"XMP-dc:Subject": LONG}, {"XMP-dc:Subject": LONG[:32]})


# ---- Parallel workers
def _fake_tiffs(root: Path, names: list[str]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for n in names:
        (root / n).write_bytes(b"x")


def _instrument(monkeypatch, seen: dict):
    import threading
    import time

    lock = threading.Lock()
    seen.update(active=0, peak=0, per_stem={}, peak_stem=0)

    def fake_process(tiff, root, dest, exiftool, dry_run):
        stem = (tiff.parent, tiff.stem.lower())
        with lock:
            seen["active"] += 1
            seen["peak"] = max(seen["peak"], seen["active"])
            seen["per_stem"][stem] = seen["per_stem"].get(stem, 0) + 1
            seen["peak_stem"] = max(seen["peak_stem"], seen["per_stem"][stem])
        time.sleep(0.1)
        with lock:
            seen["active"] -= 1
            seen["per_stem"][stem] -= 1
        return "converted"

    monkeypatch.setattr(t2j, "process", fake_process)
    monkeypatch.setattr(t2j, "require_exiftool", lambda: "exiftool")


def test_workers_run_different_files_concurrently(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    seen: dict = {}
    _instrument(monkeypatch, seen)
    _fake_tiffs(tmp_path / "root", [f"f{i}.tif" for i in range(8)])
    assert t2j.main(["--root", str(tmp_path / "root"), "--dest", str(tmp_path / "d"), "--workers", "4"]) == 0
    assert 1 < seen["peak"] <= 4


def test_same_name_files_never_run_at_the_same_time(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    seen: dict = {}
    _instrument(monkeypatch, seen)
    _fake_tiffs(tmp_path / "root", ["a.tif", "a.tiff", "b.tif", "b.tiff", "c.tif", "c.tiff"])
    assert t2j.main(["--root", str(tmp_path / "root"), "--dest", str(tmp_path / "d"), "--workers", "4"]) == 0
    assert seen["peak_stem"] == 1


def test_default_is_one_worker(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    seen: dict = {}
    _instrument(monkeypatch, seen)
    _fake_tiffs(tmp_path / "root", [f"f{i}.tif" for i in range(4)])
    assert t2j.main(["--root", str(tmp_path / "root"), "--dest", str(tmp_path / "d")]) == 0
    assert seen["peak"] == 1


@pytest.mark.parametrize("bad", ["0", "-2", "x"])
def test_workers_must_be_a_positive_number(tmp_path, monkeypatch, bad):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit):
        t2j.main(["--root", str(tmp_path), "--workers", bad])


def test_a_failing_file_is_counted_and_others_continue_in_parallel(tmp_path, monkeypatch, caplog):
    monkeypatch.chdir(tmp_path)
    _fake_tiffs(tmp_path / "root", [f"f{i}.tif" for i in range(6)])
    monkeypatch.setattr(t2j, "require_exiftool", lambda: "exiftool")

    def flaky(tiff, root, dest, exiftool, dry_run):
        if tiff.name == "f3.tif":
            raise ValueError("boom")
        return "converted"

    monkeypatch.setattr(t2j, "process", flaky)
    with caplog.at_level("INFO", logger="tiff_to_jpeg"):
        assert t2j.main(["--root", str(tmp_path / "root"), "--dest", str(tmp_path / "d"), "--workers", "3"]) == 1
    assert "converted 5, skipped 0, failed 1" in caplog.text
    assert "FAILED" in caplog.text and "f3.tif" in caplog.text


@needs_exiftool
def test_real_conversion_with_four_workers(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root, dest = tmp_path / "root", tmp_path / "dest"
    for i in range(6):
        make_tiff(root / f"s{i % 2}" / f"p{i}.tif")
    assert t2j.main(["--root", str(root), "--dest", str(dest), "--workers", "4"]) == 0
    assert len(list(root.rglob("*.jpg"))) == 6 and len(list(dest.rglob("*.tif"))) == 6
    assert not list(root.rglob("*.tif")) and not list(root.rglob("*.part.jpg"))
