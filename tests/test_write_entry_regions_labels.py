"""Box labels come from the person tags already in the image; removed boxes stay removed."""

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
FLAG = "Review status: NOT REVIEWED (machine transcription, check every value against the image)"
LINE = "Entry region: x=0.12 y=0.40 w=0.55 h=0.06"


def sha(path: Path) -> str:
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make(root: Path, stem: str, tags: list[str], extra: list[str] | None = None) -> tuple[Path, Path]:
    root.mkdir(parents=True, exist_ok=True)
    jpg = root / f"{stem}.jpg"
    Image.new("RGB", (40, 30), (120, 90, 60)).save(jpg)
    args = ["-overwrite_original", "-struct", "-EXIF:Artist=Jakub"] + [f"-XMP-digiKam:TagsList+={t}" for t in tags] + (extra or [])
    run_exiftool(args + [str(jpg)], EXE)
    md = root / f"{stem}.md"
    md.write_text(f"# H\n\n{FLAG}\n\n{LINE}\n\nbody\n", encoding="utf-8")
    return md, jpg


def mp(jpg: Path) -> list[dict]:
    data = json.loads(run_exiftool(["-j", "-struct", "-XMP-MP:RegionInfoMP", str(jpg)], EXE))[0]
    return (data.get("RegionInfoMP") or {}).get("Regions", [])


# ---- matching ----

def test_person_tags_skip_system_tags():
    snap = {"XMP-digiKam:TagsList": ["_year/1810s/1810", "_documents/birth certificate", "Jakub/Pandi Barbora 1810",
                                     "Deni/Pandi Michal", "Jakub/_indirect_family/Piskovsky Ruzena 1889", "Deni", "_assignment/deni"]}
    assert wer.person_tags_of(snap) == ["Pandi Barbora 1810", "Pandi Michal", "Piskovsky Ruzena 1889"]


@pytest.mark.parametrize("name, tags, expected", [
    ("Pandi Borbala", ["Pandi Michal", "Pandi Barbora 1810", "Beno Alzbeta"], "Pandi Barbora 1810"),
    ("Moncsek Josephus", ["Kovacs Maria 1790", "Moncek Jozef st.", "Kosec Katarina"], "Moncek Jozef st."),
    ("Kacso Erzsebet", ["Majetenyi Jan 1860", "Kacso Alzbeta"], "Kacso Alzbeta"),
    ("Dojcsan Maria", ["Harcsa Barbara 1852", "Dojcsan Josephus 1846", "Dojcsan Maria 1883"], "Dojcsan Maria 1883"),
])
def test_match_tag_finds_the_spelling_variant(name, tags, expected):
    assert wer.match_tag(name, tags) == expected


@pytest.mark.parametrize("name, tags", [
    ("Pandi Borbala", []),
    ("Pandi Borbala", ["Kovacs Maria 1790", "Kosec Katarina"]),
    ("Smekal Bartolomej", ["Smekal Bartolomej", "Smekal Bartolomej st."]),  # two equally good tags: do not guess
])
def test_match_tag_returns_none_when_unsure(name, tags):
    assert wer.match_tag(name, tags) is None


def test_a_joined_marriage_file_name_is_split_into_two_people():
    assert wer.names_from_filename("1837_10_09-Polyak_Adamus_Hazucha_Maria-svadobny_zaznam") == ["Polyak Adamus", "Hazucha Maria"]
    assert wer.names_from_filename("1837_10_09-Polyak_Adamus_Hazucha_Maria-rodny_zaznam") == ["Polyak Adamus Hazucha Maria"]


# ---- writing ----

@needs_exiftool
def test_new_box_is_labelled_with_the_tag_of_the_image(tmp_path):
    md, jpg = make(tmp_path / "r", "1810_06_09-Pandi_Borbala-rodny_zaznam",
                   ["Deni/Pandi Michal", "Jakub/Pandi Barbora 1810", "_year/1810s"])
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=tmp_path / "r") == "written"
    assert mp(jpg) == [{"PersonDisplayName": "Pandi Barbora 1810", "Rectangle": "0.12, 0.4, 0.55, 0.06"}]
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=tmp_path / "r") == "unchanged"


