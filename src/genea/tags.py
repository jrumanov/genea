"""Tag block in transcription MD files: references to tree ids, parsed and validated (no index needed)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

KEYS = ("Doc type", "Event", "People", "Places", "Source", "Family")
# Every doc type is an image tag (keyword) verbatim, so the vocabulary stays a subset of the image tags; the
# user extends it in <kb>/.genea/vocab.yaml or with `genea tags vocab --add`. Identity documents never belong here.
DEFAULT_DOC_TYPES = frozenset({
    "birth certificate", "marriage certificate", "death certificate", "census", "letters", "school record",
    "postcard", "newspaper", "military record", "land ownership", "curriculum vitae", "name change", "adoption",
    "divorce", "court hearing", "taxes", "requests", "nobility", "restitutions", "foster care", "work related"})
DEFAULT_ROLES = frozenset({
    "child", "father", "mother", "spouse", "groom", "bride", "godparent", "witness", "priest", "registrar",
    "informant", "deceased", "sender", "recipient", "resident", "other"})
_DATE = re.compile(r"~?\d{4}(-\d{2}(-\d{2})?)?")


class TagError(Exception):
    def __init__(self, line_no: int, message: str) -> None:
        super().__init__(f"line {line_no}: {message}")
        self.line_no = line_no


@dataclass(frozen=True)
class PersonRef:
    ref: str
    linked: bool
    role: str
    target: bool = False


@dataclass(frozen=True)
class TagBlock:
    doc_type: str
    events: list[str] = field(default_factory=list)
    people: list[PersonRef] = field(default_factory=list)
    places: list[str] = field(default_factory=list)
    source: str | None = None
    family: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Vocab:
    doc_types: frozenset[str]
    roles: frozenset[str]

    @classmethod
    def default(cls) -> Vocab:
        return cls(DEFAULT_DOC_TYPES, DEFAULT_ROLES)


def load_vocab(meta_dir: Path) -> Vocab:
    """Built-in defaults plus the lists `doc_types:` and `roles:` of <meta_dir>/vocab.yaml (extends, never replaces)."""
    path = Path(meta_dir) / "vocab.yaml"
    if not path.is_file():
        return Vocab.default()
    sections: dict[str, set[str]] = {"doc_types": set(), "roles": set()}
    current = None
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        if not line.startswith((" ", "-")) and line.endswith(":"):
            current = line[:-1].strip()
        elif current in sections and line.strip().startswith("-"):
            sections[current].add(line.strip()[1:].strip())
    return Vocab(DEFAULT_DOC_TYPES | frozenset(sections["doc_types"]), DEFAULT_ROLES | frozenset(sections["roles"]))


def load_trees(meta_dir: Path) -> dict[str, str]:
    """`<meta_dir>/trees.yaml`: which tree the ids of a KB folder belong to (tree ids repeat across trees).
    Format: a `trees:` section with lines `<top-level folder>: <GEDCOM file name or stem>`."""
    path = Path(meta_dir) / "trees.yaml"
    if not path.is_file():
        return {}
    trees: dict[str, str] = {}
    in_trees = False
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        if not line.startswith(" "):
            in_trees = line.strip() == "trees:"
        elif in_trees and ":" in line:
            folder, _, tree = line.partition(":")
            trees[folder.strip()] = tree.strip()
    return trees


def tree_of(rel_path: str, trees: dict[str, str], ged_files: list[str]) -> str | None:
    """The GEDCOM file (as stored in the index) whose ids a file under `rel_path` uses; None when its top-level
    folder has no entry in trees.yaml or the entry matches no indexed tree."""
    wanted = trees.get(rel_path.replace("\\", "/").split("/", 1)[0])
    if not wanted:
        return None
    return next((g for g in ged_files if Path(g).name == wanted or Path(g).stem == Path(wanted).stem), None)


def in_tree(rel_path: str, ged_file: str, trees: dict[str, str], ged_files: list[str]) -> bool:
    """Whether a tag-block id in the file `rel_path` can mean a person of `ged_file`: true when the file's folder
    has no (usable) trees.yaml entry, else only for the folder's tree."""
    tree = tree_of(rel_path, trees, ged_files)
    return tree is None or tree == ged_file


