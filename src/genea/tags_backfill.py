"""Derive a tag block for a sidecar MD from its file name and from the tags of its image (never invents tree ids)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from genea.counterpart import is_counterpart  # noqa: F401  (re-exported)
from genea.tags import PersonRef, TagBlock, Vocab, parse_block, render_block
from genea.text import normalize
from genea.tools.excluded import EXCLUDED_TAGS

_BOOKS = {  # book -> (doc type, event kind, roles of the targets)
    "rodny_zaznam": ("birth certificate", "birth", ("child",)),
    "rodny_krstny_zaznam": ("birth certificate", "birth", ("child",)),
    "krstny_zaznam": ("birth certificate", "birth", ("child",)),
    "svadobny_zaznam": ("marriage certificate", "marriage", ("groom", "bride")),
    "sobasny_zaznam": ("marriage certificate", "marriage", ("groom", "bride")),
    "umrtny_zaznam": ("death certificate", "death", ("deceased",)),
}
# a trailing part marker: `_a1`, `_b`, `_back`, or a number (`_2`)
_NAME = re.compile(r"^(?P<date>[\d_-]+?)-(?P<rest>.+)-(?P<book>[a-z_]+?)(?:_[a-z]\d*|_back|_\d+)?$")


def _is_person_keyword(keyword: str) -> bool:
    """Two or three capitalised words ("Fabik Stefan"); years, system tags and place names do not qualify."""
    words = keyword.split()
    return 2 <= len(words) <= 3 and all(w.isalpha() and w[0].isupper() for w in words)


def _iso(raw: str) -> str:
    parts = [p for p in re.split(r"[_-]", raw) if p.isdigit()]
    return "-".join(parts[:3])


def derive_block(md_path: Path) -> TagBlock | None:
    """The block the file name alone gives (register records only)."""
    match = _NAME.match(md_path.stem)
    if not match:
        return None
    book = next((b for b in sorted(_BOOKS, key=len, reverse=True) if match["book"].startswith(b)), None)
    if book is None:
        return None
    doc_type, kind, roles = _BOOKS[book]
    names = [n.replace("_", " ") for n in match["rest"].split("-")][: len(roles)]
    people = [PersonRef(n, False, role, True) for n, role in zip(names, roles)]
    date = _iso(match["date"])
    return TagBlock(doc_type, [f"{kind} {date}" if date else kind], people)


@dataclass(frozen=True)
class Derived:
    block: TagBlock | None
    source: str  # "name" | "image" | "name+image" | "ambiguous" | "excluded" | "none"


_KRONIKA = re.compile(r"^_kronika(?P<vol>[^_]*)_(?P<year>\d{4})(?:-(?P<month>\d{2}))?$")


def _ordered_types(image_keywords: list[list[str]], vocab: Vocab) -> list[str]:
    """Vocabulary doc types on the images, in order of first appearance (images in the order given)."""
    found: list[str] = []
    for keywords in image_keywords:
        for keyword in keywords:
            word = keyword.strip().lower()
            if word in vocab.doc_types and word not in found:
                found.append(word)
    return found


def derive(md_path: Path, image_keywords: list[list[str]], vocab: Vocab) -> Derived:
    """Block from the file name, completed by the keywords of the image(s) next to the MD: the file name wins for
    the doc type and the target people; the image gives the doc type when the name has none (the tag that
    appears first wins when there are several), and its person keywords are added as quoted names with the
    role `other`. A chronicle month (`_kronika1_1981-01.md`) is a `kronika` once that is in the vocabulary."""
    lowered = [{k.strip().lower() for k in kws} for kws in image_keywords]
    if any(EXCLUDED_TAGS & kws for kws in lowered):
        return Derived(None, "excluded")
    named = derive_block(md_path)
    types = _ordered_types(image_keywords, vocab)
    if named is None and (chronicle := _KRONIKA.match(md_path.stem)) and "kronika" in vocab.doc_types:
        date = "-".join(x for x in (chronicle["year"], chronicle["month"]) if x)
        return Derived(TagBlock("kronika", [f"chronicle {date}"], []), "name")
    if named is None and not types:
        return Derived(None, "none")
    people: list[PersonRef] = list(named.people) if named else []
    seen = {normalize(p.ref) for p in people}
    added = False
    for kws in image_keywords:
        for keyword in kws:
            keyword = keyword.strip()
            if _is_person_keyword(keyword) and normalize(keyword) not in seen:
                seen.add(normalize(keyword))
                people.append(PersonRef(keyword, False, "other", False))
                added = True
    if named is None:
        return Derived(TagBlock(types[0], [], people), "image" if len(types) == 1 else "image (first of several)")
    return Derived(TagBlock(named.doc_type, named.events, people), "name+image" if added or types else "name")


def apply_block(md_path: Path, block: TagBlock | None = None) -> bool:
    """Insert the block (default: the one the file name gives) under the `Entry region:` (else `Review status:`)
    line; False if nothing changed."""
    text = md_path.read_text(encoding="utf-8-sig")
    if parse_block(text) is not None:
        return False
    block = block or derive_block(md_path)
    if block is None:
        return False
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.replace("\r\n", "\n").split("\n")
    at = next((i for i, l in enumerate(lines) if l.startswith("Entry region:")), None)
    if at is None:
        at = next((i for i, l in enumerate(lines) if l.startswith("Review status:")), None)
    if at is None:  # no flag lines: under a leading `# Title`, else at the very top
        at = 0 if lines and lines[0].startswith("#") else -1
    after = lines[at + 1:]
    if after and not after[0].strip():
        after = after[1:]  # the blank line that followed the anchor now follows the block
    lines = [*lines[:at + 1], *([""] if at >= 0 else []), *render_block(block).rstrip("\n").split("\n"), "", *after]
    md_path.write_text(newline.join(lines), encoding="utf-8", newline="")
    return True
