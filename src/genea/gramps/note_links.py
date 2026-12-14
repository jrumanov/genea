"""Write the URLs of Gramps note links into the exported GED.

A Gramps note keeps a link as plain text plus a `link` style range that holds the URL, and the GED export
drops the range. The Gramps XML export keeps it, so each linked label gets its URL after it in the GED text:
`0087.img` becomes `0087.img <https://...>`. Only the notes that carry links are rewritten; every other
record keeps the lines Gramps wrote.
"""

from __future__ import annotations

import gzip
import io
import re
import xml.etree.ElementTree as ET

_NOTE = re.compile(r"0 @(N[^@\s]*)@ NOTE(?: (.*))?$")
_FIRST, _REST = 67, 72  # GED text per line: the NOTE line also holds the tag, so it takes less


def _xml_links(xml: bytes) -> dict[str, tuple[str, list[tuple[int, int, str]]]]:
    """note id -> (text, link ranges) for every note that has at least one link."""
    try:
        xml = gzip.decompress(xml)
    except (OSError, EOFError):
        pass
    notes: dict[str, tuple[str, list[tuple[int, int, str]]]] = {}
    for _, el in ET.iterparse(io.BytesIO(xml), events=("end",)):
        if not el.tag.endswith("}note") and el.tag != "note":
            continue
        text = next((c.text or "" for c in el if c.tag.rsplit("}", 1)[-1] == "text"), "")
        links = []
        for st in el:
            if st.tag.rsplit("}", 1)[-1] == "style" and st.get("name") == "link" and st.get("value"):
                links += [(int(r.get("start")), int(r.get("end")), st.get("value")) for r in st]
        if links and el.get("id"):
            notes[el.get("id")] = (text, sorted(links))
        el.clear()
    return notes


def _wrap(note_id: str, text: str, eol: str) -> list[str]:
    out: list[str] = []
    for i, line in enumerate(text.split("\n")):
        first = _FIRST if i == 0 else _REST
        chunks = [line[:first]] + [line[j : j + _REST] for j in range(first, len(line), _REST)]
        for k, chunk in enumerate(chunks):
            chunk = chunk.replace("@", "@@")
            if i == 0 and k == 0:
                out.append(f"0 @{note_id}@ NOTE {chunk}")
            else:
                out.append(f"1 {'CONT' if k == 0 else 'CONC'} {chunk}")
    return out


def _with_urls(text: str, links: list[tuple[int, int, str]]) -> str:
    for _, end, url in reversed(links):
        text = f"{text[:end]} <{url}>{text[end:]}"
    return text


def link_notes(ged: bytes, xml: bytes) -> bytes:
    """The GED with each link's URL written after its label, for notes whose text still matches the XML."""
    try:
        raw = ged.decode("utf-8")
    except UnicodeDecodeError:
        return ged
    try:
        linked = _xml_links(xml)
    except ET.ParseError:  # an unreadable XML export must not stop the snapshot; the GED stays as Gramps wrote it
        return ged
    if not linked:
        return ged
    eol = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.split(eol)
    out: list[str] = []
    i = 0
    while i < len(lines):
        m = _NOTE.match(lines[i])
        j = i + 1
        while m and j < len(lines) and lines[j].startswith(("1 CONC", "1 CONT")):
            j += 1
        if m and m.group(1) in linked:
            text = (m.group(2) or "").replace("@@", "@")
            for line in lines[i + 1 : j]:
                body = line[7:].replace("@@", "@")
                text += body if line.startswith("1 CONC") else "\n" + body
            xml_text, links = linked[m.group(1)]
            if text.replace("\r\n", "\n") == xml_text.replace("\r\n", "\n"):
                out += _wrap(m.group(1), _with_urls(xml_text.replace("\r\n", "\n"), links), eol)
                i = j
                continue
        out.append(lines[i])
        i += 1
    return eol.join(out).encode("utf-8")
