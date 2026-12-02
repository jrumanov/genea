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


# ---- Task 2
def make_jpeg(path: Path, date: str | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (8, 8)).save(path, "JPEG")
    if date is not None:
        run_exiftool(["-overwrite_original", f"-DateTimeOriginal={date}", str(path)])
    return path


def test_find_jpegs_recursive_case_insensitive_skips_dot_dirs(tmp_path):
    for rel in ["a.jpg", "s/B.JPEG", "s/c.tif", ".genea/d.jpg", ".dtrash/e.jpg", "s/.hidden/f.jpg"]:
        make_jpeg(tmp_path / rel)
    assert dff.find_jpegs(tmp_path) == sorted([tmp_path / "a.jpg", tmp_path / "s" / "B.JPEG"])


@needs_exiftool
def test_read_dates(tmp_path):
    p1 = make_jpeg(tmp_path / "a.jpg", "2016:07:15 15:01:27")
    p2 = make_jpeg(tmp_path / "b.jpg", "")
    p3 = make_jpeg(tmp_path / "c.jpg")
    exe = dff.require_exiftool()
    assert dff.read_dates([p1, p2, p3], exe) == {p1: "2016:07:15 15:01:27", p2: None, p3: None}


@needs_exiftool
def test_read_dates_more_than_one_chunk(tmp_path):
    paths = [make_jpeg(tmp_path / f"f{i}.jpg") for i in range(250)]
    got = dff.read_dates(paths, dff.require_exiftool())
    assert set(got) == set(paths)


def test_require_exiftool_missing(monkeypatch):
    monkeypatch.setattr(dff.shutil, "which", lambda _: None)
    with pytest.raises(SystemExit):
        dff.require_exiftool()


# ---- Task 3
@needs_exiftool
def test_write_dates_sets_value_and_keeps_mtime(tmp_path):
    p = make_jpeg(tmp_path / "a.jpg")
    os.utime(p, (1_000_000_000, 1_000_000_000))
    exe = dff.require_exiftool()
    assert dff.write_dates([(p, "1968:01:01 12:00:00")], exe) == {p: None}
    assert dff.read_dates([p], exe)[p] == "1968:01:01 12:00:00"
    assert abs(p.stat().st_mtime - 1_000_000_000) < 1


@needs_exiftool
def test_write_dates_non_ascii_name_and_uppercase_extension(tmp_path):
    p = make_jpeg(tmp_path / "Šťastná ľúbica.JPG")
    exe = dff.require_exiftool()
    assert dff.write_dates([(p, "1915:02:01 12:00:00")], exe) == {p: None}
    assert dff.read_dates([p], exe)[p] == "1915:02:01 12:00:00"


@needs_exiftool
def test_one_bad_file_fails_alone(tmp_path):
    good1, good2 = make_jpeg(tmp_path / "g1.jpg"), make_jpeg(tmp_path / "g2.jpg")
    bad = tmp_path / "bad.jpg"
    bad.write_text("this is not a jpeg")
    exe = dff.require_exiftool()
    result = dff.write_dates([(good1, "1950:01:01 12:00:00"), (bad, "1951:01:01 12:00:00"),
                              (good2, "1952:01:01 12:00:00")], exe)
    assert result[good1] is None and result[good2] is None
    assert isinstance(result[bad], Exception)
    assert dff.read_dates([good1, good2], exe) == {good1: "1950:01:01 12:00:00", good2: "1952:01:01 12:00:00"}


@needs_exiftool
def test_write_dates_more_than_one_batch(tmp_path):
    paths = [make_jpeg(tmp_path / f"f{i}.jpg") for i in range(250)]
    exe = dff.require_exiftool()
    result = dff.write_dates([(p, f"19{i % 90 + 10}:03:04 12:00:00") for i, p in enumerate(paths)], exe)
    assert all(v is None for v in result.values())
    got = dff.read_dates(paths, exe)
    assert got[paths[0]] == "1910:03:04 12:00:00" and got[paths[249]] == "1979:03:04 12:00:00"


# ---- Task 4
def dates(*paths: Path) -> dict[Path, str | None]:
    return dff.read_dates(list(paths), dff.require_exiftool())


def summary(caplog) -> str:
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("updated")][-1]


@needs_exiftool
def test_main_writes_dates_and_counts(tmp_path, monkeypatch, caplog):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "root"
    full = make_jpeg(root / "1903_09_12-a.jpg")
    month = make_jpeg(root / "s" / "1915_02_00-b.jpeg")
    approx = make_jpeg(root / "s" / "1910_00_00~-c.JPG")
    plain = make_jpeg(root / "deni_0016.jpg")
    bad = make_jpeg(root / "1915_13_01-x.jpg")
    same = make_jpeg(root / "2009_11_15-d.jpg", "2009:11:15 13:43:12")
    with caplog.at_level("INFO", logger="dates_from_filenames"):
        assert dff.main(["--root", str(root)]) == 0
    got = dates(full, month, approx, plain, bad, same)
    assert got[full] == "1903:09:12 12:00:00" and got[month] == "1915:02:01 12:00:00"
    assert got[approx] == "1910:01:01 12:00:00"
    assert got[plain] is None and got[bad] is None and got[same] == "2009:11:15 13:43:12"
    assert summary(caplog).startswith(
        "updated 3, kept existing 1 (0 differ from the filename date), no prefix 1, invalid 1, failed 0")
    assert "invalid" in caplog.text and "1915_13_01-x.jpg" in caplog.text


