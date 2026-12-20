---
name: extract-generic-document
description: Use when the user asks to extract, transcribe or write an MD file from a document image or PDF that is not a register (matrika) page or census sheet, such as a certificate, court or office decision, letter, school record, permit, card or newspaper clipping.
---

# Extract a whole document into an MD file

Transcribe the document as written, then add a structured section and an English summary. Register
pages and census sheets have their own skills (`extract-register-record`, `extract-census-record`).

## PDF input (scanned, no text layer)

Find waiting PDFs with `genea scans`. A PDF page is not an image the Read tool can show at full
resolution, so render it first: `genea render-pdf <pdf> <folder in the scratchpad>` writes `page-001.png`,
`page-002.png`, ... Use one fresh folder per PDF (`<scratchpad>/<pdf stem>/`) and read only the paths the
command printed. Read every page image (step 1 below applies), then write ONE `<pdf stem>.md` next to
the PDF with the pages in order under `### Page N`. Write nothing else into the knowledge base. One
worker per PDF (a few short PDFs per worker at most).

## Several documents at once

Group parts of one document (`_a1`/`_a2`, `a`/`b`, `_1`/`_2`) and skip images that already have an
`.md`. Then start background workers (Agent tool, `run_in_background: true`, all in one message), a few
documents each, none twice. Each worker prompt: invoke this skill, give the exact file names, repeat
"never overwrite an `.md`, always the review line, no git commands", and ask for a short report per
document (path, language, doubtful values). Report to the user only what workers reported.

## Steps

1. **Read at full resolution.** The Read tool downscales large scans. For TIFFs, small print or
   handwriting, crop or convert with PIL (`Image.MAX_IMAGE_PIXELS = None`) into the scratchpad and read
   the pieces. Note the language(s) of the text.
2. **Write the MD** next to the image, same name with `.md` (parts of one document: one file named
   after the first part without its suffix, pages in order under `### Page <suffix>`). Never overwrite
   an existing `.md`: show the difference instead.

## MD content, in this order

1. **Header line**: document type, issuer, place, date. Directly under it, with a blank line before and
   after, this exact line:
   `Review status: NOT REVIEWED (machine transcription, check every value against the image)`
2. **`## Transcript`**: the full text as written, in the original language, line breaks and spelling
   kept, nothing corrected or modernized. Doubt: `[?]` after the word; `[illegible]`; `[...]` for damage.
   Non-text elements in italic brackets: `*[stamp: ...]*`, `*[signature]*`, `*[handwritten: ...]*`,
   `*[margin: ...]*`. Include letterhead, reference numbers, stamps and handwriting.
3. **`## Structured data`**: in the original language of the document (field names too; for a mixed
   document, the main language). One line per field, only what the document states, original form
   kept. Use the fields that apply: type, issuing authority, place, date, reference number, subject,
   people with role (named person, parents, spouse, witness, signer, official), birth / marriage /
   death data, addresses, occupation, amounts, legal basis, decision, stamps and seals. Skip a field the
   document does not give; never infer from outside knowledge.
4. **`## Summary`**: two to four sentences in English: what the document is, who it concerns, what it
   decides or certifies, and its date. Always English, whatever language the user writes in.
5. **`## Translation`**: only if the document language is not Slovak, Czech, German or English
   (Hungarian, Latin, Polish, Yiddish, Hebrew and so on). Keep names, places and `[?]` marks as in the
   transcript, same order as the transcript. Omit the section otherwise.
   - **Hungarian or Latin text** (including Hungarian/Latin archive notes, stamps and dockets on the
     same document): translate the WHOLE text, not a summary, into both English and Slovak, under
     `### English` and `### Slovensky`. Include witness lists, signatures, dockets and archive notes.
   - Other languages (Polish, Yiddish, Hebrew and so on): a complete English translation only.

Tables (grade lists, columns): pad every cell so the pipes line up in the raw text, with a
`| --- | --- |` separator row padded to the column width (`| Polrok    | I.  | II. |`).

Style follows the existing MD files in `rodinna historia/dokumenty_sorted`: plain Markdown, no
commentary about the source beyond the bracketed notes.

## Review flag

Every file is a machine transcription and carries the review line above. A human replaces it with
`Review status: reviewed by <name>, <YYYY-MM-DD>`. Never write "reviewed" yourself and never change a
flag a human set; if asked to edit a reviewed file, keep the flag and tell the user which values you
changed. Find waiting files: `grep -rl "Review status: NOT REVIEWED" <folder>`.

## Tag block (mandatory)

Directly under the `Review status:` line (blank line before and after) add a machine-readable block so the file can be
searched by person, place and type. Format and rules: `docs/superpowers/specs/2026-12-20-md-tag-block-design.md`.

```
Doc type: <type from the list>
Event: <kind> <ISO date> [@ <place id>]
People: "<Name as written>" (<role>[, target]), ...
Places: "<Place as written>" (<role>)
Source: <archive / fond / book, page, entry>
```

- `Doc type` is required and must be an image tag from the vocabulary (`genea tags vocab` lists them; the
  built-ins are birth/marriage/death certificate, census, letters, school record, postcard, newspaper, military record,
  land ownership, curriculum vitae, name change, adoption, divorce, court hearing, taxes, requests, nobility,
  restitutions, foster care, work related; others once the images carry the tag). Never a type that is no image tag, never an identity document.
- Roles: child, father, mother, spouse, groom, bride, godparent, witness, priest, registrar, informant,
  deceased, sender, recipient, resident, other. Exactly one role per person.
- Write persons and places as quoted names. NEVER invent a tree id (`I0123`): linking to the tree is a
  separate reviewed step.
- List only people named in the target's own entry; flag the target with `target` (both spouses for a marriage).
- Dates ISO: `1887-03-04`, `1887-03`, `1887`, `~1887`; the transcription keeps the date as written.

## Before saying done

- Transcript is complete and matches the image; doubtful readings are marked, not smoothed over.
- Structured data repeats only transcript facts; the summary adds none.
- Review line present; Translation section present only for languages outside sk/cs/de/en; Hungarian and Latin have the whole text translated into both English and Slovak.
- Tell the user: path written, document language, doubtful values, anything inconsistent inside the
  document (for example two different years for the same event).
- The tag block is present, `Doc type` is from the list and no tree id was invented.
