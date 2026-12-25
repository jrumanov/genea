from pathlib import Path
import pytest
from genea.config import Settings
from genea.links import Cite, CitationLinks, same_citation
from genea.tools.models import SourceRef

MD = "Deni/03 documents/1870/1870_02_06-novak_d039.md"
TITLE = "Krstný list 1870"


def make_kb(tmp_path, *names, md_text=f"# {TITLE}\n\nbody\n"):
    for n in names:
        f = tmp_path / n
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(md_text.encode("utf-8") if n.endswith(".md") else b"x")
    return tmp_path


def settings(**kw):
    base = dict(immich_url="http://pi:2283", immich_url_remote="https://immich.ts.net",
                perlite_url_remote="https://perlite.ts.net", immich_key_file="key", immich_path_prefix="/mnt/photos")
    return Settings(**{**base, **kw})


def test_markdown_citation_has_the_title_as_page_and_the_links_as_note(tmp_path):
    kb = make_kb(tmp_path, MD, MD[:-3] + ".jpg")
    seen = []
    links = CitationLinks(settings(), kb, lookup=lambda p: seen.append(p) or "abc-123")
    assert links.cite(SourceRef(file=MD)) == Cite(
        TITLE, "immich: https://immich.ts.net/photos/abc-123\n"
               "perlite: https://perlite.ts.net/Deni/03-documents/1870/1870_02_06~novak_d039")
    assert seen == ["/mnt/photos/Deni/03 documents/1870/1870_02_06-novak_d039.jpg"]


def test_title_is_the_first_line_when_there_is_no_heading(tmp_path):
    kb = make_kb(tmp_path, MD, md_text="Litterae Baptismales (extract)\n\nReview status: x\n")
    assert CitationLinks(settings(), kb, lookup=lambda p: None).cite(SourceRef(file=MD)).page == \
        "Litterae Baptismales (extract)"


@pytest.mark.parametrize("head", ["Review status: NOT REVIEWED (machine)\n\nDoc type: death certificate\n"
                                  "People: I0019 (other)\n\n| a | b |\n"])
def test_title_skips_the_metadata_lines_and_falls_back_to_the_file_name(tmp_path, head):
    kb = make_kb(tmp_path, MD, md_text=head)
    assert CitationLinks(settings(), kb, lookup=lambda p: None).cite(SourceRef(file=MD)).page == \
        "1870_02_06-novak_d039"


def test_every_scanned_side_gets_its_own_immich_line_before_perlite(tmp_path):
    stem = "Deni/03 documents/1930/1930_12_02-Betliar_2"
    kb = make_kb(tmp_path, stem + ".md", stem + "_a1.jpg", stem + "_a2.jpg")
    cite = CitationLinks(settings(), kb, lookup=lambda p: "id-" + p[-6:-4]).cite(SourceRef(file=stem + ".md"))
    assert cite.note == ("immich a1: https://immich.ts.net/photos/id-a1\n"
                         "immich a2: https://immich.ts.net/photos/id-a2\n"
                         "perlite: https://perlite.ts.net/Deni/03-documents/1930/1930_12_02~Betliar_2")


def test_sides_named_without_an_underscore_are_found_too(tmp_path):
    stem = "Deni/03 documents/1930/1930_12_20-novak_d003"
    kb = make_kb(tmp_path, stem + ".md", stem + "a1.jpg", stem + "a2.jpg", stem + "b1.jpg")
    seen = []
    CitationLinks(settings(), kb, lookup=lambda p: seen.append(p[-6:]) or "x").cite(SourceRef(file=stem + ".md"))
    assert seen == ["a1.jpg", "a2.jpg", "b1.jpg"]


def test_sides_named_with_a_hyphen_are_found_too(tmp_path):
    stem = "Deni/03 documents/1940/1940_12_18-Haritzove_Taichy-scitaci_harok"
    kb = make_kb(tmp_path, stem + ".md", stem + "-a1.jpg", stem + "-a2.jpg")
    seen = []
    cite = CitationLinks(settings(), kb, lookup=lambda p: seen.append(p[-6:]) or "x").cite(SourceRef(file=stem + ".md"))
    assert seen == ["a1.jpg", "a2.jpg"]
    assert cite.note.splitlines()[:2] == ["immich a1: https://immich.ts.net/photos/x",
                                          "immich a2: https://immich.ts.net/photos/x"]


def test_a_side_missing_in_immich_is_left_out(tmp_path):
    stem = "Deni/03 documents/x"
    kb = make_kb(tmp_path, stem + ".md", stem + "_a1.jpg", stem + "_a2.jpg")
    cite = CitationLinks(settings(), kb, lookup=lambda p: "id2" if p.endswith("a2.jpg") else None).cite(
        SourceRef(file=stem + ".md"))
    assert cite.note.splitlines()[0] == "immich a2: https://immich.ts.net/photos/id2" and "a1" not in cite.note


