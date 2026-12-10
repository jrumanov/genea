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
