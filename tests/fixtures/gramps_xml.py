"""Test-only: FakeGramps-style objects (kind -> handle -> dict) written as a Gramps XML export."""

from __future__ import annotations

import gzip
from xml.sax.saxutils import quoteattr

_MODIFIER = {1: "before", 2: "after", 3: "about"}
_QUALITY = {1: "estimated", 2: "calculated"}


def _iso(day, month, year) -> str:
    return f"{year:04d}" + (f"-{month:02d}" if month else "") + (f"-{day:02d}" if month and day else "")


def _date(d: dict | None) -> str:
    if not d:
        return ""
    if d.get("modifier") == 6:
        return f"<datestr val={quoteattr(d.get('text', ''))}/>"
    dv = d.get("dateval") or []
    if not dv or not dv[2]:
        return ""
    extra = ""
    if d.get("quality") in _QUALITY:
        extra += f' quality="{_QUALITY[d["quality"]]}"'
    if d.get("calendar") == 1:
        extra += ' cformat="Julian"'
    if d.get("modifier") in (4, 5):
        tag = "daterange" if d["modifier"] == 4 else "datespan"
        return f'<{tag} start="{_iso(*dv[:3])}" stop="{_iso(*dv[4:7])}"{extra}/>'
    if d.get("modifier") in _MODIFIER:
        extra = f' type="{_MODIFIER[d["modifier"]]}"' + extra
    return f'<dateval val="{_iso(*dv[:3])}"{extra}/>'


def _type(value) -> str:
    return value.get("string", "") if isinstance(value, dict) else str(value or "")


def _open(tag: str, obj: dict, extra: str = "") -> str:
    return (f'<{tag} handle="_{obj["handle"]}" change="{int(obj.get("change") or 0)}" '
            f'id={quoteattr(obj.get("gramps_id", ""))}{extra}>')


def _refs(tag: str, handles) -> list[str]:
    return [f'<{tag} hlink="_{h}"/>' for h in handles or []]


def to_gramps_xml(objects: dict[str, dict[str, dict]], gz: bool = True) -> bytes:
    out = ['<?xml version="1.0" encoding="UTF-8"?>', '<database xmlns="http://gramps-project.org/xml/1.7.2/">',
           '<header><created date="2026-12-28" version="6.0.8"/></header>', "<events>"]
    for ev in objects.get("events", {}).values():
        out += [_open("event", ev), f"<type>{_type(ev.get('type'))}</type>", _date(ev.get("date"))]
        if ev.get("place"):
            out.append(f'<place hlink="_{ev["place"]}"/>')
        out += _refs("citationref", ev.get("citation_list")) + ["</event>"]
    out.append("</events><people>")
    for p in objects.get("people", {}).values():
        prof = p.get("profile") or {}
        out += [_open("person", p), f"<name type=\"Birth Name\"><first>{prof.get('name_given', '')}</first>"
                f"<surname>{prof.get('name_surname', '')}</surname></name>"]
        out += [f'<eventref hlink="_{r["ref"]}" role="{r.get("role", "Primary")}"/>'
                for r in p.get("event_ref_list") or []]
        out += _refs("childof", p.get("parent_family_list")) + _refs("parentin", p.get("family_list"))
        out += _refs("noteref", p.get("note_list")) + ["</person>"]
    out.append("</people><families>")
    for f in objects.get("families", {}).values():
        out += [_open("family", f)]
        out += [f'<eventref hlink="_{r["ref"]}" role="{r.get("role", "Family")}"/>'
                for r in f.get("event_ref_list") or []]
        out.append("</family>")
    out.append("</families><citations>")
    for c in objects.get("citations", {}).values():
        out += [_open("citation", c), f"<page>{c.get('page', '')}</page>"]
        out += _refs("noteref", c.get("note_list"))
        if c.get("source_handle"):
            out.append(f'<sourceref hlink="_{c["source_handle"]}"/>')
        out.append("</citation>")
    out.append("</citations><sources>")
    for s in objects.get("sources", {}).values():
        out += [_open("source", s), f"<stitle>{s.get('title', '')}</stitle>", "</source>"]
    out.append("</sources><places>")
    for pl in objects.get("places", {}).values():
        name = (pl.get("name") or {}).get("value") or (pl.get("profile") or {}).get("name") or pl.get("title", "")
        out += [_open("placeobj", pl, ' type="Unknown"'), f"<ptitle>{pl.get('title', '')}</ptitle>",
                f"<pname value={quoteattr(name)}/>"]
        out += _refs("placeref", pl.get("enclosed_by")) + ["</placeobj>"]
    out.append("</places><notes>")
    for n in objects.get("notes", {}).values():
        text = (n.get("text") or {}).get("string", "")
        out += [_open("note", n, ' type="General"'),
                f"<text>{text.replace('&', '&amp;').replace('<', '&lt;')}</text>", "</note>"]
    out.append("</notes></database>")
    data = "\n".join(x for x in out if x).encode("utf-8")
    return gzip.compress(data) if gz else data
