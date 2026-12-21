# Write-back PR that shows only what genea added

Status: implemented, live check pending (2026-12-21). Extends `2026-11-05-gramps-web-writeback-design.md` and
`2026-11-07-person-info-collect-design.md`.

## Intent and why

The nightly `genea snapshot` PR is easy to review: one commit, only the `.ged` (and `.gramps`), only what changed in
Gramps Web. The write-back PR is not. Review PR #16 of `fam_tree_ged` held a `.md` bundle and a `.diff` file (a diff of
a simulated `.ged`, stored as a file). The simulation shows things `apply` never writes: `GENEA vN p-N` marker notes
that repeat every change, `@GENEA1@` placeholder people, and unrelated context lines. The user could not tell where
the changes came from, and what they reviewed was not what would land in Gramps.

Goal: the user reads a plain-text review in the Claude conversation, adapts it there, and then sees a PR that is a real Gramps Web export, differs from
main only by genea's writes, and says which proposal made which record.

## Goals

- The review is a plain-text file shown in the Claude conversation. There is no review PR and no `.ged` diff.
- The write-back PR has the same shape as a sync PR: the real export, nothing else, no "before" commit.
- No comments or marker notes in the `.ged`. Evidence is a `SOUR` citation, facts are events/people/families.
- Every changed record in the PR traces back to a proposal, and anything that does not is listed.
- A check that what Gramps Web exports is what genea meant to write (the "1:1" question).

## Non-goals

- Changing the nightly sync PR (it keeps its own HEAD-line noise).
- Removing `build_iteration` and the GEDCOM-copy simulation. They stay for analyze/propose; review and apply stop using
  them.
- Per-folder or per-archive sources (a later option, see Approaches).
- Writing to Gramps from MCP (still CLI only).

## Anti-goals

- A PR that mixes the user's own Gramps edits with genea's writes.
- Any text in the `.ged` that tells a reader "genea wrote this" instead of a citation.
- Creating Gramps sources automatically.

## Approaches considered

Review shape (user chose B, 2026-12-21, then dropped the review PR the same day):
- A. Write first, review the real export after; `undo` if wrong. Simplest, but writes before approval. Rejected.
- B1. Plain-text review in a review PR, real export PR after. Rejected by the user: a second PR for a text file.
- **B2. Plain-text review shown in Claude, the user adapts it there, then `apply` straight away; one PR, the real export.** Chosen.

Where observations that are not facts go (user chose, 2026-12-21):
- Citation with a short finding in `PAGE`; keep doubts out of the tree; notes. Chosen: two kinds of note. A `TODO:` note
  on the person only when genea is unsure or something is ambiguous; every other note is a general note.

Which `SOUR` a document-based fact cites (user chose 1, 2026-12-21):
- **1. One catch-all source, titled `Genea` (the user created it in Gramps), document in `PAGE`.** Chosen.
- 2. A folder-to-source map in the config, with the catch-all as fallback. Possible later; nothing written changes.
- 3. The document's own archive. Too much for now.

## The design

### What gets written (changes to `write.py` and the resolver)

- Gramps holds only archive-level sources, so a citation is source `Genea` plus `PAGE` = the document reference as
  `Source.cite()` gives it today (the file path, with the page where there is one). The source title is the config key
  `gramps_document_source`, default `Genea`. The resolver matches it exactly and never creates it; if it is missing the
  write fails before any request with "source 'Genea' not in Gramps; add it there".
- `add_event`, `update_event`, `add_person`, `link_child`: unchanged, except the trailing `Source:` text line is no
  longer put into the event description or note. Each source of the proposal becomes a citation (source `Genea`, `PAGE`
  = the document) on the created or updated event, person or family. A citation with the same source and `PAGE` that
  the owner already has is not added twice. `add_person` puts the citation on the new person only, not on its Birth
  event.
