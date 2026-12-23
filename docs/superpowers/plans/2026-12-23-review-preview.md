# Review Preview Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Before apply writes to Gramps Web, show one preview grouped by person/family, with events, citations and notes each labelled with the record type they hang on.

**Architecture:** A new `genea.analysis.preview` module resolves every active proposal with the same `Resolver` apply uses (read-only Gramps client), turns each `Target` into labelled items grouped by owner record, and renders Markdown. `analysis review` writes it to `review.md`; `analysis apply` prints it as its confirmation and for `--dry-run`. Offline, `review` falls back to the old layout.

**Tech Stack:** Python 3.12, pytest, typer; the `FakeGramps` fixture (`tests/fixtures/fake_gramps.py`) for tests.

**Spec:** `docs/superpowers/specs/2026-12-23-review-preview-design.md`

## Global Constraints

- Apply's behaviour is unchanged: no change to what is written, to proposals, or to `decide` / `kind` / `withdraw`.
- The preview never writes to Gramps or git (read-only client calls only).
- `review.md` keeps its name and place (`store.analysis_dir(kb, name) / "review.md"`).
- Owner labels, exactly: `PERSON`, `FAMILY`, `EVENT <tag>`, `FAMILY EVENT <tag>`, `PERSON (from note)`, `FAMILY (from note)`, `EVENT <tag> (replaced event)`, `CITATION`. Every Genea citation row is followed, one level deeper, by a note row `on CITATION` holding the links (the note apply writes on the citation); no row when `CitationLinks` gives no note.
- Nothing silent: every object apply creates or modifies is a row: events, places, citations, notes, changes to an existing event (`~ <field>: <before> → <after>`), child links, new people with their birth event. A citation apply will reuse (document already cited elsewhere in the tree) or skip (already on this record) is shown as such, not as a new one. A note is shown as stored (`TODO:` prefix and the generated-by footer included).
- Places: an existing place is written `<name> (<gramps id>)` in the event row; a place apply will create is its own `+ place on EVENT <tag>` row, counted as `+N places`, flagged when an existing place has the same name apart from case and diacritics.
- Additions are marked `+`; items already in Gramps are plain and end with `(in Gramps)`.
- Only events that receive a change are shown as context.
- If Gramps Web is unreachable, `review` falls back to the old kind-grouped layout with a one-line notice.

## Review Focus

- A proposal that cannot be written (source not in Gramps, e.g. an own source title) must show `WARNING: will fail: ...`, never crash the preview.
- A proposal already written or stale must show `WARNING: stale: ...` and the rest of the preview must still render.
- A new place whose name differs from an existing one only by case or diacritics (`Trencin` vs `Trenčín`) must be flagged before apply creates a duplicate.
- A citation whose evidence is a tree file (`.ged`) must be flagged, in every proposal type.
- A citation proposal without `event_type` must be flagged as landing on the person/family.
- `add_person` and `link_child` have no `person_id`; they must not crash grouping.

---

### Task 1: Resolve proposals into labelled groups

**Files:**
- Create: `src/genea/analysis/preview.py`
- Modify: `src/genea/gramps/resolve.py` (add two public helpers on `Resolver`)
- Test: `tests/test_preview.py`

**Interfaces:**
- Consumes: `Resolver.resolve(p, new_people) -> Target` (`Target.reads`, `.old_event`), `Stale`, `citation_page(ref)`, `describe_operation(op, payload)`.
- Produces (in `preview.py`):
  - `@dataclass Item(kind: Literal["event","citation","note","place","change","other"], on: str, text: str, proposal_id: str, flags: list[str] = [])`
  - `@dataclass EventBlock(label: str, existing: bool, items: list[Item])`
  - `@dataclass Group(kind: Literal["PERSON","FAMILY"], gramps_id: str | None, title: str, events: list[EventBlock], own: list[Item])`
  - `plan_preview(resolver: Resolver, proposals: list[Proposal], links: CitationLinks | None = None) -> list[Group]` (groups in first-seen order; never raises for a single bad proposal). Each Genea citation uses `cite = links.cite(ref) if links else Cite(citation_page(ref), None)`, the same call `write._cite` makes.
