---
name: sync-and-extract
description: Use when the user asks to sync new files of the genea knowledge base and extract them, or says new documents were added, to index new images, tag them and write their MD files.
---

# Sync new files, tag them, extract them

New images have no tags. The user gives the tags and people; never guess them from the image. One
review table is the only stop. The knowledge base is `D:\Foto DB` (index `D:\Foto DB\.genea`); never
use the `rodinna historia` subfolder as `--kb`. Run Python as `.venv\Scripts\python.exe` (the default
Python has no PIL or genea).

## 1. Sync and find the new files

1. Read the paths already indexed (read-only): `select path from files` in
   `D:\Foto DB\.genea\index.db`, saved in the scratchpad.
2. Run `.venv\Scripts\genea.exe --kb "D:\Foto DB" index --no-summaries` (never `--rebuild`). If it
   reports the index busy, in use or locked, stop and tell the user.
3. New files = indexed image paths that were not in the list from step 1 and have no `.md`. Group
   parts of one document (`_a1`/`_a2`, `a`/`b`, `_1`/`_2`) as one item; the `.md` check uses the group
   name without the side suffix (`1764.md` covers `1764a1`/`1764a2`).
   A `_back` image (`1875_10_08-Weiss_Albert-rodny_zaznam_back.jpg`) is the reverse of a document
   whose front already has an `.md` (`...rodny_zaznam.md`): it counts as covered and is not
   extracted on its own. It often holds only a stamp, signature or certification clause. List such
   images in the report as "back side, front already extracted" and only open one when the user
   asks for it. If no front `.md` exists, the `_back` image is new together with its front.
   The side marker can also sit before a description: `1985_06_27-mamina_1872a1-promocie.tif` is
   covered by `1985_06_27-mamina_1872-promocie.md` (drop the `a1`/`a2`/`j1` after the number, keep the
   rest), and `1971_04_25-mamina_1863a3d.tif` by `1971_04_25-mamina_1863.md`.
   Strip every image extension first (`..._a2.jpg.JPG` → `..._a2`), then apply the suffix rules.
   A multi-page scan also drops its page marker (`-000`, `_000`, `-001`, `a00`, `_03`, `_a`, `_a3`):
   `2024_04_23-Fabik_Stefan-spomienky_c.jpg` is covered by `2024_04_23-Fabik_Stefan-spomienky.md`. 
   `1981_09_01-tatino_1114-000.tif` is covered by `1981_09_01-tatino_1114.md`.
   The group name drops the side suffix in steps: first a trailing side number (`171s1` → `171s`),
   then a single trailing letter that follows a digit (`171s` → `171`, `1064a` → `1064`), with an
   optional `_` before either. Any of these `.md` names covers the image, so a postcard
   `1954_05_26-mamina_171s1.tif` is covered by `1954_05_26-mamina_171.md` (same date prefix).
   An `.md` can also cover only some images of a folder, or the whole folder, so a same-name check
   is not enough. An image counts as extracted when any of these holds:
   - a same-name `.md` exists (above);
   - an `.md` in the image's folder, or a sibling `<folder name>.md` next to the folder
     (`moja_detska/moja_detska.md`, `moja_detska.md`), has a `### Page <image stem>` heading or
     names the image stem anywhere in its text;
   - the heading may use the short page form (`### Page a02` for `1953_09_26-tatino_1065a02.tif`):
     also match the part after the last `-` or `_` and the trailing letter-plus-number. An `.md` can
     also say `NOT YET DONE` with a page range: those pages are still new even if the file exists;
   - the `.md` names do not have to match the images at all: `1974_10_29-tono_249-00.md`,
     `...249-01.md` and `...249-000.md` cover `1974_10_29-tono_249-001.tif` to `-015.tif`. Read the
     `.md` files of the folder and take the page numbers they list: a heading like
     `### Page 1 (images -001: pp. 2-3)`, `(file 249-010)`, or a range `249-010 to 249-015`
     (expand it). An image whose number appears in any of them is covered. Do not require a
     same-name `.md` when the folder's `.md` files together list every page;
   - a file that says `PARTIAL EXTRACTION` (for example "rules only summarised by heading") covers its
     pages: the pages are not new. Mention the gap in the report, do not extract the pages again;
   - an `.md` in the folder covers the whole folder (a multi-page document or one md per folder,
     e.g. `1981_09_01-tatino_1114.md`): read its heading and `### Page` list to see which images it
     lists; an image it does not list is still new.
   Only images that no `.md` covers are new. Check with a script over the `.md` files, do not look
   at file names alone.
