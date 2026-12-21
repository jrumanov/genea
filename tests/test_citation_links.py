from genea.config import Settings
from genea.links import CitationLinks, page_key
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
    assert page == (f"{MD} · perlite: https://perlite.ts.net/Deni/03-documents/1870/1870_02_06~novak_d039"
                    " · immich: https://immich.ts.net/photos/abc-123")
    assert seen == ["/mnt/photos/Deni/03 documents/1870/1870_02_06-novak_d039.jpg"]


def test_image_without_markdown_gets_immich_only(tmp_path):
    kb = make_kb(tmp_path, "Deni/03 documents/x.jpg")
    page = CitationLinks(settings(), kb, lookup=lambda p: "id1").page(SourceRef(file="Deni/03 documents/x.jpg"))
    assert page == "Deni/03 documents/x.jpg · immich: https://immich.ts.net/photos/id1"


def test_unknown_asset_keeps_the_perlite_link(tmp_path):
    kb = make_kb(tmp_path, MD, MD[:-3] + ".jpg")
    page = CitationLinks(settings(), kb, lookup=lambda p: None).page(SourceRef(file=MD))
    assert page.startswith(MD + " · perlite: ") and "immich" not in page


def test_immich_failure_never_breaks_the_citation(tmp_path):
    kb = make_kb(tmp_path, MD, MD[:-3] + ".jpg")

    def boom(path):
        raise OSError("down")

    page = CitationLinks(settings(), kb, lookup=boom).page(SourceRef(file=MD))
    assert page.startswith(MD + " · perlite: ") and "immich" not in page


def test_tree_lines_and_missing_files_stay_plain(tmp_path):
    kb = make_kb(tmp_path)
    links = CitationLinks(settings(), kb, lookup=lambda p: "id")
    assert links.page(SourceRef(file="tree.ged", line=12)) == "tree.ged:L12"
    assert links.page(SourceRef(file="gone.md")) == "gone.md"


def test_without_configured_urls_the_page_is_the_plain_citation(tmp_path):
    kb = make_kb(tmp_path, MD, MD[:-3] + ".jpg")
    plain = CitationLinks(Settings(), kb, lookup=lambda p: "id")
    assert plain.page(SourceRef(file=MD)) == MD


def test_page_key_ignores_the_link_parts():
    assert page_key("a/b.md · perlite: https://p · immich: https://i") == "a/b.md"
    assert page_key("a/b.md") == "a/b.md"