@needs_exiftool
def test_existing_date_is_kept_and_counted_as_differing(tmp_path, monkeypatch, caplog):
    monkeypatch.chdir(tmp_path)
    p = make_jpeg(tmp_path / "root" / "2017_08_15-scan.jpg", "2022:04:16 10:38:26")
    q = make_jpeg(tmp_path / "root" / "2016_00_00-dsc.jpg", "2016:03:30 09:45:27")  # year known only: agrees
    with caplog.at_level("INFO", logger="dates_from_filenames"):
        assert dff.main(["--root", str(tmp_path / "root")]) == 0
    assert dates(p, q) == {p: "2022:04:16 10:38:26", q: "2016:03:30 09:45:27"}
    assert "kept existing 2 (1 differ from the filename date)" in summary(caplog)


@needs_exiftool
def test_overwrite_replaces_existing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    p = make_jpeg(tmp_path / "root" / "2017_08_15-scan.jpg", "2022:04:16 10:38:26")
    assert dff.main(["--root", str(tmp_path / "root"), "--overwrite"]) == 0
    assert dates(p)[p] == "2017:08:15 12:00:00"


@needs_exiftool
def test_dry_run_changes_nothing(tmp_path, monkeypatch, caplog):
    monkeypatch.chdir(tmp_path)
    p = make_jpeg(tmp_path / "root" / "1968_00_00-a.jpg")
    os.utime(p, (1_000_000_000, 1_000_000_000))
    with caplog.at_level("INFO", logger="dates_from_filenames"):
        assert dff.main(["--root", str(tmp_path / "root"), "--dry-run"]) == 0
    assert dates(p)[p] is None and abs(p.stat().st_mtime - 1_000_000_000) < 1
    assert summary(caplog).startswith("updated 1,")


def test_failure_returns_one(tmp_path, monkeypatch, caplog):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "root"
    root.mkdir()
    for n in ("1968_00_00-a.jpg", "1969_00_00-b.jpg"):
        (root / n).write_bytes(b"x")
    monkeypatch.setattr(dff, "require_exiftool", lambda: "exiftool")
    monkeypatch.setattr(dff, "read_dates", lambda paths, exe, *a: {p: None for p in paths})
    monkeypatch.setattr(dff, "write_dates",
                        lambda items, exe, *a: {p: (RuntimeError("boom") if p.name.startswith("1968") else None)
                                            for p, _ in items})
    with caplog.at_level("INFO", logger="dates_from_filenames"):
        assert dff.main(["--root", str(root)]) == 1
    assert "FAILED" in caplog.text and "1968_00_00-a.jpg" in caplog.text
    assert "updated 1," in summary(caplog) and "failed 1" in summary(caplog)


# ---- Review fix: only the real EXIF date counts as "already has a date"
@needs_exiftool
def test_iptc_scan_date_is_not_an_existing_exif_date(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    p = make_jpeg(tmp_path / "root" / "1980_00_00~-babka.jpg")
    run_exiftool(["-overwrite_original", "-IPTC:DateCreated=2023:03:06", "-IPTC:TimeCreated=18:27:01", str(p)])
    assert dff.read_dates([p], dff.require_exiftool())[p] is None  # exiftool's derived Composite date is ignored
    assert dff.main(["--root", str(tmp_path / "root")]) == 0
    assert dates(p)[p] == "1980:01:01 12:00:00"


# ---- Immich
def test_immich_path_and_iso():
    root = Path("D:/Foto DB")
    assert dff.immich_path(root / "Deni" / "a b" / "x.jpg", root, "/mnt/photos") == "/mnt/photos/Deni/a b/x.jpg"
    assert dff.immich_iso("1909:05:01 12:00:00") == "1909-05-01T12:00:00.000Z"


def _immich_client(assets, puts):
    import httpx

    def handler(request):
        body = json.loads(request.content or b"{}")
        if request.method == "POST":
            items = [{"id": i, "originalPath": p} for p, i in assets.items() if p == body["originalPath"]]
            return httpx.Response(200, json={"assets": {"items": items}})
        puts.append((request.url.path, body))
        return httpx.Response(200, json={})

    return httpx.Client(base_url="http://immich", transport=httpx.MockTransport(handler))


def test_immich_set_date_updates_only_the_date():
    puts = []
    client = _immich_client({"/p/1909_05_00-a.jpg": "id1"}, puts)
    assert dff.immich_set_date(client, "/p/1909_05_00-a.jpg", "1909:05:01 12:00:00") is True
    assert puts == [("/api/assets/id1", {"dateTimeOriginal": "1909-05-01T12:00:00.000Z"})]


def test_immich_set_date_unknown_asset_sends_no_update():
    puts = []
    client = _immich_client({}, puts)
    assert dff.immich_set_date(client, "/p/none.jpg", "1909:05:01 12:00:00") is False
    assert puts == []


def test_immich_url_requires_root_and_key(monkeypatch):
    monkeypatch.delenv("IMMICH_API_KEY", raising=False)
    with pytest.raises(SystemExit):
        dff.main(["--immich-url", "http://x", "--immich-root", "/p"])
