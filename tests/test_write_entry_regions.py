import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("write_entry_regions", SCRIPTS / "write_entry_regions.py")
wer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wer)

FLAG = "Review status: NOT REVIEWED (machine transcription, check every value against the image)"


def test_parse_entry_region_ok():
    text = f"# Header\n\n{FLAG}\n\nEntry region: x=0.12 y=0.40 w=0.55 h=0.06 (approx)\n\nbody"
    assert wer.parse_entry_region(text) == (0.12, 0.40, 0.55, 0.06)


def test_parse_entry_region_missing_returns_none():
    assert wer.parse_entry_region(f"# Header\n\n{FLAG}\n") is None


def test_parse_entry_region_two_lines_fails():
    text = "Entry region: x=0.1 y=0.1 w=0.2 h=0.2\nEntry region: x=0.3 y=0.3 w=0.2 h=0.2\n"
    with pytest.raises(ValueError, match="two"):
        wer.parse_entry_region(text)


@pytest.mark.parametrize("line", [
    "x=1.2 y=0.1 w=0.1 h=0.1",
    "x=0.2 y=0.1 w=0.9 h=0.1",
    "x=0.2 y=0.95 w=0.1 h=0.1",
    "x=0.2 y=-0.1 w=0.1 h=0.1",
    "x=0.2 y=0.1 w=0.1 h=abc",
])
def test_parse_entry_region_out_of_bounds_fails(line):
    with pytest.raises(ValueError):
        wer.parse_entry_region(f"Entry region: {line}\n")


def test_parse_entry_region_crlf_and_bom():
    text = "﻿# H\r\n\r\nEntry region: x=0.1 y=0.2 w=0.3 h=0.4\r\n"
    assert wer.parse_entry_region(text) == (0.1, 0.2, 0.3, 0.4)


@pytest.mark.parametrize("stem, expected", [
    ("1810_06_09-Pandi_Borbala-rodny_zaznam", ["Pandi Borbala"]),
    ("1899-Weiss_Jan-Moncek_Anna-svadobny_zaznam_a1", ["Weiss Jan", "Moncek Anna"]),
    ("1844_07-14-Weiss_Jan-rodny_zaznam", ["Weiss Jan"]),
    ("1941-Weiss_Jan-umrtny_zaznam", ["Weiss Jan"]),
    ("Kurimsky_Anna-1838_06_02-rodny_zaznam", ["Kurimsky Anna"]),
    ("1821_03_25- Szabopal_Susanna-rodny_zaznam", ["Szabopal Susanna"]),
    ("1905_10_20-Kulich_Stefania-rodny_zaznam-1910_09_07-Kulich_Istvan-rodny_zaznam", []),
    ("1882_06_06-Majetenyi_Janos-Kacso-Erzsebet-sobasny_zaznam", []),
    ("1793_07_18-Csisz_Maria-rodny-zaznam", ["Csisz Maria"]),
    ("1842_00_00-Dzurisin_Erzebet-rodný_zaznam", ["Dzurisin Erzebet"]),
    ("1844_07_04-Weiss_Golda-krstny_zaznam_2", ["Weiss Golda"]),
    ("1846_05_03-Weiss_Simon-krstny_zaznam_a", ["Weiss Simon"]),
    ("1875_10_08-Weiss_Albert_rodny_zaznam_3", ["Weiss Albert"]),
    ("1877_06_21-Obeda_Catharina_rodny_krstny_zaznam", ["Obeda Catharina"]),
    ("1845_01_30-Bulko_Zuzana-rodny_krsny_zaznam", ["Bulko Zuzana"]),
    ("1895_07_20-Fabik_Stefan_krstny-zaznam_2", ["Fabik Stefan"]),
    ("1820_11_19-Klucsik_Maria-svadobny-zaznam", ["Klucsik Maria"]),
    ("1844_08_04-Dojcsan_Ferentz-rodny_zaznam - Copy", ["Dojcsan Ferentz"]),
    ("1910_08_18-Weiss_Anna-rodny_list", []),
    ("1873_00_00-Smekal_Marie-skolsky_zaznam", []),
    ("1986_04_12-mamina_1857a1-svadobny_zaznam", []),
    ("notes", []),
])
def test_names_from_filename_single_marriage_and_unparseable(stem, expected):
    assert wer.names_from_filename(stem) == expected


