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
    assert got[plain] is None and got[bad] is None and got[same] == "2009:11:15 12:00:00"
    assert summary(caplog).startswith("updated 4, unchanged 0, no prefix 1, invalid 1, failed 0")
    assert "invalid" in caplog.text and "1915_13_01-x.jpg" in caplog.text


@needs_exiftool
def test_existing_date_is_replaced_and_old_value_logged(tmp_path, monkeypatch, caplog):
    monkeypatch.chdir(tmp_path)
    p = make_jpeg(tmp_path / "root" / "2017_08_15-scan.jpg", "2022:04:16 10:38:26")
    with caplog.at_level("INFO", logger="dates_from_filenames"):
        assert dff.main(["--root", str(tmp_path / "root")]) == 0
    assert dates(p)[p] == "2017:08:15 12:00:00"
    assert "2022:04:16 10:38:26 -> 2017:08:15 12:00:00" in caplog.text


@needs_exiftool
def test_unchanged_file_is_not_rewritten(tmp_path, monkeypatch, caplog):
    monkeypatch.chdir(tmp_path)
    p = make_jpeg(tmp_path / "root" / "2017_08_15-scan_1.jpg")
    assert dff.main(["--root", str(tmp_path / "root")]) == 0
    written = p.read_bytes()
    os.utime(p, (1_000_000_000, 1_000_000_000))
    caplog.clear()
    with caplog.at_level("INFO", logger="dates_from_filenames"):
        assert dff.main(["--root", str(tmp_path / "root")]) == 0
    assert p.read_bytes() == written and abs(p.stat().st_mtime - 1_000_000_000) < 1
    assert summary(caplog).startswith("updated 0, unchanged 1,")


@needs_exiftool
def test_new_file_in_a_series_writes_only_the_changed_files(tmp_path, monkeypatch, caplog):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "root"
    a, c = make_jpeg(root / "2000_02_03-deni_0541aa.jpg"), make_jpeg(root / "2000_02_03-deni_0541c.jpg")
    other = make_jpeg(root / "2000_02_03-jakub_004.jpg")
    assert dff.main(["--root", str(root)]) == 0
    b = make_jpeg(root / "2000_02_03-deni_0541b.jpg")
    caplog.clear()
    with caplog.at_level("INFO", logger="dates_from_filenames"):
        assert dff.main(["--root", str(root)]) == 0
    assert dates(a, b, c, other) == {a: "2000:02:03 12:00:00", b: "2000:02:03 12:00:01",
                                     c: "2000:02:03 12:00:02", other: "2000:02:03 12:01:00"}
    assert summary(caplog).startswith("updated 2, unchanged 2,")  # the new part and the part that moved


@needs_exiftool
def test_undated_files_are_never_written(tmp_path, monkeypatch, caplog):
    monkeypatch.chdir(tmp_path)
    plain = make_jpeg(tmp_path / "root" / "1950" / "weiss_0804.jpg", "2001:02:03 04:05:06")
    before = plain.read_bytes()
    with caplog.at_level("INFO", logger="dates_from_filenames"):
        assert dff.main(["--root", str(tmp_path / "root")]) == 0
    assert plain.read_bytes() == before
    assert "no prefix 1" in summary(caplog)


def test_overwrite_flag_is_gone(tmp_path):
    with pytest.raises(SystemExit):
        dff.main(["--root", str(tmp_path), "--overwrite"])


def _stub_immich(monkeypatch, tmp_path):
    pushed = {}
    monkeypatch.setenv("IMMICH_API_KEY", "k")
    monkeypatch.chdir(tmp_path)

    def fake(dates, root, server_root, url, key, workers, dry_run):
        pushed.update(dates)
        return len(dates), 0, 0

    monkeypatch.setattr(dff, "push_to_immich", fake)
    return pushed