def test_image_without_markdown_has_immich_note_and_its_path_as_page(tmp_path):
    kb = make_kb(tmp_path, "Deni/03 documents/x.jpg")
    cite = CitationLinks(settings(), kb, lookup=lambda p: "id1").cite(SourceRef(file="Deni/03 documents/x.jpg"))
    assert cite == Cite("Deni/03 documents/x.jpg", "immich: https://immich.ts.net/photos/id1")


def test_unknown_asset_keeps_the_perlite_link(tmp_path):
    kb = make_kb(tmp_path, MD, MD[:-3] + ".jpg")
    cite = CitationLinks(settings(), kb, lookup=lambda p: None).cite(SourceRef(file=MD))
    assert cite.page == TITLE and cite.note.startswith("perlite: ") and "immich" not in cite.note


def test_immich_failure_never_breaks_the_citation(tmp_path):
    kb = make_kb(tmp_path, MD, MD[:-3] + ".jpg")

    def boom(path):
        raise OSError("down")

    cite = CitationLinks(settings(), kb, lookup=boom).cite(SourceRef(file=MD))
    assert cite.page == TITLE and cite.note.startswith("perlite: ") and "immich" not in cite.note


def test_tree_lines_and_missing_files_stay_plain(tmp_path):
    kb = make_kb(tmp_path)
    links = CitationLinks(settings(), kb, lookup=lambda p: "id")
    assert links.cite(SourceRef(file="tree.ged", line=12)) == Cite("tree.ged:L12", None)
    assert links.cite(SourceRef(file="gone.md")) == Cite("gone.md", None)


def test_without_configured_urls_the_citation_is_the_plain_path(tmp_path):
    kb = make_kb(tmp_path, MD, MD[:-3] + ".jpg")
    assert CitationLinks(Settings(), kb, lookup=lambda p: "id").cite(SourceRef(file=MD)) == Cite(MD, None)


NEW = Cite("Krstný list", "immich: https://i/1\nperlite: https://p/a")


def test_same_citation_by_links_in_the_note_or_an_earlier_page():
    assert same_citation("Krstný list", ["immich: https://i/1\nperlite: https://p/a"], "a/b.md", NEW)
    assert same_citation("a/b.md", [], "a/b.md", NEW)  # path only, written before links existed
    assert same_citation("a/b.md · perlite: https://p/a · immich: https://i/1", [], "a/b.md", NEW)  # links in the page
    assert same_citation("x", ["perlite: https://p/a"], "a/b.md", NEW)
    assert not same_citation("Krstný list", ["perlite: https://p/z"], "a/b.md", NEW)  # same title, another document
    assert not same_citation("other.md", [], "a/b.md", NEW)


def test_same_citation_without_links_compares_the_page():
    plain = Cite("a/b.md", None)
    assert same_citation("a/b.md", [], "a/b.md", plain)
    assert not same_citation("c.md", [], "a/b.md", plain)


class _Reply:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        import json
        return json.dumps(self.payload).encode()


def _http(monkeypatch, behaviour):
    """Replace urlopen: behaviour(url) returns a payload or raises."""
    import urllib.request
    seen = []

    def fake_urlopen(req, timeout=None):
        seen.append(req.full_url)
        return _Reply(behaviour(req.full_url))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return seen


def _key(tmp_path):
    key = tmp_path / "key"
    key.write_text("secret\n")
    return str(key)


def test_lookup_falls_back_to_the_remote_address(tmp_path, monkeypatch):
    import urllib.error

    def reply(url):
        if url.startswith("http://pi"):
            raise urllib.error.URLError("getaddrinfo failed")
        return {"assets": {"items": [{"id": "remote-id"}]}}

    seen = _http(monkeypatch, reply)
    kb = make_kb(tmp_path, MD, MD[:-3] + ".jpg")
    cite = CitationLinks(settings(immich_key_file=_key(tmp_path)), kb).cite(SourceRef(file=MD))
    assert cite.note.splitlines()[0] == "immich: https://immich.ts.net/photos/remote-id"
    assert seen == ["http://pi:2283/api/search/metadata", "https://immich.ts.net/api/search/metadata"]


def test_unreachable_immich_is_reported_not_silent(tmp_path, monkeypatch):
    import urllib.error

    def down(url):
        raise urllib.error.URLError("getaddrinfo failed")

    _http(monkeypatch, down)
    kb = make_kb(tmp_path, MD, MD[:-3] + ".jpg")
    links = CitationLinks(settings(immich_key_file=_key(tmp_path)), kb)
    assert "immich" not in links.cite(SourceRef(file=MD)).note
    [warning] = links.warnings()
    assert "could not be reached" in warning and "1870_02_06-novak_d039" in warning


