"""Stable links written into Gramps citations: the Perlite page of a .md and the Immich page of its image.

The page holds the links alone; only a source with no link to give keeps its KB path."""

from __future__ import annotations

import json
import re
import urllib.request
from collections.abc import Callable
from pathlib import Path

from genea.analysis.sourcenote import citation_page
from genea.config import Settings
from genea.tools.models import SourceRef

IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".tif", ".tiff")
_URL = re.compile(r"https?://\S+")
_IMAGE_EXT = r"\.(?:jpe?g|png|tiff?)"


def _urls(page: str) -> set[str]:
    return set(_URL.findall(page))


def same_citation(existing: str, plain: str, page: str) -> bool:
    """Whether a stored citation page already cites what `page` (or its plain KB path) cites."""
    return existing in (plain, page) or bool(_urls(existing) & _urls(page))


class CitationLinks:
    def __init__(self, settings: Settings, kb_root: Path, lookup: Callable[[str], str | None] | None = None):
        self.s, self.kb = settings, Path(kb_root)
        self.lookup = lookup or self._immich_lookup
        self._assets: dict[str, str | None] = {}

    def page(self, ref: SourceRef) -> str:
        text = citation_page(ref)
        if ref.line is not None or ref.page is not None or ref.start_s is not None:
            return text
        stem = Path(ref.file).with_suffix("")
        lines: list[str] = []
        if self.s.immich_url_remote:
            for label, image in self._images(stem):
                if asset := self._asset(image):
                    lines.append(f"immich{label}: {self.s.immich_url_remote.rstrip('/')}/photos/{asset}")
        md = stem.with_suffix(".md")
        if self.s.perlite_url_remote and (self.kb / md).is_file():
            lines.append("perlite: " + self._perlite(md))
        return "\n".join(lines) or text

    def _images(self, stem: Path) -> list[tuple[str, Path]]:
        """The image of a document: the file of the same name, else its scanned sides (name_a1.jpg, name_a2.jpg)."""
        for ext in IMAGE_SUFFIXES:
            if (self.kb / stem.with_suffix(ext)).is_file():
                return [("", stem.with_suffix(ext))]
        folder = self.kb / stem.parent
        if not folder.is_dir():
            return []
        side = re.compile(rf"^{re.escape(stem.name)}_?a(\d+){_IMAGE_EXT}$", re.I)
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
        return self._assets[path]

    def _immich_lookup(self, path: str) -> str | None:
        if not (self.s.immich_url and self.s.immich_key_file):
            return None
        key = Path(self.s.immich_key_file).read_text(encoding="utf-8").strip()
        req = urllib.request.Request(
            self.s.immich_url.rstrip("/") + "/api/search/metadata",
            data=json.dumps({"originalPath": path, "size": 1}).encode(),
            headers={"x-api-key": key, "Content-Type": "application/json", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            items = json.load(r)["assets"]["items"]
        return items[0]["id"] if items else None