- `add_source_citation`: as today; it keeps requiring an explicit `source` (the `Genea` default is not built).
- `add_note` has a `kind` in its payload: `todo` or `note` (default `note`).
  - `todo`: only when genea is unsure or something is ambiguous (unverified parentage, a year the register does not
    give). Written as `TODO: <text>` on the person (or family).
  - `note`: everything else, such as a finding ("1802: listed as head of family ..."). Written as the plain text.
  - The text is in Slovak, as is everything else genea writes into Gramps (event descriptions, `TODO` text), except the
    closing line below, which stays English. The code does not translate: the proposer writes Slovak, and the
    `collect-person` skill and proposer prompt say so. The `TODO:` marker stays English so it can be searched (my call).
  - Neither has a `Source:` line; the proposal's sources become citations on the same owner.
  - Both end with one short closing line after a blank line: `Generated by genea from the knowledge base.` (user's
    request; exact wording is my call). It is the same fixed line for every note, with no date, proposal id or `GENEA vN`.
    The duplicate check (does the owner already have this note) compares the text without that line.
  - Existing proposals without a `kind` are general notes. Doubt-type notes already proposed (like p-1 and p-9 in #16)
    are not detected; the proposer and the `collect-person` skill set `todo` for new ones, and the user can change a
    kind in the review.
- No marker notes and no per-proposal provenance text. The only provenance in the `.ged` is the closing line of notes
  and the `Genea` citations.

### Review (plain text, in Claude)

- `genea analysis review NAME` builds the analysis and writes `review.md` in the analysis folder under `.genea`. It
  opens no PR and touches no git repo. Claude shows the file to the user in the conversation.
- The `.md` lists each proposal in plain words, exactly what `apply` will write: the record (event, person, family,
  `TODO` or general note, citation), its owner, its fields (type, date, place, description), the citations (source `Genea`,
  `PAGE`), the rationale, and for a conflict the options keep, replace, both.
- The user adapts in the conversation: "drop p-3", "p-5 keep". Claude does it with `withdraw` and a new
  `genea analysis decide NAME <proposal> keep|replace|both`, then says "ready". `apply` follows. The review file is
  regenerated from the proposals after each change, so what the user last saw is what is written.
- Removed: `open_review`, `push_snapshots`, `read_from_branch`, the review branch/PR bookkeeping on the analysis, and
  the `genea-review` folder.

### Apply and the PR

1. `apply` builds the plan from the stored proposals (withdrawn ones skipped, conflict decisions applied) and prints it.
2. Precondition, before any write: the tree repo is on a clean, current main (as today) **and** the Gramps Web export
   equals main (same comparison as `snapshot_only`: ignoring the HEAD record and line endings, and the `.gramps` when
   enabled). If not, it stops and says "Gramps Web has changes that are not in main: run `genea snapshot <ged>`, merge
   that PR, `git pull`, then apply again." This replaces the "before" commit, so the PR cannot contain the user's own
   edits.
3. It writes to Gramps Web, then re-exports.
4. It opens one new PR from main: branch `genea/<date>-<name>`, one commit, title `[<tree>] genea: <name> (N changes)`,
   files `latest_*.ged` (and `.gramps` when enabled). In the committed `.ged`, the HEAD record is main's own, so the
   diff has no export date, time or `FILE` lines.
5. `undo` uses the same precondition and the same PR shape.

### PR body: proposal to records

For each written proposal: id, what it is in words, the Gramps ids of the records it created or changed, the rationale,
the citations. Then a **Check** section (below). Stale and failed proposals are listed as today.

### The 1:1 check

After the re-export, compare main's `.ged` with the new one, ignoring HEAD.
- Expected changed records: the gramps ids of every object the written proposals created or updated (from the write
  log), plus their owners.
- Every expected record must be in the export; every changed record must be expected.
- Records changed but not expected go under "Changed but not written by genea" in the PR body and in the terminal. With
  the precondition in step 2 this list should be empty; if it is not, something else is writing to Gramps Web, or the
  export differs from a plain copy in a way we did not know.
- A `CHAN` date change on a touched record is expected and not reported.

### Live checks (extends Task 9 of the write-back plan)

First real write on one test person, then in order: Check section is empty; the `PAGE` of a citation appears as
`3 PAGE <document>` under `2 SOUR` in the `.ged`; place and family-link behaviour (the existing open points); Sync
add-on shows the change in desktop Gramps. Write down anything that differs.

## Constraints

- Gramps Web is the only master; apply and undo remain CLI only.
- The GED export drops note links; `link_notes` keeps patching them in from the `.gramps` XML, which also applies to the
  `TODO` and general notes.
- Windows, git, `gh`; one commit per PR, squash-only merges.

## My calls (please check)

- Keep main's HEAD record in the write-back `.ged` (instead of normalising the diff afterwards).
- No review PR at all (user's decision). The PR body does not mention what the user dropped or decided in the review
  (user's decision).
- Refuse `apply` when Gramps Web differs from main, instead of adding a "before" commit.
- add_note gets a `kind` (`todo` or `note`); a missing kind means a general note.
- Config key name `gramps_document_source`.

## Left to the builder

- Exact wording of the `.md` and the PR body, and whether `review.md` is also reachable by the MCP `read_analysis`.
- The data structure for the expected-record set in the 1:1 check.
- Test fixtures (`tests/fixtures/fake_gramps.py` needs citations with `page`, and an export that reflects them).
- The proposer prompt and the `collect-person` skill text: when to set `kind: todo`. A command or review edit to change
  a note's kind (alongside `decide`).
