import importlib.util
import json
import os
import shutil
from pathlib import Path

import pytest
from PIL import Image

from genea.exiftool import run_exiftool

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "dates_from_filenames.py"
spec = importlib.util.spec_from_file_location("dates_from_filenames", SCRIPT)
dff = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dff)

HAS_EXIFTOOL = shutil.which("exiftool") is not None
needs_exiftool = pytest.mark.skipif(not HAS_EXIFTOOL, reason="ExifTool not available")


# ---- Task 1
@pytest.mark.parametrize("name, expected", [
    ("1903_09_12-x.jpg", "1903:09:12 12:00:00"),
    ("1915_02_00-x.jpg", "1915:02:01 12:00:00"),
    ("1968_00_00-x.jpg", "1968:01:01 12:00:00"),
    ("1910_00_00~-x.jpg", "1910:01:01 12:00:00"),
    ("1942_07_00~-x.jpg", "1942:07:01 12:00:00"),
    ("1975_11_07~-x.jpg", "1975:11:07 12:00:00"),
    ("2024_02_29-x.jpg", "2024:02:29 12:00:00"),
])
def test_parse_prefix_valid(name, expected):
    assert dff.parse_prefix(name) == expected


@pytest.mark.parametrize("name", ["deni_0016.jpg", "1968_00-x.jpg", "1968_00_00x.jpg", "IMG_6211.JPG"])
def test_parse_prefix_no_prefix(name):
    assert dff.parse_prefix(name) is None


@pytest.mark.parametrize("name", [
    "1915_13_01-x.jpg", "1915_00_05-x.jpg", "0000_01_01-x.jpg", "1915_06_31-x.jpg", "2023_02_29-x.jpg",
])
def test_parse_prefix_invalid(name):
    with pytest.raises(dff.InvalidDate):
        dff.parse_prefix(name)