def test_a_document_not_in_immich_yet_is_reported(tmp_path):
    kb = make_kb(tmp_path, MD, MD[:-3] + ".jpg")
    links = CitationLinks(settings(), kb, lookup=lambda p: None)
    links.cite(SourceRef(file=MD))
    [warning] = links.warnings()
    assert "Not in Immich" in warning and "1870_02_06-novak_d039" in warning


from genea.links import PageImagesError, page_images


def _folder(tmp_path, files, md_text="# T\n"):
    for n in files:
        (tmp_path / n).write_text(md_text if n.endswith(".md") else "")


@pytest.mark.parametrize("files, expected", [
    (["d.md", "d.jpg", "d_1.jpg"], [("", "d.jpg")]),
    (["d.md", "d_1.jpg", "d_2.jpg", "d_10.jpg"], [(" 1", "d_1.jpg"), (" 2", "d_2.jpg"), (" 10", "d_10.jpg")]),
    (["d.md", "da.jpg", "db.JPG"], [(" a", "da.jpg"), (" b", "db.JPG")]),
    (["d.md", "d-a1.tif", "d-a2.tif"], [(" a1", "d-a1.tif"), (" a2", "d-a2.tif")]),
    (["d.md", "d 1.png"], [("", "d 1.png")]),
    (["d.md", "d_1.jpg", "d_2.jpg", "d2.md"], [(" 1", "d_1.jpg"), (" 2", "d_2.jpg")]),
])
def test_page_images(tmp_path, files, expected):
    _folder(tmp_path, files)
    got = page_images(tmp_path, Path("d.md"))
    assert [(lab, p.name) for lab, p in got.images] == expected
    assert got.warnings == []


def test_headings_name_the_pages(tmp_path):
    _folder(tmp_path, ["d.md", "d-000.jpg", "d-001.jpg"],
            "# T\n### Page 000 (envelope front)\n### Page 001 (letter p.1)\n")
    got = page_images(tmp_path, Path("d.md"))
    assert [(lab, p.name) for lab, p in got.images] == [(" 000", "d-000.jpg"), (" 001", "d-001.jpg")]


def test_heading_token_overlaps_stem(tmp_path):
    _folder(tmp_path, ["d_1050a.md", "d_1050a1.jpg", "d_1050a2.jpg"], "# T\n### Page a1\n### Page a2\n")
    got = page_images(tmp_path, Path("d_1050a.md"))
    assert [(lab, p.name) for lab, p in got.images] == [(" a1", "d_1050a1.jpg"), (" a2", "d_1050a2.jpg")]


def test_heading_without_image_warns(tmp_path):
    _folder(tmp_path, ["d.md", "d-000.jpg", "d-001.jpg"], "### Page 000\n### Page 001\n### Page 002\n")
    got = page_images(tmp_path, Path("d.md"))
    assert [p.name for _, p in got.images] == ["d-000.jpg", "d-001.jpg"]
    assert len(got.warnings) == 1 and "002" in got.warnings[0]


def test_page_image_without_heading_warns(tmp_path):
    _folder(tmp_path, ["d.md", "d-000.jpg", "d-001.jpg"], "### Page 000\n")
    got = page_images(tmp_path, Path("d.md"))
    assert [p.name for _, p in got.images] == ["d-000.jpg"]
    assert len(got.warnings) == 1 and "d-001.jpg" in got.warnings[0]


def test_other_documents_stem_is_not_a_page(tmp_path):
    _folder(tmp_path, ["d.md", "db.md", "db.jpg"])
    assert page_images(tmp_path, Path("d.md")).images == []


def test_mixed_token_families_raise(tmp_path):
    _folder(tmp_path, ["d.md", "d_1.jpg", "d_a.jpg"])
    with pytest.raises(PageImagesError):
        page_images(tmp_path, Path("d.md"))


def test_heading_mode_falls_back_to_the_exact_stem_image(tmp_path):
    _folder(tmp_path, ["d.md", "d.jpg"], "### Page 1\n")
    got = page_images(tmp_path, Path("d.md"))
    assert [(lab, p.name) for lab, p in got.images] == [("", "d.jpg")]


def test_cite_reports_page_warnings_and_mixed_families(tmp_path):
    _folder(tmp_path, ["d.md", "d-000.jpg", "d-001.jpg"], "### Page 000\n")
    links = CitationLinks(settings(), tmp_path, lookup=lambda p: "x")
    links.cite(SourceRef(file="d.md"))
    assert any("d-001.jpg" in w for w in links.warnings())
    _folder(tmp_path, ["e.md", "e_1.jpg", "e_a.jpg"])
    links.cite(SourceRef(file="e.md"))
    assert any("e.md" in w and "different" in w for w in links.warnings())