@needs_exiftool
def test_immich_gets_only_the_files_written_in_this_run(tmp_path, monkeypatch):
    pushed = _stub_immich(monkeypatch, tmp_path)
    root = tmp_path / "root"
    old = make_jpeg(root / "2000_02_03-a_1.jpg", "2000:02:03 12:00:00")
    new = make_jpeg(root / "2001_02_03-a_1.jpg")
    assert dff.main(["--root", str(root), "--immich-url", "http://x", "--immich-root", "/p"]) == 0
    assert pushed == {new: "2001:02:03 12:00:00"}


@needs_exiftool
def test_date_resync_pushes_every_dated_file(tmp_path, monkeypatch):
    pushed = _stub_immich(monkeypatch, tmp_path)
    root = tmp_path / "root"
    old = make_jpeg(root / "2000_02_03-a_1.jpg", "2000:02:03 12:00:00")
    new = make_jpeg(root / "2001_02_03-a_1.jpg")
    make_jpeg(root / "undated.jpg")
    assert dff.main(["--root", str(root), "--immich-url", "http://x", "--immich-root", "/p", "--date-resync"]) == 0
    assert pushed == {old: "2000:02:03 12:00:00", new: "2001:02:03 12:00:00"}


def test_date_resync_needs_immich_url(tmp_path):
    with pytest.raises(SystemExit):
        dff.main(["--root", str(tmp_path), "--date-resync"])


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


# ---- Series times
@pytest.mark.parametrize("name, expected", [
    ("2000_02_03-deni_0541aa.jpg", "2000_02_03-deni_0541"),
    ("2000_02_03-jakub_004.jpg", "2000_02_03-jakub_004"),
    ("2000_02_03-adresa.jpg", "2000_02_03-adresa"),
    ("1910_00_00~-x_12b_copy.jpg", "1910_00_00~-x_12"),
    ("1999_06_30-jakub_0038a2.jpg", "1999_06_30-jakub_0038"),
    ("1947_00_00-selecky_0018b-k01s06.jpg", "1947_00_00-selecky_0018"),
])
def test_series_key(name, expected):
    assert dff.series_key(name) == expected


def paths(*names, folder="f"):
    return [Path(folder) / n for n in names]


def test_assign_times_parts_and_series():
    deni = paths("2000_02_03-deni_0541aa.jpg", "2000_02_03-deni_0541ab.jpg", "2000_02_03-deni_0541b.jpg", folder="a")
    jakub = paths("2000_02_03-jakub_004.jpg", folder="b")
    times = dff.assign_times(jakub + deni)
    assert [times[p] for p in deni] == ["2000:02:03 12:00:00", "2000:02:03 12:00:01", "2000:02:03 12:00:02"]
    assert times[jakub[0]] == "2000:02:03 12:01:00"


def test_adding_a_part_does_not_move_other_series():
    base = paths("2000_02_03-deni_0541aa.jpg", "2000_02_03-deni_0541b.jpg", "2000_02_03-jakub_004.jpg")
    before = dff.assign_times(base)[base[2]]
    after = dff.assign_times(base + paths("2000_02_03-deni_0541ac.jpg"))[base[2]]
    assert before == after == "2000:02:03 12:01:00"


def test_series_of_61_takes_two_minutes_and_60_takes_one():
    big = paths(*[f"2000_02_03-a_001{chr(97 + i // 26)}{chr(97 + i % 26)}.jpg" for i in range(61)], "2000_02_03-b_001.jpg")
    assert dff.assign_times(big)[big[-1]] == "2000:02:03 12:02:00"
    sixty = paths(*[f"2000_02_03-a_001{chr(97 + i // 26)}{chr(97 + i % 26)}.jpg" for i in range(60)], "2000_02_03-b_001.jpg")
    assert dff.assign_times(sixty)[sixty[-1]] == "2000:02:03 12:01:00"


def test_unknown_month_sorts_before_real_jan_1():
    unknown, real = paths("1968_00_00-a_1.jpg")[0], paths("1968_01_01-a_1.jpg")[0]
    times = dff.assign_times([real, unknown])
    assert times[unknown] == "1968:01:01 12:00:00"
    assert times[real] == "1968:01:01 12:01:00"