def _split_top(value: str) -> list[str]:
    """Split on commas outside double quotes and parentheses."""
    parts, buf, depth, quoted = [], [], 0, False
    for ch in value:
        if ch == '"':
            quoted = not quoted
        elif not quoted and ch == "(":
            depth += 1
        elif not quoted and ch == ")":
            depth -= 1
        if ch == "," and not quoted and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf).strip())
    return [p for p in parts if p]


_PERSON = re.compile(r'^(?:"(?P<name>[^"]*)"|(?P<id>[A-Za-z]\w*))\s*\((?P<inner>[^)]*)\)$')


def _person(item: str, line_no: int) -> PersonRef:
    match = _PERSON.match(item)
    if not match:
        raise TagError(line_no, f"cannot read person {item!r}")
    flags = [x.strip() for x in match["inner"].split(",") if x.strip()]
    target = "target" in flags
    roles = [f for f in flags if f != "target"]
    if len(roles) != 1:
        raise TagError(line_no, f"person {item!r} needs exactly one role")
    name = match["name"]
    return PersonRef(name if name is not None else match["id"], name is None, roles[0], target)


def parse_block(text: str) -> TagBlock | None:
    """The block starting at the first `Doc type:` line, up to a blank line; None when the file has none."""
    lines = text.lstrip("﻿").replace("\r\n", "\n").split("\n")
    start = next((i for i, l in enumerate(lines) if l.startswith("Doc type:")), None)
    if start is None:
        return None
    values: dict[str, str] = {}
    for offset, line in enumerate(lines[start:]):
        if not line.strip():
            break
        key, sep, value = line.partition(":")
        if not sep or key not in KEYS:
            raise TagError(start + offset + 1, f"unknown or malformed line {line!r}")
        if key in values and key != "Event":
            raise TagError(start + offset + 1, f"{key} given twice")
        values[key] = f"{values[key]}\n{value.strip()}" if key in values else value.strip()
    line_no = start + 1
    return TagBlock(
        doc_type=values["Doc type"],
        events=values["Event"].split("\n") if "Event" in values else [],
        people=[_person(p, line_no) for p in _split_top(values.get("People", ""))],
        places=_split_top(values.get("Places", "")),
        source=values.get("Source"),
        family=_split_top(values.get("Family", "")),
    )


def render_block(block: TagBlock) -> str:
    def person(p: PersonRef) -> str:
        ref = p.ref if p.linked else f'"{p.ref}"'
        return f"{ref} ({p.role}, target)" if p.target else f"{ref} ({p.role})"

    lines = [f"Doc type: {block.doc_type}"]
    lines += [f"Event: {e}" for e in block.events]
    if block.people:
        lines.append("People: " + ", ".join(person(p) for p in block.people))
    if block.places:
        lines.append("Places: " + ", ".join(block.places))
    if block.source:
        lines.append(f"Source: {block.source}")
    if block.family:
        lines.append("Family: " + ", ".join(block.family))
    return "\n".join(lines) + "\n"


def validate(block: TagBlock, vocab: Vocab) -> list[str]:
    problems = []
    if block.doc_type not in vocab.doc_types:
        problems.append(f"Doc type {block.doc_type!r} is not in the vocabulary")
    for p in block.people:
        if p.role not in vocab.roles:
            problems.append(f"role {p.role!r} of {p.ref!r} is not in the vocabulary")
    for event in block.events:
        words = event.split()
        date = words[1] if len(words) > 1 else ""
        if date and not _DATE.fullmatch(date):
            problems.append(f"event date {date!r} is not ISO (YYYY, YYYY-MM, YYYY-MM-DD, ~YYYY)")
    return problems


def replace_person(text: str, ref: str, tree_id: str) -> str:
    """Replace the quoted name `ref` in the `People:` line by `tree_id`, keeping role and `target`.
    Line endings of the rest of the text are kept (only the one line changes)."""
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if line.startswith("People:") and f'"{ref}" (' in line:
            lines[i] = line.replace(f'"{ref}" (', f"{tree_id} (", 1)
            break
    return "\n".join(lines)
