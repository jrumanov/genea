"""The tree repo's Gramps XML export (`<tree>.gramps` next to `<tree>.ged`) read like Gramps Web.

`LocalTree` answers the three read calls `analysis collect` makes (`get`, `find_by_gramps_id`, `list_all`) with dicts
shaped like Gramps Web API objects, holding only the keys collect reads. Handles and `change` stamps are the real ones,
so they equal Gramps Web's whenever the repo's main matches it.
"""

from __future__ import annotations

import copy
import gzip
import re
import xml.etree.ElementTree as ET
from typing import TYPE_CHECKING, Protocol

from genea.gramps.client import GrampsError
from genea.tools.base import ToolError

if TYPE_CHECKING:
    from genea.kb import KnowledgeBase


class TreeReader(Protocol):
    def get(self, kind: str, handle: str, profile: bool = False) -> tuple[dict, str]: ...

    def find_by_gramps_id(self, kind: str, gramps_id: str) -> dict | None: ...

    def list_all(self, kind: str, keys: str) -> list[dict]: ...


_ISO = re.compile(r"^(-?\d{1,4})(?:-(\d{1,2}))?(?:-(\d{1,2}))?$")
_MODIFIERS = {"before": 1, "after": 2, "about": 3}
_QUALITIES = {"estimated": 1, "calculated": 2}
_MOD_WORDS = {1: "before", 2: "after", 3: "about"}
_QUAL_WORDS = {1: "estimated", 2: "calculated"}


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _kids(el: ET.Element, name: str) -> list[ET.Element]:
    return [c for c in el if _local(c.tag) == name]


def _kid(el: ET.Element, name: str) -> ET.Element | None:
    found = _kids(el, name)
    return found[0] if found else None


def _handle(value: str | None) -> str:
    """Gramps XML writes every handle with one leading underscore."""
    value = value or ""
    return value[1:] if value.startswith("_") else value


def _hlinks(el: ET.Element, name: str) -> list[str]:
    return [_handle(c.get("hlink")) for c in _kids(el, name)]


def _text(el: ET.Element | None) -> str:
    return "".join(el.itertext()) if el is not None else ""


def _parts(value: str | None) -> list:
    m = _ISO.match((value or "").strip())
    if not m:
        return [0, 0, 0, False]
    year, month, day = (int(x) if x else 0 for x in m.groups())
    return [day, month, year, False]


def _date(el: ET.Element) -> dict | None:
    """A Gramps date dict from the event's dateval / daterange / datespan / datestr element."""
    for child in el:
        name = _local(child.tag)
        if name not in ("dateval", "daterange", "datespan", "datestr"):
            continue
        quality = _QUALITIES.get(child.get("quality", ""), 0)
        calendar = 1 if (child.get("cformat") or "").lower() == "julian" else 0
        if name == "datestr":
            return {"dateval": [0, 0, 0, False], "modifier": 6, "quality": 0, "calendar": 0,
                    "text": child.get("val", "")}
        if name == "dateval":
            return {"dateval": _parts(child.get("val")), "modifier": _MODIFIERS.get(child.get("type", ""), 0),
                    "quality": quality, "calendar": calendar, "text": ""}
        return {"dateval": _parts(child.get("start")) + _parts(child.get("stop")),
                "modifier": 4 if name == "daterange" else 5, "quality": quality, "calendar": calendar, "text": ""}
    return None


def _iso(dv: list) -> str:
    day, month, year = dv[:3]
    return f"{year:04d}" + (f"-{month:02d}" if month else "") + (f"-{day:02d}" if month and day else "")


def display_date(d: dict | None) -> str:
    """The date as Gramps Web's profile shows it with the default (ISO) format, e.g. "about 1881-09"."""
    if not d:
        return ""
    if d.get("modifier") == 6:
        return d.get("text", "")
    dv = d.get("dateval") or []
    if len(dv) < 3 or not dv[2]:
        return ""
    if d.get("modifier") in (4, 5) and len(dv) >= 7:
        words = ("between", "and") if d["modifier"] == 4 else ("from", "to")
        text = f"{words[0]} {_iso(dv)} {words[1]} {_iso(dv[4:7])}"
    else:
        text = _iso(dv)
        if d.get("modifier") in _MOD_WORDS:
            text = f"{_MOD_WORDS[d['modifier']]} {text}"
    if d.get("quality") in _QUAL_WORDS:
        text = f"{_QUAL_WORDS[d['quality']]} {text}"
    if d.get("calendar") == 1:
        text += " (Julian)"
    return text


def _base(el: ET.Element) -> dict:
    return {"handle": _handle(el.get("handle")), "gramps_id": el.get("id", ""), "change": int(el.get("change") or 0)}


_SECTIONS = {"events": "event", "people": "person", "families": "family", "places": "placeobj",
             "citations": "citation", "notes": "note", "sources": "source"}


