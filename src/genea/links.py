"""Stable links written into Gramps citations: the Perlite page of a .md and the Immich page of its image.

The page holds the links alone; only a source with no link to give keeps its KB path."""

from __future__ import annotations

import json
import urllib.request
from collections.abc import Callable
from pathlib import Path

from genea.analysis.sourcenote import citation_page
from genea.config import Settings
from genea.tools.models import SourceRef

SEP = " · "
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".tif", ".tiff")


def _urls(page: str) -> set[str]:
    return {x.split(": ", 1)[1] for x in page.split(SEP) if x.startswith(("perlite: ", "immich: "))}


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
        base = Path(ref.file)
        stem = base.with_suffix("")
        parts: list[str] = []
        md = stem.with_suffix(".md")
        if self.s.perlite_url_remote and (self.kb / md).is_file():
            parts.append("perlite: " + self._perlite(md))
        image = next((stem.with_suffix(x) for x in IMAGE_SUFFIXES if (self.kb / stem.with_suffix(x)).is_file()), None)
        asset = self._asset(image) if image and self.s.immich_url_remote else None
        if asset:
            parts.append(f"immich: {self.s.immich_url_remote.rstrip('/')}/photos/{asset}")
        return SEP.join(parts) or text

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
