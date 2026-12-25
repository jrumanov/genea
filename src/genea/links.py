"""Stable links written into Gramps citations: the Perlite page of a .md and the Immich page of its image.

The citation page is one line, the title of the document; the links go into a note on the citation, one per
line. A source with no link to give keeps its KB path as the page and gets no note."""

from __future__ import annotations

import json
import re
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import NamedTuple
from pathlib import Path

from genea.analysis.sourcenote import citation_page
from genea.config import Settings
from genea.tools.models import SourceRef

IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".tif", ".tiff")
_URL = re.compile(r"https?://\S+")
_IMAGE_EXT = r"\.(?:jpe?g|png|tiff?)"


_HEADING = re.compile(r"^#{2,4} *Page +(\S+)", re.M)


class PageImagesError(Exception):
    def __init__(self, md_rel: Path, families: list[str]):
        self.md_rel, self.families = md_rel, families
        super().__init__(f"{md_rel.as_posix()}: images of different page kinds match ({', '.join(families)})")


@dataclass
class PageImages:
    images: list[tuple[str, Path]] = field(default_factory=list)  # (label, kb-relative image)
    warnings: list[str] = field(default_factory=list)


def _family(token: str) -> str:
    return "digits" if token.isdigit() else "letter" if len(token) == 1 else "letter+digits"


def page_images(kb_root: Path, md_rel: Path) -> PageImages:
    """The page images of a document: those named by its `### Page <token>` headings, else the files named like
    the document (name.jpg, else name_1.jpg, name-a2.tif ...). The label is "" for a single image, else " <token>"."""
    kb_root, md_rel = Path(kb_root), Path(md_rel)
    stem, folder = md_rel.stem, md_rel.parent
    try:
        files = sorted(f for f in (kb_root / folder).iterdir()
                       if f.is_file() and f.suffix.lower() in IMAGE_SUFFIXES)
    except OSError:
        return PageImages()
    try:
        text = (kb_root / md_rel).read_text(encoding="utf-8")
    except OSError:
        text = ""
    pattern = re.compile(rf"^{re.escape(stem)}[-_ ]?(?P<tok>\d+|[a-z]\d*){_IMAGE_EXT}$", re.I)

    def own_md(f: Path) -> bool:
        return (kb_root / folder / (f.stem + ".md")).is_file()

    def label(tokens: list[str]) -> list[str]:
        return [""] if len(tokens) == 1 else [" " + t for t in tokens]

    tokens = list(dict.fromkeys(_HEADING.findall(text)))
    if tokens:
        found: list[tuple[str, Path]] = []
        warnings: list[str] = []
        used: set[Path] = set()
        for tok in tokens:
            bases = [stem] + ([stem[:-1]] if stem and tok.lower().startswith(stem[-1].lower()) else [])
            hit = next((f for f in files for b in bases
                        if re.fullmatch(rf"{re.escape(b)}[-_ ]?{re.escape(tok)}", f.stem, re.I)), None)
            if hit is None:
                warnings.append(f"{md_rel.as_posix()}: page {tok} has no image")
            else:
                found.append((tok, folder / hit.name))
                used.add(hit)
        warnings += [f"{md_rel.as_posix()}: image {f.name} has no Page heading"
                     for f in files if f not in used and pattern.match(f.name) and not own_md(f)]
        if not found:
            exact = next((f for f in files if f.stem == stem), None)
            if exact:
                return PageImages([("", folder / exact.name)], warnings)
        return PageImages([(lab, path) for lab, (_, path) in zip(label([t for t, _ in found]), found)], warnings)

    for f in files:
        if f.stem == stem:
            return PageImages([("", folder / f.name)])
    found2 = [(m["tok"].lower(), f) for f in files if (m := pattern.match(f.name)) and not own_md(f)]
    families = list(dict.fromkeys(_family(t) for t, _ in found2))
    if len(families) > 1:
        raise PageImagesError(md_rel, families)
    found2.sort(key=lambda x: (x[0].rstrip("0123456789"), int(x[0].lstrip("abcdefghijklmnopqrstuvwxyz") or 0)))
    return PageImages([(lab, folder / f.name) for lab, (_, f) in zip(label([t for t, _ in found2]), found2)])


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


def perlite_url(settings: Settings, md_rel: Path | str) -> str:
    stem = Path(md_rel).with_suffix("").as_posix().replace("03 documents", "03-documents")
    folder, _, name = stem.rpartition("/")
    return f"{settings.perlite_url_remote.rstrip('/')}/{folder}/{name.replace('-', '~')}"


class CitationLinks:
    def __init__(self, settings: Settings, kb_root: Path, lookup: Callable[[str], str | None] | None = None):
        self.s, self.kb = settings, Path(kb_root)
        self.lookup = lookup or self._immich_lookup
        self._assets: dict[str, str | None] = {}
        self._unreachable: list[str] = []  # images whose lookup failed
        self._missing: list[str] = []  # images Immich does not know (yet)
        self._page_warnings: list[str] = []  # page images that are missing, unnamed or ambiguous

    def cite(self, ref: SourceRef) -> Cite:
        plain = citation_page(ref)
        if ref.line is not None or ref.page is not None or ref.start_s is not None:
            return Cite(plain, None)
        stem = Path(ref.file).with_suffix("")
        lines: list[str] = []
        if self.s.immich_url_remote:
            try:
                pages = page_images(self.kb, stem.with_suffix(".md"))
            except PageImagesError as exc:
                pages = PageImages()
                self._page_warnings.append(str(exc))
            self._page_warnings.extend(w for w in pages.warnings if w not in self._page_warnings)
            for label, image in pages.images:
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

    def _perlite(self, md: Path) -> str:
        return perlite_url(self.s, md)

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
        out = list(self._page_warnings)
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
