"""Step 1 of `analysis collect`: pick the documents that name a person, by their tag block."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from genea.kb import KnowledgeBase
from genea.links import PageImagesError, page_images, perlite_url
from genea.tags import TagError, load_trees, parse_block
from genea.tools.excluded import EXCLUDED_TAGS


@dataclass(frozen=True)
class SelectedDoc:
    path: str
    roles: list[str]
    families: list[str]
    title: str
    images: list[tuple[str, str]]
    perlite: str | None


@dataclass
class Selection:
    docs: list[SelectedDoc] = field(default_factory=list)
    other_tree: int = 0
    no_block: int = 0
    excluded: int = 0
    errors: list[str] = field(default_factory=list)


def _title(text: str, stem: str) -> str:
    for line in text.splitlines():
        if line.strip():
            if line.startswith(("Review status:", "Doc type:", "People:")):
                continue
            return stem if line.startswith(("|", "*[", "[")) else line.lstrip("#").strip() or stem
    return stem


def select_documents(kb: KnowledgeBase, ged_file: str, person_gid: str, family_gids: list[str]) -> Selection:
    sel = Selection()
    trees = load_trees(kb.meta_dir)
    wanted = set(family_gids)
    for md in sorted(kb.root.rglob("*.md")):
        rel = md.relative_to(kb.root)
        if any(part.startswith(".") for part in rel.parts):
            continue
        path = rel.as_posix()
        text = md.read_text(encoding="utf-8", errors="replace")
        try:
            block = parse_block(text)
        except TagError as exc:
            sel.errors.append(f"{path}: {exc}")
            continue
        if block is None:
            sel.no_block += 1
            continue
        if block.doc_type.strip().lower() in EXCLUDED_TAGS:
            sel.excluded += 1
            continue
        roles = [p.role + (", target" if p.target else "") for p in block.people if p.linked and p.ref == person_gid]
        families = [f for f in block.family if f in wanted]
        if not roles and not families:
            continue
        folder_tree = trees.get(rel.parts[0])
        if folder_tree and Path(folder_tree).stem != Path(ged_file).stem:
            sel.other_tree += 1
            continue
        images: list[tuple[str, str]] = []
        try:
            pages = page_images(kb.root, Path(path))
            images = [(label, img.as_posix()) for label, img in pages.images]
            sel.errors.extend(pages.warnings)
        except PageImagesError as exc:
            sel.errors.append(str(exc))
        perlite = perlite_url(kb.settings, path) if kb.settings.perlite_url_remote else None
        sel.docs.append(SelectedDoc(path, roles, families, _title(text, rel.stem), images, perlite))
    return sel
