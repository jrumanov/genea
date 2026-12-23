# Review preview grouped by record (design)

Status: short design for a small change, awaiting approval. Date 2026-12-23.

## Intent and why

Before `genea analysis apply` writes to Gramps Web, the user wants to see what is changed where and what gets
added, clustered by record (person, family, event) with each citation and note shown under the record it hangs on.
Today the review is a flat list grouped by kind of proposal (Events, Residences, Notes, ...), and the dry-run prints
one line per proposal. During the Vojtech Vojdan run this hid two things: citations written to the person instead of
the event, and tree-line references (`_family_trees/...ged:L...`) ending up inside citations. Both were noticed only
after writing to Gramps.

## Goals

- One preview, drawn from the same plan apply uses, so it cannot disagree with what is written.
- Layout A (chosen by the user): grouped by person / family, events under them, citations under the event they prove,
  notes and person-level citations under the person.
- Every citation and note states what it hangs on: `on PERSON`, `on FAMILY`, `on EVENT <tag>`,
  `on FAMILY EVENT <tag>`, `on CITATION` (the link note of a Genea citation), `on EVENT <tag> (replaced event)`.
- Items already in Gramps are shown as context (grey in HTML viewers, plain in Markdown); additions are marked `+`.
- Totals at the top of each record and for the run. Conflicts shown beside the record they concern.
- A citation that apply will put on the person because of a note is shown as `on PERSON (from note)`.
- Anything that looks wrong is flagged in the preview: a citation or note whose evidence contains a `_family_trees`
  reference, a citation that lands on a person although an event of that type exists, a source that is not in Gramps.

## Non-goals

- No PR that takes follow-up commits (the user decided a good preview is enough).
- No separate HTML page now; the same plan could feed one later.
- No change to what apply writes, to proposals, or to the review decisions (`decide`, `kind`, `withdraw`).

## Approaches considered

1. **Render from the dry-run plan (chosen).** `Resolver.resolve` already reads Gramps and returns, per proposal, the
   record to be written (person, family or event) and the place, source and old event involved. The preview is drawn
   from those targets. Trade-off: needs Gramps Web reachable.
2. Extend the proposals-only `review.md`. Works offline, but cannot show what is already in Gramps, and owner types
   would be guessed and could drift from apply.
3. A separate HTML page. Nicer, but a second renderer to keep in step.

## Design

- New renderer in `src/genea/analysis/preview.py` (name is the builder's call): takes the analysis, the resolved
  `Target` per active proposal (read-only Gramps client, no writes) and returns Markdown.
- Grouping key: the owner record of each target. Under a person: existing events of the person that carry a change,
  then new events, then person notes, then person-level citations. A family has the same shape for family events.
- `genea analysis review <name>` writes this to `review.md` (replacing the kind-grouped layout) and prints it.
- `genea analysis apply` without `--yes` prints the same preview as the confirmation, and `--dry-run` prints it and
  stops. `--yes` still skips the prompt.
- If Gramps Web cannot be reached, `review` falls back to the old offline layout with a one-line notice, so the
  command never becomes unusable.

## My calls (not the user's)

- `review.md` keeps its name and place, so existing habits and the collect-person skill keep working.
- Only existing events that receive a citation or are conflicted are shown as context, not the whole life of the
  person, to keep it short.
- The flagged-problem list is limited to the three checks above.

## Left to the builder

File and function names, the exact Markdown markers, how existing events are matched (same matching as
`Resolver._anchored_event`), test structure (a fake Gramps client like the existing resolver tests).
