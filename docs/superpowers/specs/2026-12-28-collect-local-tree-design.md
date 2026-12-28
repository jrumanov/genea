# Collect reads the local tree copy

## Why

`genea analysis collect` reads the whole tree from Gramps Web on the Pi, so nothing can be prepared while the Pi
is unreachable. The tree repo (`_family_trees/fam_tree_ged`) already holds a full copy of every configured tree:
`latest_<tree>.gramps` next to `latest_<tree>.ged`, written by every snapshot and genea PR. Collect should read
that copy and need the Pi only where it really must.

## Goals

- Steps that only prepare work run with no network: choosing the documents, writing the reader jobs, storing
  readings (`genea analysis reading`), `genea analysis reread`, and the "waiting for readings" step.
- Collect always reads the tree from the local `.gramps` file, online or not (user decision: local copy always,
  not a fallback).
- Before reading the tree, collect brings the tree repo up to date with a safe `git pull` (user decision), and
  works on without it when that is not possible.
- The step that builds the proposals and the preview needs Gramps Web, Immich and Perlite (user decision). If any is
  unreachable, collect stops before building the preview and asks the user to connect.

## Non-goals

- `apply` and `undo` do not change: they still read and write Gramps Web and keep the "Gramps Web matches main"
  check.
- No automatic snapshot; the pull only fast-forwards, never merges.
- The MCP server, the indexer and other Gramps Web users stay as they are.

## Anti-goals

- A review built on a tree copy that differs from Gramps Web must never reach Gramps Web. (The build-step check
  and apply's existing check both prevent this.)
- Readings must not be marked stale just because the reader returns data a little differently from Gramps Web
  (for example a place name written differently).

## Approaches

1. **A small reader of our own (chosen).** Parse the gzipped Gramps XML into dicts shaped like the Gramps Web API
   objects, behind the three calls collect uses (`get`, `find_by_gramps_id`, `list_all`). Scope, existing citations,
   the Resolver and the person notes code keep working unchanged. Cost: we compute the few derived fields Gramps Web
   adds ourselves.
2. Load the XML with the `gramps` library (already a dependency for apply). Exact raw shapes, but heavy imports,
   the GLib stand-in in every collect run, a slower start, and the derived fields are still ours to compute.
3. Rewrite collect around a neutral tree model. Cleanest in the long run, but it touches scope, citations, places
   and the preview for no gain the user would see.

The user picked 1.

## Design

**Local reader** (new module, e.g. `genea/gramps/local.py`): `LocalTree.open(kb, ged_file)` finds
`<ged path>.with_suffix(".gramps")` under the KB root. If the file is missing, it fails with a clear message
("run `genea snapshot <tree>` and merge it"). It loads people, families, events, places, citations, notes and
sources. Each object becomes a Web-API-shaped dict with only the keys collect reads:

- `handle` (the XML's `_` prefix stripped, matching the Web API handle), `gramps_id`, `change` (int);
- person: `event_ref_list`, `family_list` (from `parentin`), `note_list`, and `profile` with `name_given`,
  `name_surname` and `birth`/`death` dates, written the way Gramps Web writes them;
- family: `event_ref_list`;
- event: `type` (`{"string": ...}`), `date` (Gramps date dict: `dateval`, `modifier`, `quality`, `calendar`, from
  `dateval`/`daterange`/`datespan` and their `type`/`quality`/`cformat` attributes), `place`, `citation_list`;
- place: `title`, `name.value`, and `profile.name` as Gramps Web displays it (including enclosing places);
- note: `text.string`; citation: `note_list`; source: `title`.

`get(kind, handle, profile=False)` returns `(obj, "")`, so callers that unpack an etag keep working.
`list_all(kind, keys)` ignores `keys`.

**Pull** (every collect step, before the tree is read): in the tree repo (`snapshot.repo_of`), if it is on `main`
and clean, run `git pull --ff-only`. Do not pull when the repo is on another branch or has uncommitted changes.
When it is skipped or fails (offline, no fast-forward), warn, e.g. "could not pull (<reason>); using the local copy
as of <short commit>", and go on. A pull never stops collect. When a pull brings tree changes between steps, the
existing stale check deletes the affected readings and asks for them again.

**collect_step** (`collect/run.py`):

1. Read the scope from `LocalTree` every time (first run, waiting, rebuild). Stale detection compares two
   local scopes as before.
2. First run and waiting runs never open a Gramps Web client and never call Immich.
3. Build step (all readings present), before anything is built:
   - Gramps Web must answer, and its export must pass `matches_main` against the tree repo (reuse apply's
     `_repo`/`_exports`/`matches_main`).
   - Immich must answer (it supplies the asset ids for the Immich links).
   - Perlite (`perlite_url_remote`, when set) must answer. Its links are built from settings, but the user wants
     them checked to be live.
   If any of these fails, stop before building the preview with a message that names what is unreachable and asks
   the user to connect (e.g. "Connect to the Pi (Gramps Web, Immich unreachable), then run collect again"). A
   Gramps Web export that differs from main gets apply's snapshot instruction instead. Readings stay on disk,
   nothing is built, and running collect again finishes the step.
   Then build: `ExistingCitations.from_tree`, `_person_notes` and the `Resolver` all run on `LocalTree`.
4. Messages say where the tree came from, e.g. "Tree read from latest_denisa.gramps (local copy)".

**Apply** is unchanged. Its existing `matches_main` check and its per-object `change` checks against Gramps Web
still guard the write. Handles and `change` values from the local copy equal Gramps Web's whenever `matches_main`
holds.

## Verification

- Unit tests on a small `.gramps` fixture: each object kind, the date forms (plain, before/after/about, range,
  span, estimated/calculated, Julian), place display names with enclosing places, and a missing file.
- Collect tests: first run and waiting run with no transport at all (a client call fails the test). The build step
  stops cleanly when Gramps Web, Immich or Perlite is unreachable, or when the export differs from main.
- Pull tests (fake runner): pulls on clean `main`; skips on another branch or with uncommitted changes; a failing
  pull warns and collect goes on.
- Live check, once with the Pi online: for one person per tree, `read_scope` from Gramps Web and from `LocalTree`
  must give equal `TreeScope`s, and the existing-citation and place lookups must give the same results.

## Left to the builder

- Module and class names; how `LocalTree` is cached within one run.
- How the build step tests that Immich and Perlite are reachable (one cheap request each is the expected way).
- Whether the person-notes and citation helpers take a small common interface or duck-type on the three calls.