@needs_exiftool
def test_marriage_gets_one_box_per_person_labelled_by_their_tags(tmp_path):
    md, jpg = make(tmp_path / "r", "1837_10_09-Polyak_Adamus_Hazucha_Maria-svadobny_zaznam",
                   ["Jakub/Polyak Adamus 1810", "Jakub/Hazucha Maria", "_documents/marriage certificate"])
    wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=tmp_path / "r")
    assert sorted(r["PersonDisplayName"] for r in mp(jpg)) == ["Hazucha Maria", "Polyak Adamus 1810"]
    assert {r["Rectangle"] for r in mp(jpg)} == {"0.12, 0.4, 0.55, 0.06"}


@needs_exiftool
def test_without_a_matching_tag_the_file_name_is_used(tmp_path):
    md, jpg = make(tmp_path / "r", "1810_06_09-Pandi_Borbala-rodny_zaznam", ["_year/1810s"])
    wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=tmp_path / "r")
    assert mp(jpg)[0]["PersonDisplayName"] == "Pandi Borbala"


@needs_exiftool
def test_a_box_that_was_written_and_then_removed_is_not_added_back(tmp_path):
    root = tmp_path / "r"
    md, jpg = make(root, "1810_06_09-Pandi_Borbala-rodny_zaznam", [])
    run_exiftool(["-overwrite_original", "-XMP-MP:RegionInfoMP=", str(jpg)], EXE)
    before = sha(jpg)
    written_before = {jpg.relative_to(root).as_posix().lower()}
    result = wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=root, written_before=written_before)
    assert result.startswith("skipped") and "removed" in result
    assert sha(jpg) == before
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=root, written_before=set()) == "written"


def test_load_written_reads_every_manifest_with_its_folder(tmp_path):
    (tmp_path / "Jakub" / "1790").mkdir(parents=True)
    (tmp_path / "manifest.jsonl").write_text(json.dumps({"image": "Deni/A.jpg"}) + "\n", encoding="utf-8")
    (tmp_path / "Jakub" / "1790" / "manifest.jsonl").write_text(json.dumps({"image": "B.JPG"}) + "\n", encoding="utf-8")
    assert wer.load_written(tmp_path) == {"deni/a.jpg", "jakub/1790/b.jpg"}


# ---- relabel ----

@needs_exiftool
def test_relabel_replaces_the_file_name_label_with_the_tag_and_touches_nothing_else(tmp_path):
    root = tmp_path / "r"
    md, jpg = make(root, "1810_06_09-Pandi_Borbala-rodny_zaznam", [],
                   ["-XMP-MP:RegionInfoMP={Regions=[{PersonDisplayName=Deni},{PersonDisplayName=Pandi Borbala,Rectangle=%s}]}"
                    % wer.escape_struct("0.12, 0.4, 0.55, 0.06")])
    run_exiftool(["-overwrite_original", "-XMP-digiKam:TagsList+=Jakub/Pandi Barbora 1810", str(jpg)], EXE)
    before = {k: v for k, v in wer.comparable(wer.snapshot(jpg, EXE)).items()}
    original = sha(jpg)
    assert wer.relabel(md, EXE, apply=False, backup_dir=tmp_path / "bk", root=root) == "relabelled"
    assert sha(jpg) == original and not (tmp_path / "bk").exists()
    assert wer.relabel(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=root) == "relabelled"
    assert mp(jpg) == [{"PersonDisplayName": "Deni"}, {"PersonDisplayName": "Pandi Barbora 1810", "Rectangle": "0.12, 0.4, 0.55, 0.06"}]
    assert wer.comparable(wer.snapshot(jpg, EXE)) == before
    assert sha(tmp_path / "bk" / jpg.name) == original
    assert wer.relabel(md, EXE, apply=True, backup_dir=tmp_path / "bk2", root=root) == "unchanged"


@needs_exiftool
def test_relabel_splits_a_joined_marriage_label_and_leaves_user_boxes_alone(tmp_path):
    root = tmp_path / "r"
    md, jpg = make(root, "1837_10_09-Polyak_Adamus_Hazucha_Maria-svadobny_zaznam",
                   ["Jakub/Polyak Adamus 1810", "Jakub/Hazucha Maria"],
                   ["-XMP-MP:RegionInfoMP={Regions=[{PersonDisplayName=Polyak Adamus Hazucha Maria,Rectangle=%s},"
                    "{PersonDisplayName=Somebody,Rectangle=%s}]}" % (wer.escape_struct("0.12, 0.4, 0.55, 0.06"),
                                                                    wer.escape_struct("0.7, 0.1, 0.2, 0.1"))])
    assert wer.relabel(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=root) == "relabelled"
    got = sorted((r["PersonDisplayName"], r["Rectangle"]) for r in mp(jpg))
    assert got == [("Hazucha Maria", "0.12, 0.4, 0.55, 0.06"), ("Polyak Adamus 1810", "0.12, 0.4, 0.55, 0.06"),
                   ("Somebody", "0.7, 0.1, 0.2, 0.1")]


