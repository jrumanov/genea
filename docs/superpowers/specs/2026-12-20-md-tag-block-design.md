# MD tag block: searchable people, places and types in transcription sidecars

Date: 2026-12-20. Status: draft for review.

## Problem

The sidecar `.md` files (registers, census, letters, kronika, generic documents) hold free text plus two magic
lines (`Review status:`, `Entry region:`). A person appears only as the spelling in the document ("Bóžik Janos"),
a place only as written ("Zsolna"). Search therefore depends on text matching and on guessing which tree person
is meant. This breaks on spelling variants, Czech/Slovak declension and homonyms, and it does not scale: a name
fix means editing many files.

## Goal

Every MD carries a small machine-readable block that references the tree by stable IDs, so that the index can
filter on person, place, document type and role, while the transcription text stays exactly as written.

Non-goals: tagging images (already handled by XMP), changing transcription rules, auto-linking without review.

## Design

### 1. Block format

A block of `Key: value` lines directly under the `Entry region:` line (or under `Review status:` when the file
has no region), with a blank line before and after. Same style as the existing magic lines, no YAML parser.

```
Doc type: birth certificate
Event: birth 1887-03-04 @ P0456
People: I0123 (child, target), I0124 (father), I0125 (mother), "Jozef Kollar" (godparent)
Places: P0456 (event), P0460 (residence)
Source: SNA / farnost Zilina / krstna matrika 1880-1890, p.57 no.12
Family: F0045
```

Keys (all optional except `Doc type`):

| Key | Value |
|---|---|
| `Doc type` | one entry of the vocabulary (section 2) |
| `Event` | `<kind> <ISO date> [@ <place id>]`; may repeat, one line per event |
| `People` | comma-separated `<ref> (<role>[, target])`; `<ref>` is a tree id `I0123`, or a quoted name when not linked yet |
| `Places` | comma-separated `<place id> (<role>)`, or a quoted name when not linked |
| `Source` | free text, citation of the archive record |
| `Family` | tree family ids, comma-separated |

Rules:

- `People` lists every person named in the target's own entry, each with a role; the target is flagged `target`.
  Persons outside the entry are never listed (same scope rule as the extract skills).
- Roles come from a closed list: child, father, mother, spouse, groom, bride, godparent, witness, priest,
  registrar, informant, deceased, sender, recipient, resident, other.
- Dates are ISO with precision: `1887-03-04`, `1887-03`, `1887`, `~1887`. Dates in the transcription are
  untouched.
- IDs refer to the Gramps/GED id without the file prefix (`I0123`); the tree is the one named in genea config.
- A quoted name means "not linked yet". Extraction never invents an ID.
- An unknown key or malformed line is a `tags check` error, not silently ignored.

### 2. Vocabulary

**End goal: the doc type vocabulary is a subset of the image tags.** A `Doc type` is an image keyword verbatim
(lowercase, spaces allowed: `birth certificate`, `school record`, `letters`), so one search term finds the
document images and their transcriptions alike. There is no hierarchy; the dated, year and `_system` keywords
and person-name keywords are not doc types. Identity documents (`travel card`, `resident permit`, `id card`,
`driving license`, `health insurance card`) are never in the vocabulary.

Extensible by design: the built-in list in `genea.tags` is extended, never replaced, by `<kb>/.genea/vocab.yaml`
(`doc_types:` and `roles:` lists). `genea tags vocab` lists the vocabulary with image counts, exits 1 when a
doc type is on no image, and prints image tags that look like categories but are not in the vocabulary yet.
`genea tags vocab --add <tag>` adds a doc type only when it already is an image tag (so tag images first), and
refuses excluded identity documents. Roles are not image tags and stay a separate extensible list.

### 3. Commands (read-only unless stated)

- `genea tags check [path]`: reports malformed blocks, unknown doc types or roles, ids missing from the tree,
  quoted names that match exactly one tree person, and MD files without a block. Exit code non-zero on errors.
- `genea tags backfill [--apply]`: dry-run by default, writes a log like `write_entry_regions`. Generates a
  block from what is already certain: file name (surname, given, date, book type), census/tag type. Quoted names
  only, no ids. Never touches a file that already has a block or whose `Review status:` is human-set beyond
  adding the block lines.
- `genea tags link [path] [--apply]`: proposes ids for quoted names using the tree (name aliases, dates, parents,
  place). Prints proposals with citations; `--apply` writes only the ones the user confirmed. A person flagged
  reviewed keeps its flag; changed lines are listed so a human can re-check.

### 4. Index

Schema bump: parse the block at index time into facet fields on each document: `doc_type`, `person_ids`
(with role), `place_ids`, `event_dates`, `family_ids`. Search tools gain optional filters on these, and
`documents_about(person_id)` first returns files whose `person_ids` contain the id (exact), then falls back to
the current text matching. Files without a block index as today. Place aliases and person name variants are
expanded from the tree at query time, not stored in files.

### 5. Skill changes

`extract-register-record`, `extract-census-record`, `extract-generic-document` (and the letters/kronika jobs)
gain a step "write the tag block" after the entry region line, with the rules above, and a check item
"tag block present, no invented ids". Output stays `Review status: NOT REVIEWED`; the block is part of the
machine transcription and is reviewed with it.

## Rollout

1. Spec approved; vocabulary file and parser (`genea.tags`) with tests.
2. `tags check`.
3. Skill changes, so new files get blocks.
4. `tags backfill` over the existing files in batches (dry-run, then apply per folder).
5. Index schema bump and filters (user rebuilds the index).
6. `tags link`.

Steps 1-3 are independent of the index and safe to ship first.

## Compatibility and risks

- Files without a block keep working; nothing is required of existing files.
- The index rebuild is a user action (schema bump), as in earlier changes.
- Wrong links are the main risk: mitigated by quoted-names-by-default and a review step in `tags link`.
- Hand edits that break the block are caught by `tags check`; the parser is strict on purpose.

## Open questions

- Should the block live at the top (as above) or at the end of the file, away from the transcription?
- Is a person ever the target of a multi-person entry (a marriage has two targets)? Proposed: allow `target`
  on both.
- Should `Source:` be structured (archive, fond, book, page) for later citation export?
