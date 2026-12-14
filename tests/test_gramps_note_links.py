import gzip

from genea.gramps.note_links import link_notes

IMG = "https://i.x/1"
TRS = "https://p.x/2"


def xml(*notes: str, gz: bool = False) -> bytes:
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<database xmlns="http://gramps-project.org/xml/1.7.1/"><notes>'
        + "".join(notes)
        + "</notes></database>"
    ).encode()
    return gzip.compress(body) if gz else body


def note(nid: str, text: str, *links: tuple[int, int, str]) -> str:
    styles = "".join(f'<style name="link" value="{u}"><range start="{s}" end="{e}"/></style>' for s, e, u in links)
    return f'<note handle="_{nid}" id="{nid}" type="Research"><text>{text}</text>{styles}</note>'


def ged(*records: str, eol: str = "\r\n") -> bytes:
    return (eol.join(["0 HEAD", "1 SOUR Gramps", *records, "0 TRLR"]) + eol).encode()


def test_link_url_follows_its_label():
    text = "Birth. [0087.img, 0087.trs]"
    start = text.index("0087.img")
    x = xml(note("N1", text, (start, start + 8, IMG), (start + 10, start + 18, TRS)))
    g = ged("0 @N1@ NOTE Birth. [0087.img, 0087.trs]")
    out = link_notes(g, x).decode()
    assert f"0 @N1@ NOTE Birth. [0087.img <{IMG}>, 0087.trs <{TRS}>]" in out
    assert out.startswith("0 HEAD\r\n") and out.endswith("0 TRLR\r\n")


def test_gzipped_xml_is_read():
    x = xml(note("N1", "see x", (4, 5, IMG)), gz=True)
    assert f"see x <{IMG}>" in link_notes(ged("0 @N1@ NOTE see x"), x).decode()


def test_notes_without_links_and_other_records_are_untouched():
    g = ged("0 @N1@ NOTE plain", "0 @I1@ INDI", "1 NAME Anna", "1 NOTE @N1@")
    assert link_notes(g, xml(note("N1", "plain"))) == g


def test_long_note_is_wrapped_with_conc_and_cont_and_reads_back():
    text = "A" * 100 + "\nsecond " + "B" * 90 + " link"
    s = text.index("link")
    x = xml(note("N1", text, (s, s + 4, IMG)))
    g = ged("0 @N1@ NOTE " + "A" * 67, "1 CONC " + "A" * 33, "1 CONT second " + "B" * 58, "1 CONC " + "B" * 32 + " link")
    out = link_notes(g, x).decode()
    lines = out.split("\r\n")
    start = lines.index(next(line for line in lines if line.startswith("0 @N1@ NOTE")))
    got, i = lines[start].split(" NOTE ", 1)[1], start + 1
    while lines[i].startswith(("1 CONC", "1 CONT")):
        got += lines[i][7:] if lines[i].startswith("1 CONC") else "\n" + lines[i][7:]
        assert len(lines[i]) - 7 <= 72
        i += 1
    assert got == text[: s + 4] + f" <{IMG}>"
    assert lines[i] == "0 TRLR"


def test_at_sign_is_escaped_in_the_url():
    x = xml(note("N1", "x", (0, 1, "https://h/a@b")))
    assert "x <https://h/a@@b>" in link_notes(ged("0 @N1@ NOTE x"), x).decode()


def test_note_whose_text_differs_from_the_xml_is_left_alone():
    g = ged("0 @N1@ NOTE edited since")
    assert link_notes(g, xml(note("N1", "original text", (0, 8, IMG)))) == g


def test_lf_line_endings_are_kept():
    x = xml(note("N1", "ab", (0, 2, IMG)))
    out = link_notes(ged("0 @N1@ NOTE ab", eol="\n"), x)
    assert b"\r" not in out and f"ab <{IMG}>".encode() in out


def test_second_run_changes_nothing_more_than_the_first():
    x = xml(note("N1", "ab", (0, 2, IMG)))
    once = link_notes(ged("0 @N1@ NOTE ab"), x)
    assert link_notes(ged("0 @N1@ NOTE ab"), x) == once