@needs_exiftool
def test_relabel_does_not_touch_a_label_that_already_is_a_tag_or_a_box_without_a_matching_tag(tmp_path):
    root = tmp_path / "r"
    md, jpg = make(root, "1810_06_09-Pandi_Borbala-rodny_zaznam", ["Jakub/Pandi Barbora 1810"],
                   ["-XMP-MP:RegionInfoMP={Regions=[{PersonDisplayName=Pandi Barbora 1810,Rectangle=%s}]}"
                    % wer.escape_struct("0.12, 0.4, 0.55, 0.06")])
    assert wer.relabel(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=root) == "unchanged"
    md2, jpg2 = make(root, "1811_06_09-Aaa_Bbb-rodny_zaznam", ["Jakub/Zzz Qqq"],
                     ["-XMP-MP:RegionInfoMP={Regions=[{PersonDisplayName=Aaa Bbb,Rectangle=%s}]}" % wer.escape_struct("0.12, 0.4, 0.55, 0.06")])
    assert wer.relabel(md2, EXE, apply=True, backup_dir=tmp_path / "bk", root=root).startswith("skipped")


def test_a_different_given_name_with_the_same_surname_is_not_a_match():
    assert wer.match_tag("Pandi Borbala", ["Pandi Michal"]) is None


@needs_exiftool
def test_sync_back_recognises_a_box_that_carries_the_tag_label(tmp_path):
    root = tmp_path / "r"
    md, jpg = make(root, "1810_06_09-Pandi_Borbala-rodny_zaznam", ["Jakub/Pandi Barbora 1810"],
                   ["-XMP-MP:RegionInfoMP={Regions=[{PersonDisplayName=Pandi Barbora 1810,Rectangle=%s}]}"
                    % wer.escape_struct("0.1, 0.38, 0.6, 0.09"),
                    "-XMP-mwg-rs:RegionInfo={AppliedToDimensions={H=30,W=40,Unit=pixel},RegionList=[{Area={H=0.09,W=0.6,X=0.4,Y=0.425,"
                    "Unit=normalized},Name=Pandi Barbora 1810,Type=Face}]}"])
    assert wer.sync_back(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=root) == "synced"
    assert wer.parse_entry_region(md.read_text(encoding="utf-8")) == pytest.approx((0.1, 0.38, 0.6, 0.09), abs=1e-3)
    info = json.loads(run_exiftool(["-j", "-struct", "-XMP-mwg-rs:RegionInfo", str(jpg)], EXE))[0].get("RegionInfo")
    assert not info


@needs_exiftool
def test_relabel_copes_with_a_name_only_entry_that_has_the_same_name(tmp_path):
    root = tmp_path / "r"
    md, jpg = make(root, "1886_08_28-Hecko_Maria-rodny_zaznam", ["Deni/Hecko Maria 1886"],
                   ["-XMP-MP:RegionInfoMP={Regions=[{PersonDisplayName=Hecko Maria},{PersonDisplayName=Hecko Maria,Rectangle=%s}]}"
                    % wer.escape_struct("0.12, 0.4, 0.55, 0.06")])
    assert wer.relabel(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=root) == "relabelled"
    assert sorted((r["PersonDisplayName"], r.get("Rectangle")) for r in mp(jpg) if True) == sorted(
        [("Hecko Maria", None), ("Hecko Maria 1886", "0.12, 0.4, 0.55, 0.06")], key=lambda t: (t[0], t[1] or ""))


@pytest.mark.parametrize("name, tags, year, expected", [
    ("Bozsik Maria", ["Bozsik Anna 1823"], None, None),                       # a different given name
    ("Moncsek Josephus", ["Moncek Jozef st."], None, "Moncek Jozef st."),      # Latin/Hungarian/Slovak variants
    ("Madi Istvan", ["Madi Stefan"], None, "Madi Stefan"),
    ("Kacso Erzsebet", ["Kacso Alzbeta"], None, "Kacso Alzbeta"),
    ("Smekal Marie", ["Smekal Marianna"], None, None),                         # possibly someone else
    ("Madi Ester", ["Madi Estera"], None, "Madi Estera"),                      # close spelling
    ("Obeda Katalin", ["Obeda Katarina 1877"], 1845, None),                    # born after the record
    ("Obeda Katalin", ["Obeda Katarina 1877"], 1900, "Obeda Katarina 1877"),
    ("Franyk Andreas", ["Franik Andreas 1826"], 1842, "Franik Andreas 1826"),
])
def test_match_tag_given_name_variants_and_years(name, tags, year, expected):
    assert wer.match_tag(name, tags, year) == expected


