---
name: collect-person
description: Use when the user asks to collect, gather or add everything genea holds about one person or one family into the Gramps tree, or to prepare a review with new events, residences and notes for a person.
---

# Collect a person's information into Gramps

`genea analysis collect` does everything that must be deterministic: it picks the documents, compares them with
the Gramps tree, builds the proposals and writes them. Your part is to read each document and answer in a fixed
JSON shape, then show the preview. Nothing reaches Gramps until the user says so and `genea analysis apply` runs.

Run the CLI from this repo: `uv run genea --kb "<kb>" ...`. The user's knowledge base is `D:\Foto DB` (never a
subfolder). Below, `genea` means that whole prefix.

Documents tagged `travel card`, `resident permit`, `id card`, `driving license` or `health insurance card` are
never selected. If one still turns up in a job, do not read it, do not store a reading for it, and do not mention
its content; tell the user its job file name.

## 1. The person

`collect` takes one person: a Gramps id (`I0386`) or a genea id (`tree.ged#@I0386@`); add `--tree <ged>` when the
config maps several trees. If the user gave a name, find the id with the genea MCP `find_person`; ask which one
only if several people fit. For a family, run the loop once per spouse (the spouse families' events are part of
each spouse's run); children get their own runs only if the user asks.

## 2. The loop

1. Run `genea analysis collect <person>`.
   - First run: it prints the counts (selected, other tree, no block, excluded, errors), the jobs folder and
     "Read the jobs, then run collect again." Note the run name it prints first (`<tree>-collect-<id>`).
   - Exit code 3: it lists the job files (`NNN.json`) that have no valid reading. Read them (step 2).
   - Exit code 0 with `# Genea preview:`: go to step 3.
2. For each listed job file, dispatch a reader subagent, **at most 4 in parallel**; start the next as one
   finishes. Give each reader the absolute path of its job file
   (`<kb>\.genea\analyses\<name>\jobs\NNN.json`) and the reading schema below, and ask it to return only the JSON.
   Write each answer to a scratch file and store it with `genea analysis reading <name> <file>`.
   - If it prints errors, send the reader the errors once and store its corrected answer.
   - If the second answer is refused too, stop for that document and tell the user the job file and the errors.
   Then run `genea analysis collect <person>` again (it may ask for more readings if the tree changed meanwhile).
3. Show the printed preview to the user in the conversation, and say in one or two lines how many citations,
   new events and notes it holds and whether it lists problems. No per-document summaries, no commit questions.
4. Apply the user's edits: `genea analysis withdraw <name> <proposal>` drops an item,
   `genea analysis kind <name> <proposal> todo|note` switches a note. Each prints the preview again; show it.
5. Only when the user says it is ready: `genea analysis apply <name> --yes`. It refuses unless the tree repo is on
   a clean, current main and Gramps Web matches it (then run `genea snapshot <ged>`, ask the user to merge that PR
   and `git pull`, apply again). Report the PR link. Undo is `genea analysis undo <name>`, only when asked.

## 3. What to tell each reader

The job file holds `doc` (path, roles of the person in it, matched families, title, page images, Perlite URL),
`text` (the whole .md) and `scope` (the person, their spouse families, and every event of them with a `key`, type,
date and place). The reader reads only the job file and answers with exactly this JSON (all lists may be empty):

```json
{
  "doc": "<doc.path copied from the job>",
  "proves": [{"key": "<an event key from scope.events>", "quote": "<short quote of the document, in Slovak>"}],
  "new_events": [{"owner": "person | family:<F id from scope.families>", "tag": "<GEDCOM tag: BIRT, BAPM, MARR, RESI, OCCU, ...>",
                  "date": "<GEDCOM date like 12 MAR 1880, ABT 1855, or null>", "place": "<town as the document writes it, or null>",
                  "address": "<one line for RESI, or null>", "note": "<what the document says, in Slovak>"}],
  "conflicts": [{"key": "<event key>", "field": "date | place", "document_value": "<the document's value; a GEDCOM date for date>"}],
  "leads": [{"name": "<another person>", "id": "<their Gramps id if the document lists it, or null>", "fact": "<the fact, in Slovak>"}],
  "todos": ["<missing or unclear information about the person, in Slovak>"]
}
```

Rules for the reader:
- `proves`: an event of the scope that this document is evidence for (same event, and date and place agree).
- `conflicts`: an event of the scope where the document gives another date or place. Never also put it in `proves`.
- `new_events`: only events of the person or of one of the listed spouse families that the scope lacks.
- Facts about anyone else go into `leads`, never into `new_events`.
- All text is Slovak. Dates in GEDCOM form. Do not invent keys, owners or tags; use only what the job lists.
- If the document does not concern the person after all (a namesake), answer with empty lists and one `todos`
  line saying why.
