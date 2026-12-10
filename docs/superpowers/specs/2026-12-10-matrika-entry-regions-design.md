# Matrika entry regions in image metadata

## Intent
A register (matrika) page holds many entries. Show, inside the image file itself, where the entry
for each person sits, so digiKam draws a labelled box on the page (Immich shows nothing and creates no people). No sidecar or database:
the box travels with the image.

## Goals
- A box per extracted person/couple on the matrika image, labelled with their name.
- Visible in digiKam (spike 2026-12-10: shows the box) and not creating people in Immich (spike: Immich ignores it).
- The `.md` stays the source of truth; metadata is generated from it and safe to regenerate.

## Non-goals / anti-goals
- No face regions touched, added or removed. Entry boxes must never appear as people/faces
  (this is why option "Type=Face" was rejected).
- No change to originals other than XMP region metadata; no pixels altered.
- One box per person name; a couple gets two regions with the same rectangle.
- Not for census sheets or generic documents in this change.

## Approaches considered
1. Named region `Type=Face`: works everywhere, but pollutes People lists and face index. Rejected.
2. MWG region `Type=Annotation`: digiKam shows it, but Immich ignores `Type` and creates a person.
   Rejected after spike.
3. **Microsoft schema `XMP-MP:RegionInfoMP`** (chosen): spike 2026-12-10 shows the box in digiKam and
   Immich ignores it. Needs no MWG region, so no face pollution anywhere.
4. Keyword per person: fallback if (3) fails; not needed.

Coordinates: **A (chosen)** the extraction step writes an `Entry region:` line into the `.md`, a script
writes XMP from it. B (skill writes the image directly) rejected: wrong boxes become hard to review.
C (backfill of existing ~100 `.md`) comes after A, as a separate pass.

## Design
- **MD line**, directly under the review flag:
  `Entry region: x=0.12 y=0.40 w=0.55 h=0.06 (top-left, fraction of the page)`.
  Same top-left fractions the MP schema uses, so the script copies them as is.
  A marriage has one rectangle and both names (two regions with the same rectangle).
- **Skill** `extract-register-record`: after finding the entry, add the line (estimated from the
  full-resolution crop; mark `[?]`-style doubt as `(approx)`).
- **Script** `scripts/write_entry_regions.py` (ExifTool, like `png_to_jpeg.py`): for each `.md` with an
  `Entry region:` line, write `XMP-MP:RegionInfoMP` on the same-named image: one region with
  `PersonDisplayName` (the name) and `Rectangle` = `left, top, width, height` as fractions of the
  page (top-left origin, no conversion needed). Commas inside the value are escaped as `|,` for
  ExifTool's struct syntax. Idempotent: keeps every existing MP entry (digiKam keeps name-only people there: ~60% of the
  images carry one) and replaces only entries with a rectangle and a name of this file; MWG regions (faces) are never
  touched. Skips PDFs and missing images. Dry run by default, `--apply` writes; logging like the
  other scripts.
- **No reader change**: genea reads only MWG regions, so the MP box never reaches the face index.
  A test pins that.

## Constraints
- ExifTool 13.59 present. MP regions hold only a name and a rectangle (no description field).
- The index records image metadata: changing files means the user re-runs the index.
- Windows long paths and non-ASCII names; follow existing scripts' handling.

## Left to the builder
Exact flag names and log format (follow `png_to_jpeg.py`); tests
(including: MWG faces preserved, re-run changes nothing, MP box not parsed as face).

## Open / later
Backfill (C) for existing `.md`; census sheets and generic documents; a per-person keyword so Immich
search finds the page (Immich shows no box by design).

## Known limitation (found 2026-12-10, real digiKam test)
If digiKam saves metadata into an image that carries our MP box (any edit with "write metadata
to file" on), it adds an MWG region `Type=Face` with the same name and rectangle. Immich would then
create a person from it, and genea's index would read it as a face. Decision (user): accept; boxed
matriky are simply not edited in digiKam. Never run digiKam with write-back on for them. If this
ever bites: remove the MWG face with ExifTool, or switch to the keyword-only option.