class LocalTree:
    def __init__(self, objects: dict[str, dict[str, dict]], file_name: str):
        self.objects = objects
        self.file_name = file_name

    @classmethod
    def open(cls, kb: KnowledgeBase, ged_file: str) -> LocalTree:
        path = kb.resolve_inside(ged_file).with_suffix(".gramps")
        if not path.is_file():
            raise ToolError(f"{path.name} is missing next to {ged_file}: the tree cannot be read from the tree repo. "
                            f"Run `genea snapshot {ged_file}` and merge it.")
        return cls.from_bytes(path.read_bytes(), path.name)

    @classmethod
    def from_bytes(cls, data: bytes, name: str) -> LocalTree:
        try:
            data = gzip.decompress(data)
        except (OSError, EOFError):
            pass  # an uncompressed export
        try:
            root = ET.fromstring(data)
        except ET.ParseError as exc:
            raise ToolError(f"{name} is not a readable Gramps XML file: {exc}") from exc
        objects: dict[str, dict[str, dict]] = {k: {} for k in _SECTIONS}
        for section in root:
            kind = next((k for k, tag in _SECTIONS.items() if _local(section.tag) == k), None)
            if kind is None:
                continue
            for el in _kids(section, _SECTIONS[kind]):
                obj = getattr(cls, f"_{kind}")(el)
                objects[kind][obj["handle"]] = obj
        tree = cls(objects, name)
        tree._profiles()
        return tree

    @staticmethod
    def _events(el: ET.Element) -> dict:
        place = _kid(el, "place")
        return {**_base(el), "type": {"string": _text(_kid(el, "type"))}, "date": _date(el),
                "place": _handle(place.get("hlink")) if place is not None else "",
                "citation_list": _hlinks(el, "citationref")}

    @staticmethod
    def _people(el: ET.Element) -> dict:
        name = _kid(el, "name")
        given = _text(_kid(name, "first")) if name is not None else ""
        surname = _text(_kid(name, "surname")) if name is not None else ""
        refs = [{"ref": _handle(r.get("hlink")), "role": r.get("role", "Primary")} for r in _kids(el, "eventref")]
        return {**_base(el), "event_ref_list": refs, "family_list": _hlinks(el, "parentin"),
                "parent_family_list": _hlinks(el, "childof"), "note_list": _hlinks(el, "noteref"),
                "profile": {"name_given": given, "name_surname": surname}}

    @staticmethod
    def _families(el: ET.Element) -> dict:
        refs = [{"ref": _handle(r.get("hlink")), "role": r.get("role", "Family")} for r in _kids(el, "eventref")]
        return {**_base(el), "event_ref_list": refs, "note_list": _hlinks(el, "noteref")}

    @staticmethod
    def _places(el: ET.Element) -> dict:
        pname = _kid(el, "pname")
        return {**_base(el), "title": _text(_kid(el, "ptitle")),
                "name": {"value": pname.get("value", "") if pname is not None else ""},
                "enclosed_by": _hlinks(el, "placeref")}

    @staticmethod
    def _citations(el: ET.Element) -> dict:
        source = _kid(el, "sourceref")
        return {**_base(el), "page": _text(_kid(el, "page")), "note_list": _hlinks(el, "noteref"),
                "source_handle": _handle(source.get("hlink")) if source is not None else ""}

    @staticmethod
    def _notes(el: ET.Element) -> dict:
        return {**_base(el), "text": {"string": _text(_kid(el, "text"))}}

    @staticmethod
    def _sources(el: ET.Element) -> dict:
        return {**_base(el), "title": _text(_kid(el, "stitle"))}

    def _profiles(self) -> None:
        """The derived fields Gramps Web adds: place display names, person birth/death dates."""
        places = self.objects["places"]

        def display(handle: str, seen: frozenset = frozenset()) -> list[str]:
            place = places.get(handle)
            if place is None or handle in seen:
                return []
            own = place["name"]["value"] or place["title"]
            parent = place["enclosed_by"][0] if place["enclosed_by"] else None
            return [own, *(display(parent, seen | {handle}) if parent else [])]

        for handle, place in places.items():
            place["profile"] = {"name": ", ".join(n for n in display(handle) if n)}
        events = self.objects["events"]
        for person in self.objects["people"].values():
            for kind in ("Birth", "Death"):
                ev = next((events[r["ref"]] for r in person["event_ref_list"]
                           if r["ref"] in events and events[r["ref"]]["type"]["string"] == kind), None)
                person["profile"][kind.lower()] = {"date": display_date(ev["date"]) if ev else ""}

    def get(self, kind: str, handle: str, profile: bool = False) -> tuple[dict, str]:
        obj = self.objects.get(kind, {}).get(handle)
        if obj is None:
            raise GrampsError(f"no {kind} object {handle} in {self.file_name}")
        return copy.deepcopy(obj), ""

    def find_by_gramps_id(self, kind: str, gramps_id: str) -> dict | None:
        hit = next((o for o in self.objects.get(kind, {}).values() if o.get("gramps_id") == gramps_id), None)
        return copy.deepcopy(hit) if hit is not None else None

    def list_all(self, kind: str, keys: str) -> list[dict]:
        return copy.deepcopy(list(self.objects.get(kind, {}).values()))