4. Show the items grouped by folder (count and a few names) and ask for tags and people.

## 2. The user provides tags and people

Tags and people are both keywords in `images.keywords` (e.g. `document`, `birth certificate`,
`Fabik Lubica`). Per group or per file the user gives:

- the base tag: `document` (the value this KB uses; `_dokumenty` and `_documents|` are folder-style
  prefixes, so if the user says "dokumenty" confirm they mean `document`);
- a category tag, which picks the skill: `birth certificate`, `death certificate`, `marriage
  certificate` → `extract-register-record`; `census` → `extract-census-record`; any other category
  (school record, letters, postcard, ...) → `extract-generic-document`;
- the people, spelled as in the tree's keywords (check with `find_person`; ask when several fit, never
  pick one). Look at existing values: `select keywords from images` and count them, to match spelling.

Anything the user leaves out goes under "Needs you" with the reason; it is skipped, not guessed.

**Skipped on purpose (user decision, 2026-11-19):** these are not extracted and not listed as
"remaining"; mention them only as skipped.
- `rodinna historia/dokumenty_sorted/Lagin/1752_09_10-Lagin_Maria-rodny_zaznam.jpg` (the Lagin birth
  record, familysearch copy);
- drawings: images tagged `drawing`, e.g. `Jakub/01 photos scanned/1920/1926/1926-Weiss_Albert-kresba_a.jpg`
  and `_b.jpg` (file names with `kresba`);
- the AI-generated signature image `Jakub/01 photos scanned/1920/1929/1929_00_00-vojdan_135_signature_ai_generated_gemini_flash35.png`
  (tag `signatures`).

**Excluded categories:** `travel card`, `resident permit`, `id card`, `driving license`,
`health insurance card`. Never read, tag, extract or hand these to a worker, even when also tagged
`document`. List them as skipped.

## 3. Review gate

Show one table: item, tags, people, planned skill, target `.md`. Say which items are skipped and why.
Say that the tags are written into the image files (with a backup copy), not into a sidecar. Wait for
the user's go; corrections change the table, not the plan. Nothing is written before the go.

## 4. Write the tags, reindex, extract

1. Write the tags INTO each image with exiftool, the way the user's other files carry them (a genea
   `changes apply` sidecar is not enough: the user's photo software does not show it). First copy the
   image and any `.xmp` next to it to `D:\Foto DB\.genea\backups\embed-<YYYYMMDD>\`. Then read what the
   image and its sidecar already hold (`exiftool -s -G1 -XMP-dc:all -XMP-lr:all -IPTC:Keywords`) and
   merge: keep every existing keyword and field (description, rating, ...), add the new ones, never
   drop one. Write all three keyword fields with the merged list (`-XMP-dc:Subject`, `-IPTC:Keywords`
   one `+=` per value) and `-XMP-lr:HierarchicalSubject` as the user's layout shows:
   `_deni|_dokumenty|<category>` for the category, `_deni|<person>` for each person, plus `_deni` and
   `_deni|_dokumenty`. Check against an existing tagged file of the same kind. Use
   `-overwrite_original -m`. If a sidecar exists and everything in it is now in the image, delete it
   (the backup keeps it); a sidecar left behind would override the embedded keywords in the index.
   If a file fails, report it and carry on with the tags held in the session for that file only.
2. Run `genea --kb "D:\Foto DB" index --no-summaries` so the index shows the new keywords, and check
   them with `select keywords from images`.
3. Extract: invoke the skill planned for each item. Several items: background workers as that skill
   describes (Agent tool, `run_in_background: true`, all in one message, a few items each, none twice;
   each prompt repeats "never overwrite an `.md`, always the `Review status: NOT REVIEWED` line, no git
   commands" and names the person from the tags). The register skill reads its target from the file
   name; if the name and the tagged person disagree, the worker reports it, it does not choose.
4. When all workers have finished, run `genea --kb "D:\Foto DB" index --no-summaries` once more, so the
   new `.md` files are searchable. Same busy/locked rule as in step 1.

## Before saying done

One combined report from what the workers reported (never more): per item the `.md` path written,
doubtful values, and name mismatches; then the skipped excluded files and the "Needs you" files, and any
tag change that failed. Do not run git commands or commit.