def test_find_image_prefers_image_and_ignores_pdf(tmp_path):
    md = tmp_path / "a-X_Y-rodny_zaznam.md"
    md.write_text("x")
    assert wer.find_image(md) is None
    (tmp_path / "a-X_Y-rodny_zaznam.pdf").write_bytes(b"x")
    assert wer.find_image(md) is None
    (tmp_path / "a-X_Y-rodny_zaznam.JPG").write_bytes(b"x")
    assert wer.find_image(md) == tmp_path / "a-X_Y-rodny_zaznam.JPG"


# ---- Task 2: writing ----

import json
import shutil

from PIL import Image

from genea.exiftool import run_exiftool

needs_exiftool = pytest.mark.skipif(shutil.which("exiftool") is None, reason="ExifTool not available")
EXE = shutil.which("exiftool") or "exiftool"
STEM = "1810_06_09-Pandi_Borbala-rodny_zaznam"
LINE = "Entry region: x=0.12 y=0.40 w=0.55 h=0.06\n"
MWG_FACE = (
    '{AppliedToDimensions={H=30,W=40,Unit=pixel},'
    'RegionList=[{Area={H=0.5,W=0.5,X=0.5,Y=0.5,Unit=normalized},Name=Anna,Type=Face}]}'
)


def make_page(folder: Path, stem: str = STEM, md_text: str | None = None) -> tuple[Path, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    jpg = folder / f"{stem}.jpg"
    Image.new("RGB", (40, 30)).save(jpg)
    md = folder / f"{stem}.md"
    md.write_text(f"# H\n\n{FLAG}\n\n{LINE if md_text is None else md_text}\nbody\n", encoding="utf-8")
    return md, jpg


def mp_regions(jpg: Path) -> list[dict]:
    data = json.loads(run_exiftool(["-j", "-struct", "-XMP-MP:RegionInfoMP", str(jpg)], EXE))[0]
    return data.get("RegionInfoMP", {}).get("Regions", [])


def mwg_list(jpg: Path):
    data = json.loads(run_exiftool(["-j", "-struct", "-XMP-mwg-rs:RegionInfo", str(jpg)], EXE))[0]
    return data.get("RegionInfo", {}).get("RegionList")


@needs_exiftool
def test_escape_struct_round_trips(tmp_path):
    _, jpg = make_page(tmp_path)
    name = "a,b|c{d}[e]"
    struct = "{Regions=[{PersonDisplayName=%s,Rectangle=%s}]}" % (
        wer.escape_struct(name), wer.escape_struct("0.1, 0.2, 0.3, 0.4"))
    run_exiftool(["-overwrite_original", "-struct", f"-XMP-MP:RegionInfoMP={struct}", str(jpg)], EXE)
    assert mp_regions(jpg) == [{"PersonDisplayName": name, "Rectangle": "0.1, 0.2, 0.3, 0.4"}]


@needs_exiftool
def test_apply_writes_mp_region(tmp_path):
    md, jpg = make_page(tmp_path)
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk") == "written"
    assert mp_regions(jpg) == [{"PersonDisplayName": "Pandi Borbala", "Rectangle": "0.12, 0.4, 0.55, 0.06"}]


@needs_exiftool
def test_marriage_two_regions_same_rectangle(tmp_path):
    md, jpg = make_page(tmp_path, "1899-Weiss_Jan-Moncek_Anna-svadobny_zaznam")
    wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk")
    regions = mp_regions(jpg)
    assert [r["PersonDisplayName"] for r in regions] == ["Weiss Jan", "Moncek Anna"]
    assert {r["Rectangle"] for r in regions} == {"0.12, 0.4, 0.55, 0.06"}


@needs_exiftool
def test_dry_run_changes_nothing(tmp_path):
    md, jpg = make_page(tmp_path)
    before = jpg.read_bytes()
    assert wer.process(md, EXE, apply=False) == "written"
    assert jpg.read_bytes() == before


@needs_exiftool
def test_rerun_is_unchanged(tmp_path):
    md, jpg = make_page(tmp_path)
    wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk")
    before = jpg.read_bytes()
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk") == "unchanged"
    assert jpg.read_bytes() == before


@needs_exiftool
def test_mwg_faces_untouched(tmp_path):
    md, jpg = make_page(tmp_path)
    run_exiftool(["-overwrite_original", "-struct", f"-XMP-mwg-rs:RegionInfo={MWG_FACE}", str(jpg)], EXE)
    faces = mwg_list(jpg)
    assert faces
    wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk")
    assert mwg_list(jpg) == faces
    assert len(mp_regions(jpg)) == 1


def put_mp(jpg: Path, *entries: str) -> None:
    """Write MP entries given as 'Name' (name only) or 'Name@x|, y|, w|, h' (with rectangle)."""
    parts = []
    for e in entries:
        name, _, rect = e.partition("@")
        parts.append("{PersonDisplayName=%s%s}" % (name, f",Rectangle={rect}" if rect else ""))
    run_exiftool(["-overwrite_original", "-struct", "-XMP-MP:RegionInfoMP={Regions=[%s]}" % ",".join(parts),
                  str(jpg)], EXE)


@needs_exiftool
def test_foreign_mp_regions_are_kept_and_ours_added(tmp_path):
    md, jpg = make_page(tmp_path)
    put_mp(jpg, "Deni", "Somebody Else@0.1|, 0.1|, 0.2|, 0.2")
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk") == "written"
    assert mp_regions(jpg) == [
        {"PersonDisplayName": "Deni"},
        {"PersonDisplayName": "Somebody Else", "Rectangle": "0.1, 0.1, 0.2, 0.2"},
        {"PersonDisplayName": "Pandi Borbala", "Rectangle": "0.12, 0.4, 0.55, 0.06"},
    ]


@needs_exiftool
def test_rerun_with_foreign_regions_is_unchanged(tmp_path):
    md, jpg = make_page(tmp_path)
    put_mp(jpg, "Deni")
    wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk")
    before = jpg.read_bytes()
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk") == "unchanged"
    assert jpg.read_bytes() == before


@needs_exiftool
def test_stale_own_box_is_replaced_not_duplicated(tmp_path):
    md, jpg = make_page(tmp_path)
    put_mp(jpg, "Deni", "Pandi Borbala@0.5|, 0.5|, 0.1|, 0.1")
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk").startswith("skipped")  # edited outside
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk", force=True) == "written"
    assert mp_regions(jpg) == [
        {"PersonDisplayName": "Deni"},
        {"PersonDisplayName": "Pandi Borbala", "Rectangle": "0.12, 0.4, 0.55, 0.06"},
    ]


@needs_exiftool
def test_name_only_entry_with_our_name_is_foreign(tmp_path):
    md, jpg = make_page(tmp_path)
    put_mp(jpg, "Pandi Borbala")
    wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk")
    assert mp_regions(jpg) == [
        {"PersonDisplayName": "Pandi Borbala"},
        {"PersonDisplayName": "Pandi Borbala", "Rectangle": "0.12, 0.4, 0.55, 0.06"},
    ]


def test_no_image_pdf_only_and_unparseable_name_skipped(tmp_path):
    md = tmp_path / f"{STEM}.md"
    md.write_text(LINE, encoding="utf-8")
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk").startswith("skipped")
    (tmp_path / f"{STEM}.pdf").write_bytes(b"x")
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk").startswith("skipped")
    md2, _ = make_page(tmp_path, "notes")
    assert wer.process(md2, EXE, apply=True, backup_dir=tmp_path / "bk").startswith("skipped")


def test_no_region_line(tmp_path):
    md, _ = make_page(tmp_path, md_text="")
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk") == "no_region"


@needs_exiftool
def test_main_counts_and_exit_code(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "root"
    good_md, good = make_page(root / "a")
    bad_md, bad = make_page(root / "b", "1811_01_01-Bad_Box-rodny_zaznam",
                            "Entry region: x=0.9 y=0.1 w=0.5 h=0.1\n")
    assert wer.main(["--root", str(root), "--apply", "--backup-dir", str(tmp_path / "bk")]) == 1
    assert len(mp_regions(good)) == 1
    assert mp_regions(bad) == []
    assert list(tmp_path.glob("write_entry_regions_*.log"))


@needs_exiftool
def test_diacritics_in_path(tmp_path):
    md, jpg = make_page(tmp_path / "Šúľová rodina")
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk") == "written"
    assert len(mp_regions(jpg)) == 1


@needs_exiftool
def test_apply_keeps_file_modification_time(tmp_path):
    import os
    md, jpg = make_page(tmp_path)
    os.utime(jpg, (1_000_000_000, 1_000_000_000))
    wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk")
    assert int(jpg.stat().st_mtime) == 1_000_000_000


@needs_exiftool
def test_name_with_leading_space_in_file_name_reruns_unchanged(tmp_path):
    md, jpg = make_page(tmp_path, "1821_03_25- Szabopal_Susanna-rodny_zaznam")
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk") == "written"
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk") == "unchanged"
