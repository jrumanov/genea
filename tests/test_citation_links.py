from genea.config import Settings
from genea.links import CitationLinks, same_citation
from genea.tools.models import SourceRef

MD = "Deni/03 documents/1870/1870_02_06-novak_d039.md"


def make_kb(tmp_path, *names):
    for n in names:
        f = tmp_path / n
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x")
    return tmp_path


def settings(**kw):
    base = dict(immich_url="http://pi:2283", immich_url_remote="https://immich.ts.net",
                perlite_url_remote="https://perlite.ts.net", immich_key_file="key", immich_path_prefix="/mnt/photos")
    return Settings(**{**base, **kw})


def test_markdown_citation_names_path_perlite_and_immich(tmp_path):
    kb = make_kb(tmp_path, MD, MD[:-3] + ".jpg")
    seen = []
    links = CitationLinks(settings(), kb, lookup=lambda p: seen.append(p) or "abc-123")
    page = links.page(SourceRef(file=MD))
    assert page == ("immich: https://immich.ts.net/photos/abc-123\n"
                    "perlite: https://perlite.ts.net/Deni/03-documents/1870/1870_02_06~novak_d039")
    assert seen == ["/mnt/photos/Deni/03 documents/1870/1870_02_06-novak_d039.jpg"]


def test_every_scanned_side_gets_its_own_immich_link_before_perlite(tmp_path):
    stem = "Deni/03 documents/1930/1930_12_02-Betliar_2"
    kb = make_kb(tmp_path, stem + ".md", stem + "_a1.jpg", stem + "_a2.jpg")
    page = CitationLinks(settings(), kb, lookup=lambda p: "id-" + p[-6:-4]).page(SourceRef(file=stem + ".md"))
    assert page == ("immich a1: https://immich.ts.net/photos/id-a1\n"
                    "immich a2: https://immich.ts.net/photos/id-a2\n"
                    "perlite: https://perlite.ts.net/Deni/03-documents/1930/1930_12_02~Betliar_2")


def test_sides_named_without_an_underscore_are_found_too(tmp_path):
    stem = "Deni/03 documents/1930/1930_12_20-novak_d003"
    kb = make_kb(tmp_path, stem + ".md", stem + "a1.jpg", stem + "a2.jpg", stem + "b1.jpg")
    seen = []
    CitationLinks(settings(), kb, lookup=lambda p: seen.append(p[-6:]) or "x").page(SourceRef(file=stem + ".md"))
    assert seen == ["a1.jpg", "a2.jpg"]


def test_a_side_missing_in_immich_is_left_out(tmp_path):
    stem = "Deni/03 documents/x"
    kb = make_kb(tmp_path, stem + ".md", stem + "_a1.jpg", stem + "_a2.jpg")
    page = CitationLinks(settings(), kb, lookup=lambda p: "id2" if p.endswith("a2.jpg") else None).page(
        SourceRef(file=stem + ".md"))
    assert page.splitlines()[0] == "immich a2: https://immich.ts.net/photos/id2" and "a1" not in page


def test_image_without_markdown_gets_immich_only(tmp_path):
    kb = make_kb(tmp_path, "Deni/03 documents/x.jpg")
    page = CitationLinks(settings(), kb, lookup=lambda p: "id1").page(SourceRef(file="Deni/03 documents/x.jpg"))
    assert page == "immich: https://immich.ts.net/photos/id1"


def test_unknown_asset_keeps_the_perlite_link(tmp_path):
    kb = make_kb(tmp_path, MD, MD[:-3] + ".jpg")
    page = CitationLinks(settings(), kb, lookup=lambda p: None).page(SourceRef(file=MD))
    assert page.startswith("perlite: ") and "immich" not in page and MD not in page


def test_immich_failure_never_breaks_the_citation(tmp_path):
    kb = make_kb(tmp_path, MD, MD[:-3] + ".jpg")

    def boom(path):
        raise OSError("down")

    page = CitationLinks(settings(), kb, lookup=boom).page(SourceRef(file=MD))
    assert page.startswith("perlite: ") and "immich" not in page and MD not in page


def test_tree_lines_and_missing_files_stay_plain(tmp_path):
    kb = make_kb(tmp_path)
    links = CitationLinks(settings(), kb, lookup=lambda p: "id")
    assert links.page(SourceRef(file="tree.ged", line=12)) == "tree.ged:L12"
    assert links.page(SourceRef(file="gone.md")) == "gone.md"


def test_without_configured_urls_the_page_is_the_plain_citation(tmp_path):
    kb = make_kb(tmp_path, MD, MD[:-3] + ".jpg")
    plain = CitationLinks(Settings(), kb, lookup=lambda p: "id")
    assert plain.page(SourceRef(file=MD)) == MD


def test_same_citation_matches_plain_path_either_link_or_identical_page():
    new = "immich: https://i/1\nperlite: https://p/a"
    assert same_citation("a/b.md", "a/b.md", new)
    assert same_citation(new, "a/b.md", new)
    assert same_citation("a/b.md · perlite: https://p/a · immich: https://i/1", "a/b.md", new)  # earlier format
    assert same_citation("immich: https://i/1\nperlite: https://p/a", "a/b.md", "perlite: https://p/a")
    assert same_citation("perlite: https://p/a", "a/b.md", new)
    assert not same_citation("other.md", "a/b.md", new)
    assert not same_citation("perlite: https://p/z", "a/b.md", "perlite: https://p/a")
