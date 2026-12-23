"""Stable links written into Gramps citations: the Perlite page of a .md and the Immich page of its image.

The citation page is one line, the title of the document; the links go into a note on the citation, one per
line. A source with no link to give keeps its KB path as the page and gets no note."""

from __future__ import annotations

import json
import re
import urllib.request
from collections.abc import Callable
from typing import NamedTuple
from pathlib import Path

from genea.analysis.sourcenote import citation_page
from genea.config import Settings
from genea.tools.models import SourceRef

IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".tif", ".tiff")
_URL = re.compile(r"https?://\S+")
_IMAGE_EXT = r"\.(?:jpe?g|png|tiff?)"


def _urls(page: str) -> set[str]:
    return set(_URL.findall(page))


class Cite(NamedTuple):
    page: str  # one line
    note: str | None  # the links, one per line; None when there is none to give


def same_citation(existing_page: str, existing_notes: list[str], plain: str, cite: Cite) -> bool:
    """Whether a stored citation (its page and the texts of its notes) already cites what `cite` cites."""
    if cite.note is None:
        return existing_page in (plain, cite.page)
    stored = _urls(existing_page).union(*(_urls(n) for n in existing_notes))
    return existing_page == plain or bool(stored & _urls(cite.note))


_META = ("Review status:", "Doc type:", "People:")  # the lines every extracted .md carries before its text


class CitationLinks:
    def __init__(self, settings: Settings, kb_root: Path, lookup: Callable[[str], str | None] | None = None):
        self.s, self.kb = settings, Path(kb_root)
        self.lookup = lookup or self._immich_lookup
        self._assets: dict[str, str | None] = {}
        self._unreachable: list[str] = []  # images whose lookup failed
        self._missing: list[str] = []  # images Immich does not know (yet)

    def cite(self, ref: SourceRef) -> Cite:
        plain = citation_page(ref)
        if ref.line is not None or ref.page is not None or ref.start_s is not None:
            return Cite(plain, None)
        stem = Path(ref.file).with_suffix("")
        lines: list[str] = []
        if self.s.immich_url_remote:
            for label, image in self._images(stem):
                if asset := self._asset(image):
                    lines.append(f"immich{label}: {self.s.immich_url_remote.rstrip('/')}/photos/{asset}")
        md = stem.with_suffix(".md")
        has_md = (self.kb / md).is_file()
        if self.s.perlite_url_remote and has_md:
            lines.append("perlite: " + self._perlite(md))
        if not lines:
            return Cite(plain, None)
        return Cite(self._title(md) or plain if has_md else plain, "\n".join(lines))

    def _title(self, md: Path) -> str | None:
        """The heading of the .md, or its first line; a file that starts with a metadata line, a table or an image
        note has no title line, so it is titled by its file name."""
        try:
            for line in (self.kb / md).read_text(encoding="utf-8").splitlines():
                text = line.strip()
                if not text:
                    continue
                if text.startswith(_META):
                    continue  # the metadata block sits above the text in some files, below the title in others
                break
            else:
                return md.stem
        except OSError:
            return None
        return md.stem if text.startswith(("|", "*[", "[")) else text.lstrip("#").strip() or md.stem

    def _images(self, stem: Path) -> list[tuple[str, Path]]:
        """The image of a document: the file of the same name, else its scanned sides (namea1.jpg, name_a1.jpg,
        name-a1.jpg, then a2, ...)."""
        for ext in IMAGE_SUFFIXES:
            if (self.kb / stem.with_suffix(ext)).is_file():
                return [("", stem.with_suffix(ext))]
        folder = self.kb / stem.parent
        if not folder.is_dir():
            return []
        side = re.compile(rf"^{re.escape(stem.name)}[-_]?a(\d+){_IMAGE_EXT}$", re.I)
        found = sorted(((int(m.group(1)), f.name) for f in folder.iterdir() if (m := side.match(f.name))))
        sides = [(f" a{n}", stem.parent / name) for n, name in found]
        return sides if len(sides) > 1 else [("", path) for _, path in sides]

    def _perlite(self, md: Path) -> str:
        stem = md.with_suffix("").as_posix().replace("03 documents", "03-documents")
        folder, _, name = stem.rpartition("/")
        return f"{self.s.perlite_url_remote.rstrip('/')}/{folder}/{name.replace('-', '~')}"

    def _asset(self, image: Path) -> str | None:
        path = f"{self.s.immich_path_prefix.rstrip('/')}/{image.as_posix()}"
        if path not in self._assets:
            try:  # a link is never worth failing a write-back for
                self._assets[path] = self.lookup(path)
            except Exception:
                self._assets[path] = None
                self._unreachable.append(image.as_posix())
            else:
                if self._assets[path] is None:
                    self._missing.append(image.as_posix())
        return self._assets[path]

    def warnings(self) -> list[str]:
        """What was left out of the citations, so that it is not lost silently."""
        out = []
        if self._unreachable:
            out.append("Immich could not be reached, so these images have no Immich link: "
                       + ", ".join(self._unreachable))
        if self._missing:
            out.append("Not in Immich (yet), so these images have no Immich link: " + ", ".join(self._missing))
        return out

    def _immich_lookup(self, path: str) -> str | None:
        """The asset id of an image: the local address first, then the remote one."""
        bases = list(dict.fromkeys(u.rstrip("/") for u in (self.s.immich_url, self.s.immich_url_remote) if u))
        if not (bases and self.s.immich_key_file):
            return None
        key = Path(self.s.immich_key_file).read_text(encoding="utf-8").strip()
        error: OSError | None = None
        for base in bases:
            req = urllib.request.Request(
                base + "/api/search/metadata",
                data=json.dumps({"originalPath": path, "size": 1}).encode(),
                headers={"x-api-key": key, "Content-Type": "application/json", "Accept": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=15) as r:
                    items = json.load(r)["assets"]["items"]
            except OSError as exc:  # unreachable here: try the next address
                error = exc
                continue
            return items[0]["id"] if items else None
        raise error
