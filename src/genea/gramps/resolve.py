"""Gramps Web names: GEDCOM tags to Gramps event types, dates for messages, and places and sources by name."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from genea.gramps.client import GrampsClient
from genea.ingest.gedcom.dates import MONTHS

# GEDCOM individual event tags -> Gramps EventType strings; EVEN has no fixed Gramps type, so it is written as
# "Unknown" and the proposal's description says what the event was
TAG_TO_GRAMPS = {
    "EVEN": "Unknown",
    "BIRT": "Birth", "CHR": "Christening", "BAPM": "Baptism", "DEAT": "Death", "BURI": "Burial",
    "CREM": "Cremation", "ADOP": "Adopted", "RESI": "Residence", "OCCU": "Occupation", "EDUC": "Education",
    "EMIG": "Emigration", "IMMI": "Immigration", "NATU": "Naturalization", "CENS": "Census",
    "PROB": "Probate", "WILL": "Will", "GRAD": "Graduation", "RETI": "Retirement", "CONF": "Confirmation",
    "FCOM": "First Communion", "ORDN": "Ordination", "RELI": "Religion",
    "MARR": "Marriage", "DIV": "Divorce", "ENGA": "Engagement", "MARB": "Marriage Banns",
    "MARS": "Marriage Settlement",
}
_PLACE_ID = re.compile(r"^P\d+$")
_SOURCE_ID = re.compile(r"^S\d+$")
_MONTH_NAMES = {v: k for k, v in MONTHS.items()}
_MODIFIER_WORDS = {1: "BEF", 2: "AFT", 3: "ABT"}
_QUALITY_WORDS = {1: "EST", 2: "CAL"}


def _type(event: dict) -> str:
    value = event.get("type")
    return value.get("string", "") if isinstance(value, dict) else str(value or "")


def _show_date(d: dict | None) -> str:
    """A Gramps date written GEDCOM-style."""
    if not d or not any(v for v in (d.get("dateval") or []) if v is not False):
        return "no date"

    def part(day, month, year) -> str:
        return " ".join(str(x) for x in (day or None, _MONTH_NAMES.get(month), year) if x)

    dv = d.get("dateval") or []
    first = part(*dv[:3])
    modifier = d.get("modifier", 0)
    if modifier in (4, 5) and len(dv) >= 7:
        words = ("BET", "AND") if modifier == 4 else ("FROM", "TO")
        return f"{words[0]} {first} {words[1]} {part(*dv[4:7])}"
    word = _MODIFIER_WORDS.get(modifier) or _QUALITY_WORDS.get(d.get("quality", 0))
    return f"{word} {first}" if word else first


def fold(text: str) -> str:
    """Case- and accent-insensitive form of a place name."""
    decomposed = unicodedata.normalize("NFKD", text)
    return " ".join("".join(c for c in decomposed if not unicodedata.combining(c)).casefold().split())


def place_names(place: dict) -> list[str]:
    """Every name a Gramps place answers to: its profile name, title and own name."""
    names = [(place.get("profile") or {}).get("name"), place.get("title"), (place.get("name") or {}).get("value")]
    return list(dict.fromkeys(n for n in names if n))


@dataclass
class PlaceMatch:
    """How a place name from a document maps to the tree: one existing place, a new one, or several candidates."""
    value: str
    handle: str | None = None
    title: str | None = None  # the matched place's name in Gramps
    candidates: list[str] = field(default_factory=list)  # several places fit: nothing is guessed
    suffix: bool = False  # found by the name ending " - <value>", not by an exact name

    @property
    def new(self) -> bool:
        return self.handle is None and not self.candidates


class Resolver:
    def __init__(self, client: GrampsClient, document_source: str = "Genea"):
        self.client = client
        self.document_source = document_source
        self._places: list[dict] | None = None
        self._sources: list[dict] | None = None

    @property
    def places(self) -> list[dict]:
        if self._places is None:
            self._places = self.client.list_all("places", "handle,gramps_id,title,name,profile")
        return self._places

    @property
    def sources(self) -> list[dict]:
        if self._sources is None:
            self._sources = self.client.list_all("sources", "handle,gramps_id,title")
        return self._sources

    def match_place(self, value: str) -> PlaceMatch:
        """A Gramps id, else an exact name/title, else a unique place named "... - <value>" (both with case and
        accents ignored); several such places are candidates, none means a new place. A parent place "<value> -
        ..." is never matched: "Olomouc" is not "Olomouc - Hodolany"."""
        suffix = False
        if _PLACE_ID.match(value):
            hits = [p for p in self.places if p.get("gramps_id") == value]
        else:
            key = fold(value)
            hits = [p for p in self.places if any(fold(n) == key for n in place_names(p))]
            if not hits:
                suffix = True
                hits = [p for p in self.places if any(fold(n).endswith(f" - {key}") for n in place_names(p))]
        if len(hits) == 1:
            return PlaceMatch(value, hits[0]["handle"], (place_names(hits[0]) or [value])[0], suffix=suffix)
        return PlaceMatch(value, candidates=[f"{(place_names(p) or ['?'])[0]} ({p.get('gramps_id')})" for p in hits])

    def place_handle(self, value: str, creatable: bool = False) -> str | None:
        """The handle of the place; None when `creatable` and no place matches (see `match_place`)."""
        m = self.match_place(value)
        if m.candidates:
            raise ValueError(f"place {value!r} is not unique in Gramps ({', '.join(m.candidates)}); "
                             "give its Gramps id")
        if m.handle is None:
            if creatable and not _PLACE_ID.match(value):
                return None
            raise ValueError(f"place {value!r} not in Gramps; add it there or give its Gramps id")
        return m.handle

    def source_handle(self, value: str) -> str:
        if _SOURCE_ID.match(value):
            hits = [s for s in self.sources if s.get("gramps_id") == value]
        else:
            hits = [s for s in self.sources if s.get("title") == value]
        if len(hits) != 1:
            raise ValueError(f"source {value!r} not in Gramps; add it there or give its Gramps id")
        return hits[0]["handle"]

    def document_source_handle(self) -> str:
        return self.source_handle(self.document_source)