def test_undated_and_invalid_files_are_skipped():
    files = paths("IMG_1.jpg", "2023_02_29-x_1.jpg", "2000_02_03-x_1.jpg")
    assert list(dff.assign_times(files)) == [files[2]]


def test_overflow_clamps_to_235959_and_warns(caplog):
    files = paths(*[f"2000_02_03-s_{i:04d}.jpg" for i in range(721)])
    times = dff.assign_times(files)
    assert times[files[719]] == "2000:02:03 23:59:00"
    assert times[files[720]] == "2000:02:03 23:59:59"
    assert "23:59:59" in caplog.text


# ---- Verified write
def make_rich_jpeg(path: Path) -> Path:
    from PIL import ImageCms

    path.parent.mkdir(parents=True, exist_ok=True)
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    Image.effect_noise((32, 32), 80).convert("RGB").save(path, "JPEG", icc_profile=icc)
    run_exiftool(["-overwrite_original", "-Make=Canon", "-Model=EOS", "-GPSLatitude=48.1", "-GPSLatitudeRef=N",
                  "-XMP:Title=Title", "-IPTC:Keywords=kw", "-Comment=hello", "-DateTimeOriginal=2001:02:03 04:05:06",
                  str(path)])
    return path


def snap(path: Path) -> dict:
    return dff.snapshot_files([path], dff.require_exiftool())[path]


@needs_exiftool
def test_write_changes_only_the_date(tmp_path):
    p = make_rich_jpeg(tmp_path / "a.jpg")
    os.utime(p, (1_000_000_000, 1_000_000_000))
    before = snap(p)
    assert before["File:ImageDataHash"] and before["IFD0:Make"] == "Canon" and "XMP-dc:Title" in before
    assert dff.write_dates([(p, "1968:01:01 12:00:00")], dff.require_exiftool()) == {p: None}
    assert snap(p) == before
    assert dff.read_dates([p], dff.require_exiftool())[p] == "1968:01:01 12:00:00"
    assert abs(p.stat().st_mtime - 1_000_000_000) < 1
    assert sorted(x.name for x in tmp_path.iterdir()) == ["a.jpg"]


def test_snapshot_ignores_thumbnail_offset_but_not_its_length(tmp_path, monkeypatch):
    p = tmp_path / "a.jpg"
    row = {"SourceFile": str(p), "IFD1:ThumbnailOffset": 321, "IFD1:ThumbnailLength": 5000,
           "File:ImageDataHash": "x"}
    monkeypatch.setattr(dff, "run_exiftool", lambda *a, **kw: json.dumps([row]))
    tags = dff.snapshot_files([p], "exiftool")[p]
    assert "IFD1:ThumbnailOffset" not in tags
    assert tags["IFD1:ThumbnailLength"] == 5000 and tags["File:ImageDataHash"] == "x"


@needs_exiftool
def test_corrupting_write_is_reverted(tmp_path, monkeypatch, caplog):
    p = make_rich_jpeg(tmp_path / "a.jpg")
    original = p.read_bytes()
    real = dff.run_exiftool

    def evil(args, *a, **kw):
        if any("DateTimeOriginal=" in str(x) for x in args):
            args = ["-Make=Evil", *args]
        return real(args, *a, **kw)

    monkeypatch.setattr(dff, "run_exiftool", evil)
    result = dff.write_dates([(p, "1968:01:01 12:00:00")], dff.require_exiftool())
    assert isinstance(result[p], dff.MetadataChanged)
    assert p.read_bytes() == original
    assert sorted(x.name for x in tmp_path.iterdir()) == ["a.jpg"]
    assert "REVERTED" in caplog.text and "Make" in caplog.text


def test_snapshot_ignores_sony_hidden_data_offset_but_not_its_length(tmp_path, monkeypatch):
    p = tmp_path / "a.jpg"
    row = {"SourceFile": str(p), "Sony:HiddenDataOffset": 21138624, "Sony:HiddenDataLength": 53248,
           "File:ImageDataHash": "x"}
    monkeypatch.setattr(dff, "run_exiftool", lambda *a, **kw: json.dumps([row]))
    tags = dff.snapshot_files([p], "exiftool")[p]
    assert "Sony:HiddenDataOffset" not in tags
    assert tags["Sony:HiddenDataLength"] == 53248 and tags["File:ImageDataHash"] == "x"