- Produces (in `resolve.py`): `Resolver.owner_of(payload: dict) -> tuple[str, dict]` returning `("PERSON" | "FAMILY", object)` of `person_id` / `family_id`; `Resolver.describe_event(event: dict) -> str` (public wrapper of `_show_event`); `Resolver.place_label(handle: str) -> str` returning `"<name> (<gramps_id>)"`; `Resolver.similar_places(title: str) -> list[str]` returning `"<name> (<gramps_id>)"` of every existing place whose name equals `title` after `casefold()` and removing combining marks (`unicodedata.normalize("NFKD", ...)`), excluding an exactly equal name.

- [ ] **Step 1: Write the failing tests** in `tests/test_preview.py`. Copy the `fake` / `resolver` fixtures and the `proposal(...)` helper from `tests/test_gramps_resolve.py` (person `I1` has Birth 1881 in Brno; source `Genea` exists). Tests, each asserting on the returned `Group`s:
  - `test_citation_with_event_type_sits_under_the_existing_event`: `add_source_citation {person_id I1, source "Genea", event_type "BIRT", date "1881"}` with `sources=[SourceRef(file="docs/matrika.md")]` → one group `PERSON`, `gramps_id "I1"`, one `EventBlock(existing=True)` whose item has `kind == "citation"` and `on == "EVENT BIRT"`, `text == "Genea: docs/matrika.md"`; `group.own == []`.
  - `test_new_event_carries_its_own_citation_and_note`: `add_event {person_id I1, type "CENS", date "1930", place "Brno", note "x"}` with one source → `EventBlock(existing=False)` with items of kinds `event`, `note`, `citation`, all `on == "EVENT CENS"`.
  - `test_note_sits_on_person_and_its_citation_is_marked_from_note`: `add_note {person_id I1, text "t"}` → `own` holds a `note` item `on == "PERSON"` and a `citation` item `on == "PERSON (from note)"`.
  - `test_genea_citation_is_followed_by_its_link_note`: pass `links` as a stub object whose `cite(ref)` returns `Cite("Matrika Brno 1881", "http://perlite.home/a\nhttp://immich.home/b")` → the citation item has `text == "Genea: Matrika Brno 1881"` and is immediately followed in the same block by a `note` item `on == "CITATION"` whose `text` is the two links; with `links=None` there is no `on == "CITATION"` item.
  - `test_update_event_shows_before_and_after`: `update_birth("1882")` (from the resolver tests) → the existing `EventBlock` holds a `change` item `on == "EVENT BIRT"` with `text == "date: 1881 → 1882"`; a place change reads `place: Brno (P0) → Nitra (new, will be created in Gramps)`.
  - `test_link_child_is_a_change_on_the_family`: `link_child {family_id F1, child_id I2}` (the resolver tests' working case) → the `FAMILY` group's `own` holds a `change` item `on == "FAMILY"` with text `+ child Anna Weiss (I2)`.
  - `test_add_person_shows_the_person_and_its_birth_event`: `add_person {given "A", surname "B", birth_date "1900", birth_place "Brno"}` → the group has an `EventBlock(existing=False)` for the birth event and the place label `Brno (P0)`.
  - `test_note_is_shown_as_stored`: `add_note {person_id I1, text "t", kind "todo"}` → the note item's `text` starts with `TODO: t` and ends with the generated-by footer line from `note_text(...)`.
  - `test_citation_already_on_the_record_is_marked_skipped`: first citation written to the fake person (a citation with source `Genea`, the same page as the proposal's source), then the same proposal → the citation item has `text` ending `(already on this record, will be skipped)`.
  - `test_citation_already_cited_elsewhere_is_marked_reused`: the fake holds a Genea citation with that page on another person → the item ends `(document already cited in the tree, existing citation is reused)`.
  - `test_new_place_gets_its_own_row`: `add_event` CENS with `place "Nitra"` (not in the fixture) → the `EventBlock` holds a `place` item `on == "EVENT CENS"`, `text == "Nitra (new, will be created in Gramps)"`, no flags.
  - `test_new_place_similar_to_existing_is_flagged`: add place `Trenčín` (`P5`) to the fake, `add_event` CENS with `place "Trencin"` → the `place` item has a flag starting `similar place exists:` and containing `Trenčín (P5)`.
  - `test_existing_place_is_labelled_with_its_id`: `add_event` CENS with `place "Brno"` → the event item's `text` contains `Brno (P0)` and the block has no `place` item.
  - `test_ambiguous_place_is_flagged_as_will_fail`: two places named `Brno` → an `other` item with a flag starting `will fail:` and containing `not unique`.
  - `test_family_event_citation_label`: with the `_marriage(fake)` helper from the resolver tests, `add_source_citation {family_id F1, source "Genea", event_type "MARR"}` → group kind `FAMILY`, item `on == "FAMILY EVENT MARR"`.
  - `test_replaced_event_gets_a_note_item`: an `add_event` BIRT with `Conflict(decision="replace")` → a `note` item `on == "EVENT BIRT (replaced event)"`.
  - `test_citation_without_event_type_is_flagged`: `add_source_citation {person_id I1, source "Genea"}` → the item's `flags` contains a string starting `lands on the person`.
  - `test_tree_reference_in_evidence_is_flagged`: sources `[SourceRef(file="tree.ged", line=10)]` on any citation-producing proposal → a citation item whose `flags` has a string starting `tree reference`.
  - `test_unwritable_proposal_is_flagged_not_raised`: `add_source_citation` with `source "Moja matrika"` → one `other` item with a flag starting `will fail:` and containing `not in Gramps`.
  - `test_stale_proposal_is_flagged`: `add_event` BIRT 1881 (duplicate) → flag starting `stale:`.
  - `test_add_person_and_link_child_do_not_crash`: `add_person {given "A", surname "B"}` → a `PERSON` group with `gramps_id is None` and title starting `new person`.

- [ ] **Step 2: Run to verify failure:** `uv run pytest tests/test_preview.py -q` → FAIL (`ModuleNotFoundError: genea.analysis.preview`).

- [ ] **Step 3: Add `Resolver.owner_of` and `Resolver.describe_event`** in `src/genea/gramps/resolve.py` (thin wrappers over `_owner` and `_show_event`; `owner_of` raises `Stale` like `_owner`).

- [ ] **Step 4: Implement `plan_preview` in `src/genea/analysis/preview.py`.** One loop over proposals: find the group via `owner_of` (`Stale` there → group titled by the payload id with a flag; no id in payload → group for `add_person` titled `new person <given> <surname>`, or for `link_child` the family via `family_id`); call `resolver.resolve(p, {})` and catch `Stale` → flag `stale: <reason>`, `ValueError` → flag `will fail: <reason>`; build items from the `Target` per operation:
  - Places (`add_event`, `update_event`): when `target.place_handle` is set, the event text and label use `resolver.place_label(handle)`; when `target.new_place` is set, add a `place` item `on EVENT <tag>` with text `"<title> (new, will be created in Gramps)"` and, if `resolver.similar_places(title)` is not empty, the flag `similar place exists: <labels joined by ", ">`.
  - `add_event`: new `EventBlock(label=<type date place>, existing=False)` with an `event` item, a `note` item if `payload["note"]`, and one `citation` item per source; if the conflict decision is `replace`, a `note` item in an existing `EventBlock` for `target.old_event` labelled `EVENT <tag> (replaced event)`.
  - `add_note`: `note` item `on` owner type, one `citation` item `on <owner> (from note)` per source (citation text `"<document_source>: <cite.page>"`). After every Genea citation item add the `note` item `on CITATION` with `cite.note` when it is not None (an `Item` field `after: str | None` is not needed: keep it as the next list entry and let the renderer indent a `CITATION` row under the row before it). The `.ged` flag is tested on the source `file`, not on the page.
  - `add_source_citation` with `source == resolver.document_source` and no `page`: one `citation` item per proposal source; with other source: one item `"<source>, <page>"`. With `event_type`: put them in the existing `EventBlock` (`label = resolver.describe_event(target.reads["owner"][1])`, `on = "FAMILY EVENT <tag>"` when `family_id` else `"EVENT <tag>"`); without it, in `own` with the `lands on the person/family, not on an event; add event_type to attach it to one` flag.
  - `update_event`: in the existing `EventBlock`, one `change` item per field that differs (`date`, `place`), text `"<field>: <before> → <after>"`, before taken from the Gramps event (`resolver.describe_event` pieces / `_show_date`), after from the payload.
  - `link_child`: `change` item `on FAMILY` in `own`, text `+ child <name> (<id>)`.
  - `add_person`: group titled `new person <given> <surname>`; if a birth date or place is given, an `EventBlock(existing=False)` for the birth event (with place label or new-place row as above).
  - Notes: text is `note_text(payload["text"], payload.get("kind"))` (what apply stores), first line only in the row; citations as above.
  - Citation state: a helper `citation_state(client, owner: dict, document_source_handle: str, cite: Cite) -> Literal["new","reused","skipped"]` in `src/genea/analysis/preview.py` mirrors the first two checks of `write._cite` (same page/notes already on the owner → `skipped`; `write._shared_citation` finds one anywhere in the tree → `reused`, using `client.list_all("citations", "handle,source_handle,page,note_list")` read once per preview). Add a comment in `write._cite` saying the preview mirrors it. `skipped` appends `(already on this record, will be skipped)`, `reused` appends `(document already cited in the tree, existing citation is reused)`; no `on CITATION` note row for either.
  - Every citation item whose source `file` ends in `.ged` gets the flag `tree reference in citation: <citation_page>`.
  - Person title: `"<given> <surname> (<gramps_id>)"` from `primary_name`, falling back to `profile.name_given` / `name_surname`, then the bare id; family title `"<gramps_id>"`.

- [ ] **Step 5: Run to verify pass:** `uv run pytest tests/test_preview.py tests/test_gramps_resolve.py -q` → PASS.

- [ ] **Step 6: Commit:** `git add src/genea/analysis/preview.py src/genea/gramps/resolve.py tests/test_preview.py && git commit -m "feat: resolve proposals into labelled preview groups"`

---

### Task 2: Render the preview as Markdown

**Files:**
- Modify: `src/genea/analysis/preview.py`
- Test: `tests/test_preview.py`

**Interfaces:**
- Consumes: `Group`, `EventBlock`, `Item` from Task 1.
- Produces: `render_preview(name: str, groups: list[Group]) -> str`.

- [ ] **Step 1: Write the failing tests** (build groups by hand, no Gramps):
  - `test_render_nests_citations_under_their_event`: output contains the lines `## PERSON Jan Weiss (I1): +1 events, +0 places, +1 citations, +0 notes`, `- BIRT 1881 in Brno (in Gramps)` and, indented by two spaces below it, `  - + citation on EVENT BIRT: Genea: docs/matrika.md [p-1]`.
  - `test_render_indents_the_citation_note_under_its_citation`: a `citation` item followed by a `note` item `on CITATION` renders the second one as `- + note on CITATION: <links>` indented two spaces deeper than the citation row, in event blocks and in `own`; notes count in the header totals.
  - `test_render_marks_owner_level_items`: a note and a from-note citation under the person render as `- + note on PERSON: ... [p-2]` and `- + citation on PERSON (from note): ... [p-2]`, after all event blocks.
  - `test_render_lists_warnings_at_top_and_inline`: an item with a flag renders `WARNING: <flag>` inline and the first section `## Problems` lists it once; no `## Problems` section when there are no flags.
  - `test_render_header_has_run_totals`: first line is `# Genea preview: <name>`, second `+N events, +N places, +N citations, +N notes in N records`; group headers read `+N events, +N places, +N citations, +N notes` (update the Task 2 header expectation above to this order).
  - `test_render_shows_changes_as_tilde_rows`: a `change` item renders as `- ~ change on EVENT BIRT: date: 1881 → 1882 [p-4]` and counts in the header as `~N changes` (header order: `+N events, +N places, +N citations, +N notes, ~N changes`; update both header expectations above accordingly).
  - `test_render_shows_a_new_place_row_under_its_event`: a `place` item renders as `- + place on EVENT CENS: Nitra (new, will be created in Gramps) [p-3]` inside the event block, with its flag inline.

- [ ] **Step 2: Run to verify failure:** `uv run pytest tests/test_preview.py -q -k render` → FAIL.

- [ ] **Step 3: Implement `render_preview(name: str, groups: list[Group]) -> str`.** Order inside a group: event blocks in first-seen order (existing: `- <label> (in Gramps)`; new: `- + <label>` using its `event` item), the block's items indented two spaces as `- + <kind> on <on>: <text> [<proposal_id>]`, then `own` items. Counts per group header count `event`, `citation`, `note` items. Flags render inline and collect into `## Problems`.

- [ ] **Step 4: Run to verify pass:** `uv run pytest tests/test_preview.py -q` → PASS.

- [ ] **Step 5: Commit:** `git add -u && git commit -m "feat: render the preview grouped by record"`

---

### Task 3: Wire it into review and apply

**Files:**
- Modify: `src/genea/analysis/preview.py` (add `build_preview`), `src/genea/analysis/bundle.py` (`write_review`), `src/genea/cli/grampscmds.py` (`apply`, `_print_plan`)
- Test: `tests/test_analysis_apply.py` (reuse its `setup`, `ctx`, `fake`, `_analysis`, `_update` fixtures/helpers), `tests/test_bundle.py`

**Interfaces:**
- Consumes: `plan_preview`, `render_preview`, `open_client(kb, ged_file, transport)`, `Resolver(client, ctx.kb.settings.gramps_document_source)`, `CitationLinks(ctx.kb.settings, ctx.kb.root)` (passed as `links`, as `apply_analysis` does).
- Produces:
  - `class PreviewUnavailable(Exception)`
  - `build_preview(ctx: ToolContext, analysis: Analysis, proposals: list[Proposal], transport: httpx.BaseTransport | None = None) -> str` (raises `PreviewUnavailable` on `GrampsError` / `CredentialsMissing`)
  - `write_review(ctx, name, transport=None) -> Path` (new optional parameter; existing callers unchanged)

- [ ] **Step 1: Write the failing tests:**
  - in `tests/test_analysis_apply.py`: `test_build_preview_reads_gramps_and_writes_nothing` — with a `_update(...)` proposal and the `fake` transport, the text contains `# Genea preview:` and the person's `(in Gramps)` event, and the fake's object store is identical before and after.
  - `test_build_preview_unreachable_raises_preview_unavailable` — a transport that raises `httpx.ConnectError` → `PreviewUnavailable`.
  - in `tests/test_bundle.py`: `test_write_review_falls_back_offline` — with an unreachable transport `write_review` writes the old layout (`## Events` present) preceded by the line `Preview unavailable (Gramps Web not reachable): showing the proposals only.`
  - in `tests/test_cli_gramps.py`: `test_apply_dry_run_prints_the_grouped_preview` — `analysis apply NAME --dry-run` output contains `# Genea preview:` and no `Evidence:` list; and `test_apply_asks_after_the_preview` — without `--yes`, declining prints `Nothing was written.` and exits 1 after the preview.

- [ ] **Step 2: Run to verify failure:** `uv run pytest tests/test_analysis_apply.py tests/test_bundle.py tests/test_cli_gramps.py -q -k "preview or falls_back or grouped or asks_after"` → FAIL.

- [ ] **Step 3: Implement `build_preview` and `PreviewUnavailable`** in `preview.py`: open the client with `open_client`, create the `Resolver`, `render_preview(analysis.name, plan_preview(resolver, proposals))`, close the client; map `GrampsError` / `CredentialsMissing` to `PreviewUnavailable`.

- [ ] **Step 4: Change `write_review(ctx, name, transport=None)`** in `bundle.py` to use `build_preview` for the active proposals and write that text; on `PreviewUnavailable` write the notice line (exact text above) followed by `render_review(...)`. Update the docstring of the module and of the `review` CLI command help to say the review is grouped by record.

- [ ] **Step 5: Change `apply` in `grampscmds.py`:** replace `_print_plan(plan)` by printing `build_preview(tools, plan.analysis, plan.proposals, TRANSPORT)` (through `_with_tools`); on `PreviewUnavailable` print the one-line notice and fall back to the existing `_print_plan(plan)`. Confirmation prompt, `--dry-run` and `--yes` behave as before.

- [ ] **Step 6: Run the whole suite:** `uv run pytest -q` → PASS (existing `render_review` tests in `tests/test_bundle.py` stay green because `render_review` is kept as the offline fallback).

- [ ] **Step 7: Manual check:** run `uv run genea --kb "D:\Foto DB" analysis review latest_jrumanovsky-person-I0019-be4ade` and confirm the groups, the `on …` labels and `WARNING` lines read as in layout A; then `analysis apply … --dry-run` prints the same text and writes nothing.

- [ ] **Step 8: Commit:** `git add -u && git commit -m "feat: show the grouped preview in review and apply"`
