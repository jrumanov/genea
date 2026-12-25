"""Step 1 of `analysis collect`: pick the documents that name a person, by their tag block."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from genea.kb import KnowledgeBase
from genea.links import PageImagesError, page_images, perlite_url
from genea.index.db import connect_readonly
from genea.tags import TagError, load_trees, parse_block, tree_of
from genea.tools.excluded import EXCLUDED_TAGS, excluded_paths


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
    banned: set[str] = set()
    if kb.index_path.is_file():
        conn = connect_readonly(kb.index_path)
        try:
            banned = excluded_paths(conn)
        finally:
            conn.close()
    for md in sorted(kb.root.rglob("*.md")):
        rel = md.relative_to(kb.root)
        if any(part.startswith(".") for part in rel.parts):
            continue
        path = rel.as_posix()
        text = md.read_text(encoding="utf-8", errors="replace")
        folder_tree = trees.get(rel.parts[0])
        in_other_tree = bool(folder_tree) and tree_of(path, trees, [ged_file]) is None \
            and tree_of(path, trees, [ged_file, folder_tree]) is not None
        try:
            block = parse_block(text)
        except TagError:
            continue  # cannot be matched to a person, so it is neither counted nor reported
        if block is None:
            if not in_other_tree:
                sel.no_block += 1
            continue
        roles = [p.role + (", target" if p.target else "") for p in block.people if p.linked and p.ref == person_gid]
        families = [f for f in block.family if f in wanted]
        if not roles and not families:
            continue
        if in_other_tree:
            sel.other_tree += 1
            continue
        pages = None
        try:
            pages = page_images(kb.root, Path(path))
        except PageImagesError as exc:
            sel.errors.append(str(exc))
        if block.doc_type.strip().lower() in EXCLUDED_TAGS or path in banned or (
                pages and any(img.as_posix() in banned for _, img in pages.images)):
            sel.excluded += 1
            continue
        images: list[tuple[str, str]] = []
        if pages:
            images = [(label, img.as_posix()) for label, img in pages.images]
            sel.errors.extend(pages.warnings)
        perlite = perlite_url(kb.settings, path) if kb.settings.perlite_url_remote else None
        sel.docs.append(SelectedDoc(path, roles, families, _title(text, rel.stem), images, perlite))
    return sel