@needs_exiftool
def test_stale_backup_fails_that_file_and_loses_nothing(tmp_path):
    stale_file, ok = make_rich_jpeg(tmp_path / "a.jpg"), make_rich_jpeg(tmp_path / "b.jpg")
    backup = tmp_path / "a.jpg_original"
    backup.write_bytes(b"precious")
    before = stale_file.read_bytes()
    result = dff.write_dates([(stale_file, "1968:01:01 12:00:00"), (ok, "1969:01:01 12:00:00")], dff.require_exiftool())
    assert isinstance(result[stale_file], Exception) and result[ok] is None
    assert backup.read_bytes() == b"precious" and stale_file.read_bytes() == before


@needs_exiftool
def test_file_without_exif_block(tmp_path):
    p = make_jpeg(tmp_path / "plain.jpg")
    before = snap(p)
    assert dff.write_dates([(p, "1968:01:01 12:00:00")], dff.require_exiftool()) == {p: None}
    after = snap(p)
    assert set(after) - set(before) <= dff.STRUCTURE_TAGS  # only the plumbing of the new EXIF block is added
    assert {k: v for k, v in after.items() if k in before} == before
    assert dff.read_dates([p], dff.require_exiftool())[p] == "1968:01:01 12:00:00"


@needs_exiftool
def test_non_ascii_name_uppercase_extension_with_backup(tmp_path):
    p = make_rich_jpeg(tmp_path / "Šťastná ľúbica.JPG")
    before = snap(p)
    assert dff.write_dates([(p, "1915:02:01 12:00:00")], dff.require_exiftool()) == {p: None}
    assert snap(p) == before
    assert [x.name for x in tmp_path.iterdir()] == ["Šťastná ľúbica.JPG"]


@needs_exiftool
def test_read_only_file_fails_alone(tmp_path):
    ro, ok = make_rich_jpeg(tmp_path / "ro.jpg"), make_rich_jpeg(tmp_path / "ok.jpg")
    os.chmod(ro, 0o444)
    try:
        # the directory stays writable, so ExifTool may replace the file; accept either outcome but never damage
        before = snap(ro)
        result = dff.write_dates([(ro, "1968:01:01 12:00:00"), (ok, "1969:01:01 12:00:00")], dff.require_exiftool())
        assert result[ok] is None
        assert snap(ro) == before
        assert not (tmp_path / "ro.jpg_original").exists()
    finally:
        os.chmod(ro, 0o666)


# ---- Review fixes
@needs_exiftool
def test_xmp_copy_of_the_date_and_adobe_toolkit_are_left_alone(tmp_path):
    p = make_rich_jpeg(tmp_path / "a.jpg")
    run_exiftool(["-overwrite_original", "-XMP-exif:DateTimeOriginal=2001:02:03 04:05:06",
                  "-XMP-x:XMPToolkit=Adobe XMP Core 5.6-c140", str(p)])
    before = snap(p)
    assert before["XMP-x:XMPToolkit"].startswith("Adobe") and "XMP-exif:DateTimeOriginal" in before
    assert dff.write_dates([(p, "1968:01:01 12:00:00")], dff.require_exiftool()) == {p: None}
    assert snap(p) == before  # the XMP date and the toolkit tag are untouched
    assert dff.read_dates([p], dff.require_exiftool())[p] == "1968:01:01 12:00:00"