# ---- sync: renamed boxes and removed boxes ----

def _boxed(tmp_path, tags=("Jakub/Pandi Barbora 1810",)):
    root = tmp_path / "r"
    md, jpg = make(root, "1810_06_09-Pandi_Borbala-rodny_zaznam", list(tags))
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk", root=root) == "written"
    return root, md, jpg


@needs_exiftool
def test_sync_back_takes_over_a_box_the_user_renamed_and_resized(tmp_path):
    root, md, jpg = _boxed(tmp_path)
    run_exiftool(["-overwrite_original", "-struct",
                  "-XMP-MP:RegionInfoMP={Regions=[{PersonDisplayName=Somebody Else 1810,Rectangle=%s}]}" % wer.escape_struct("0.1, 0.38, 0.6, 0.09"),
                  "-XMP-mwg-rs:RegionInfo={AppliedToDimensions={H=30,W=40,Unit=pixel},RegionList=[{Area={H=0.09,W=0.6,X=0.4,Y=0.425,"
                  "Unit=normalized},Name=Somebody Else 1810,Type=Face}]}", str(jpg)], EXE)
    assert wer.sync_back(md, EXE, apply=True, backup_dir=tmp_path / "bk2", root=root) == "synced"
    assert wer.parse_entry_region(md.read_text(encoding="utf-8")) == pytest.approx((0.1, 0.38, 0.6, 0.09), abs=1e-3)
    assert not json.loads(run_exiftool(["-j", "-struct", "-XMP-mwg-rs:RegionInfo", str(jpg)], EXE))[0].get("RegionInfo")
    assert mp(jpg) == [{"PersonDisplayName": "Somebody Else 1810", "Rectangle": "0.1, 0.38, 0.6, 0.09"}]


@needs_exiftool
def test_sync_back_removes_the_md_line_of_a_box_the_user_removed(tmp_path):
    root, md, jpg = _boxed(tmp_path)
    run_exiftool(["-overwrite_original", "-XMP-MP:RegionInfoMP=", str(jpg)], EXE)
    before_md, before_image = md.read_bytes(), sha(jpg)
    written = {jpg.relative_to(root).as_posix().lower()}
    assert wer.sync_back(md, EXE, apply=False, backup_dir=tmp_path / "bk2", root=root, written_before=written) == "removed"
    assert md.read_bytes() == before_md
    assert wer.sync_back(md, EXE, apply=True, backup_dir=tmp_path / "bk2", root=root, written_before=written) == "removed"
    text = md.read_text(encoding="utf-8")
    assert "Entry region" not in text and f"{FLAG}\n\nbody" in text  # one blank line left, nothing else touched
    assert (tmp_path / "bk2" / md.name).read_bytes() == before_md and sha(jpg) == before_image
    assert wer.process(md, EXE, apply=True, backup_dir=tmp_path / "bk3", root=root) == "no_region"


@needs_exiftool
def test_sync_back_keeps_the_md_line_when_the_box_was_never_written(tmp_path):
    root = tmp_path / "r"
    md, jpg = make(root, "1810_06_09-Pandi_Borbala-rodny_zaznam", [])
    before = md.read_bytes()
    result = wer.sync_back(md, EXE, apply=True, backup_dir=tmp_path / "bk2", root=root, written_before=set())
    assert result.startswith("skipped") and md.read_bytes() == before


@needs_exiftool
def test_removing_the_md_line_keeps_bom_and_windows_line_endings(tmp_path):
    root, md, jpg = _boxed(tmp_path)
    md.write_bytes("﻿# H\r\n\r\nEntry region: x=0.12 y=0.40 w=0.55 h=0.06\r\n\r\nbody\r\n".encode("utf-8"))
    run_exiftool(["-overwrite_original", "-XMP-MP:RegionInfoMP=", str(jpg)], EXE)
    wer.sync_back(md, EXE, apply=True, backup_dir=tmp_path / "bk2", root=root,
                  written_before={jpg.relative_to(root).as_posix().lower()})
    assert md.read_bytes() == "﻿# H\r\n\r\nbody\r\n".encode("utf-8")
