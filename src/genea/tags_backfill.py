"""Derive a tag block from a register MD file name and insert it (never invents tree ids)."""

from __future__ import annotations

import re
from pathlib import Path

from genea.tags import PersonRef, TagBlock, parse_block, render_block

_BOOKS = {  # book -> (doc type, event kind, roles of the targets)
    "rodny_zaznam": ("birth certificate", "birth", ("child",)),
    "rodny_krstny_zaznam": ("birth certificate", "birth", ("child",)),
    "svadobny_zaznam": ("marriage certificate", "marriage", ("groom", "bride")),
    "sobasny_zaznam": ("marriage certificate", "marriage", ("groom", "bride")),
    "umrtny_zaznam": ("death certificate", "death", ("deceased",)),
}
_NAME = re.compile(r"^(?P<date>[\d_-]+?)-(?P<rest>.+)-(?P<book>[a-z_]+?)(?:_[a-z]\d?|_back)?$")


def _iso(raw: str) -> str:
    parts = [p for p in re.split(r"[_-]", raw) if p.isdigit()]
    return "-".join(parts[:3])


def derive_block(md_path: Path) -> TagBlock | None:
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


def apply_block(md_path: Path) -> bool:
    """Insert the derived block under the `Entry region:` (else `Review status:`) line; False if nothing changed."""
    text = md_path.read_text(encoding="utf-8-sig")
    if parse_block(text) is not None:
        return False
    block = derive_block(md_path)
    if block is None:
        return False
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.replace("\r\n", "\n").split("\n")
    at = next((i for i, l in enumerate(lines) if l.startswith("Entry region:")), None)
    if at is None:
        at = next((i for i, l in enumerate(lines) if l.startswith("Review status:")), None)
    if at is None:
        return False
    lines[at + 1:at + 1] = ["", *render_block(block).rstrip("\n").split("\n")]
    md_path.write_text(newline.join(lines), encoding="utf-8", newline="")
    return True