@needs_exiftool
def test_locked_backup_fails_that_file_only(tmp_path, monkeypatch, caplog):
    locked, ok = make_rich_jpeg(tmp_path / "a.jpg"), make_rich_jpeg(tmp_path / "b.jpg")
    monkeypatch.setattr(dff.time, "sleep", lambda s: None)
    real = Path.unlink

    def unlink(self, *a, **kw):
        if self.name == "a.jpg_original":
            raise PermissionError("locked")
        return real(self, *a, **kw)

    monkeypatch.setattr(Path, "unlink", unlink)
    monkeypatch.setattr(dff.os, "chmod", lambda *a, **kw: None)
    result = dff.write_dates([(locked, "1968:01:01 12:00:00"), (ok, "1969:01:01 12:00:00")], dff.require_exiftool())
    assert isinstance(result[locked], OSError) and "a.jpg_original" in str(result[locked])
    assert result[ok] is None
    assert (tmp_path / "a.jpg_original").exists()  # kept, never lost


@needs_exiftool
def test_camera_time_on_the_filename_date_is_kept(tmp_path, monkeypatch, caplog):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "root"
    phone = make_jpeg(root / "2026_05_30-09_11_50269.jpg", "2026:05:30 11:11:50")
    run_exiftool(["-overwrite_original", "-EXIF:SubSecTimeOriginal=269", "-EXIF:OffsetTimeOriginal=+02:00", str(phone)],
                 dff.require_exiftool())
    scan = make_jpeg(root / "2026_05_30-scan_1.jpg", "2026:05:30 11:11:50")  # no camera tags: replaced as before
    other_day = make_jpeg(root / "2026_05_31-09_00_00111.jpg", "2026:05:30 23:59:59")
    run_exiftool(["-overwrite_original", "-EXIF:SubSecTimeOriginal=111", str(other_day)], dff.require_exiftool())
    before = phone.read_bytes()
    with caplog.at_level("INFO", logger="dates_from_filenames"):
        assert dff.main(["--root", str(root)]) == 0
    got = dates(phone, scan, other_day)
    assert got[phone] == "2026:05:30 11:11:50" and phone.read_bytes() == before
    assert got[scan].startswith("2026:05:30 12:") and got[other_day].startswith("2026:05:31 12:")
    assert "kept camera time 2026:05:30 11:11:50" in caplog.text
    assert "kept camera time 1" in summary(caplog)


@pytest.fixture(autouse=True)
def _private_cache(tmp_path_factory, monkeypatch):
    monkeypatch.setattr(dff, "DEFAULT_CACHE", tmp_path_factory.mktemp("cache") / "dates.json")


@needs_exiftool
def test_second_run_reads_no_file_and_a_changed_file_is_read_again(tmp_path, monkeypatch, caplog):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "root"
    a = make_jpeg(root / "2000_02_03-a_1.jpg")
    b = make_jpeg(root / "2000_02_03-b_1.jpg")
    with caplog.at_level("INFO", logger="dates_from_filenames"):
        assert dff.main(["--root", str(root)]) == 0
    assert "0 from the cache, 2 read" in caplog.text
    caplog.clear()
    with caplog.at_level("INFO", logger="dates_from_filenames"):
        assert dff.main(["--root", str(root)]) == 0
    assert "2 from the cache, 0 read" in caplog.text
    # someone changes one file's date outside the script: it is read again and corrected
    run_exiftool(["-overwrite_original", "-EXIF:DateTimeOriginal=1999:01:01 01:01:01", str(b)], dff.require_exiftool())
    caplog.clear()
    with caplog.at_level("INFO", logger="dates_from_filenames"):
        assert dff.main(["--root", str(root)]) == 0
    assert "1 from the cache, 1 read" in caplog.text and dates(a, b)[b] == "2000:02:03 12:01:00"


@needs_exiftool
def test_no_cache_reads_every_file_and_saves_nothing(tmp_path, monkeypatch, caplog):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "root"
    make_jpeg(root / "2000_02_03-a_1.jpg")
    cache = tmp_path / "c.json"
    assert dff.main(["--root", str(root), "--no-cache", "--cache", str(cache)]) == 0
    caplog.clear()
    with caplog.at_level("INFO", logger="dates_from_filenames"):
        assert dff.main(["--root", str(root), "--no-cache", "--cache", str(cache)]) == 0
    assert "0 from the cache, 1 read" in caplog.text and not cache.exists()
