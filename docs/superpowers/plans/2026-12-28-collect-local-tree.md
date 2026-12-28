# Collect Reads the Local Tree Copy — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `genea analysis collect` reads the tree from the tree repo's `.gramps` file (after a safe `git pull`), works
offline up to the build step, and stops before the preview when Gramps Web, Immich or Perlite is unreachable.

**Architecture:** A new `LocalTree` parses the gzipped Gramps XML into dicts shaped like Gramps Web API objects, behind
the three read calls collect uses (`get`, `find_by_gramps_id`, `list_all`), so `read_scope`, `ExistingCitations`,
`Resolver` and `_person_notes` run on it unchanged. `collect_step` pulls the repo, reads `LocalTree` every step, and
runs a connection check (Gramps Web export vs repo, Immich ping, Perlite ping) only right before building proposals.
`apply`/`undo` are untouched.

**Tech Stack:** Python 3.12, `xml.etree.ElementTree`, `gzip`, httpx (Gramps Web client), urllib (probes), pytest,
existing `FakeGramps` fixture.

**Spec:** `docs/superpowers/specs/2026-12-28-collect-local-tree-design.md`

## Global Constraints

- Collect always reads the tree from the local `.gramps` file, online or not; never from Gramps Web.
- The tree file is `kb.resolve_inside(ged_file).with_suffix(".gramps")`; missing → `ToolError` naming the file and
  saying: run `genea snapshot <ged_file>` and merge it.
- Pull: only on branch `main` with a clean `git status --porcelain`; command exactly `git pull --ff-only`. A pull never
  stops collect; skipped/failed → warning `could not pull (<reason>); using the local copy as of <short commit>`.
- First run, waiting runs, `analysis reading` and `analysis reread` never open a Gramps Web client and never call
  Immich or Perlite.
- Build step: Gramps Web must answer and its export must pass `snapshot.matches_main`; Immich must answer (only when
  `immich_key_file` and an Immich URL are set); Perlite must answer (only when `perlite_url_remote` is set). Any
  failure stops before anything is built; readings stay on disk.
- Unreachable message names what failed and asks to connect, e.g. `Connect to the Pi (Gramps Web, Immich unreachable),
  then run collect again.` An export that differs from main gets apply's snapshot instruction instead.
- Every collect step's lines include `Tree read from <file name>.gramps (local copy)`.
- `apply`, `undo`, the MCP server and the indexer do not change behaviour.

## Review Focus

- A `.gramps` file stored uncompressed (plain XML) must load like a gzipped one (snapshot's `same_xml` already accepts
  both) — test in Task 1.
- Handles: strip exactly one leading `_` (Gramps XML prefix); handles that contain `-` (e.g. `_09620456-b433-...`)
  must survive intact — test in Task 1.
- Events with no date, a text-only date (`<datestr>`) or no/unknown place must give `date=""` / `place=""`, not crash
  — test in Task 1.
- A place enclosed by other places must get the same display name Gramps Web gives (`name, parent, grandparent`),
  or every reading citing it goes stale after the first online run — test in Task 1, live check in Task 4.
- Tree folder not inside a git repo: pull warns and collect goes on reading the file — test in Task 2.

---

### Task 1: `LocalTree` reader

**Files:**
- Create: `src/genea/gramps/local.py`
- Create: `tests/fixtures/gramps_xml.py` (test-only writer: FakeGramps-style objects → Gramps XML bytes)
- Modify: `src/genea/collect/scope.py`, `src/genea/collect/build.py`, `src/genea/gramps/resolve.py` (type hints only:
  `GrampsClient` → `TreeReader` where only `get`/`find_by_gramps_id`/`list_all` are used)
- Test: `tests/test_gramps_local.py`

**Interfaces:**
- Produces:
  - `class TreeReader(Protocol)`: `get(kind: str, handle: str, profile: bool = False) -> tuple[dict, str]`,
    `find_by_gramps_id(kind: str, gramps_id: str) -> dict | None`, `list_all(kind: str, keys: str) -> list[dict]`.
  - `class LocalTree(TreeReader)`: `LocalTree.from_bytes(data: bytes, name: str) -> LocalTree`,
    `LocalTree.open(kb: KnowledgeBase, ged_file: str) -> LocalTree` (raises `ToolError` per Global Constraints),
    attribute `file_name: str` (e.g. `latest_denisa.gramps`). `get` raises `GrampsError` for an unknown handle
    (so `scope._place` keeps returning `""`). `list_all` ignores `keys`.
  - `tests/fixtures/gramps_xml.py`: `to_gramps_xml(objects: dict[str, dict[str, dict]], gz: bool = True) -> bytes`
    taking `FakeGramps.objects` (kind → handle → dict).
- Object shapes (only these keys): all: `handle`, `gramps_id`, `change` (int). people: `event_ref_list`
  (`[{"ref", "role"}]`), `family_list` (from `parentin`), `note_list`, `profile` (`name_given`, `name_surname`,
  `birth.date`, `death.date` — first Birth/Death event's `date_text`). families: `event_ref_list`. events: `type`
  (`{"string": ...}`), `date` (Gramps date dict), `place`, `citation_list`. places: `title`, `name.value`,
  `profile.name`. notes: `text.string`. citations: `note_list`, `source_handle`, `page`. sources: `title`.
- Date dict: `{"dateval": [d, m, y, False] (+ [d2, m2, y2, False] for range/span), "modifier": 0 none | 1 before |
  2 after | 3 about | 4 range | 5 span | 6 text-only, "quality": 0 | 1 estimated | 2 calculated, "calendar": 0 | 1
  Julian, "text": ""}` from `<dateval val="YYYY[-MM[-DD]]" type= quality= cformat=>`, `<daterange start= stop=>`,
  `<datespan start= stop=>`, `<datestr val=>`; missing parts are 0.

- [ ] **Step 1: Write the failing tests** in `tests/test_gramps_local.py`:

```python
def test_scope_same_as_gramps_web(client_and_fake):      # FakeGramps objects of test_collect_scope's fixture
    client, fake = client_and_fake
    local = LocalTree.from_bytes(to_gramps_xml(fake.objects), "t.gramps")
    assert read_scope(local, "I1") == read_scope(client, "I1")

def test_plain_xml_loads():  assert LocalTree.from_bytes(to_gramps_xml(objs, gz=False), "t.gramps").get("people", "i1")
def test_handle_prefix_stripped_once():  # XML handle="_09620456-b433-44c7" -> get("events", "09620456-b433-44c7")
def test_dates():  # parametrized: val="1895-09-01" -> date_text "1 SEP 1895"; type="before" -> "BEF 1895";
                   # quality="estimated" -> "EST 1881"; daterange 1880..1890 -> "BET 1880 AND 1890";
                   # datespan -> "FROM 1880 TO 1890"; cformat="Julian" -> "@#DJULIAN@ 1 JAN 1700";
                   # datestr and no date -> ""
def test_enclosed_place_profile_name():  # Hodolany placeref-> Olomouc placeref-> Česko: "Hodolany, Olomouc, Česko"
def test_missing_place_gives_empty():    # event place hlink to unknown handle -> ScopeEvent.place == ""
def test_existing_citations_and_resolver_run_on_local():  # ExistingCitations.from_tree(local).find(url) == (h, gid);
                                                          # Resolver(local).match_place("Brno").handle == "pl1"
def test_open_missing_file(tmp_kb):  # ToolError message contains "latest_x.gramps" and "genea snapshot"
```

- [ ] **Step 2:** Run `uv run pytest tests/test_gramps_local.py -q` — expect FAIL (`ModuleNotFoundError: genea.gramps.local`).
- [ ] **Step 3:** Write `to_gramps_xml` (Gramps XML 1.7.x namespace `http://gramps-project.org/xml/1.7.2/`, elements as
  in the real file: `<people><person handle="_h" change= id=>`, `<name><first/><surname/></name>`, `<eventref hlink=
  role=>`, `<parentin hlink=>`, `<noteref>`, `<events><event>`, `<type>`, date elements, `<place hlink>`,
  `<citationref>`, `<families><family><eventref>`, `<places><placeobj><ptitle><pname value><placeref hlink>`,
  `<citations><citation><page><noteref><sourceref>`, `<notes><note><text>`, `<sources><source><stitle>`), then
  `LocalTree` with `ElementTree`, matching tags by local name so the namespace version does not matter.
- [ ] **Step 4:** Change the type hints to `TreeReader`; run `uv run pytest tests/test_gramps_local.py tests/test_collect_scope.py tests/test_collect_build.py tests/test_gramps_resolve.py -q` — expect PASS.
- [ ] **Step 5:** Commit `feat: LocalTree reads the tree repo's .gramps file`.

### Task 2: Safe pull of the tree repo

**Files:**
- Modify: `src/genea/gramps/snapshot.py` (add `pull_main`)
- Test: `tests/test_gramps_snapshot.py`

**Interfaces:**
- Produces: `pull_main(ged_path: Path, run: Runner = default_runner) -> str | None` — `None` after a successful
  `git pull --ff-only`, else the warning text from Global Constraints. Not a repo → `could not pull (<folder> is not
  inside a git repository); using the local copy` (no commit). Never raises.

- [ ] **Step 1: Write the failing tests** (real git repos with a bare origin, as in `test_collect_apply.env`):

```python
def test_pull_fast_forwards(repo_with_origin):    # origin has a newer commit -> None, local HEAD == origin/main
def test_pull_skips_other_branch(repo_with_origin):  # on branch "x" -> warning contains "not on main", no git pull run
def test_pull_skips_dirty(repo_with_origin):      # uncommitted change -> warning contains "uncommitted changes"
def test_pull_fails_offline(repo_with_origin):    # origin removed -> warning startswith "could not pull (" and
                                                   # contains git rev-parse --short HEAD
def test_pull_not_a_repo(tmp_path):               # warning contains "not inside a git repository"
def test_pull_diverged(repo_with_origin):         # local and origin both committed -> warning, no merge commit
```

- [ ] **Step 2:** Run `uv run pytest tests/test_gramps_snapshot.py -k pull -q` — expect FAIL (`ImportError`).
- [ ] **Step 3:** Implement `pull_main` using `repo_of` and `run`; reason = first line of git's stderr/stdout.
- [ ] **Step 4:** Run the same command — expect PASS.
- [ ] **Step 5:** Commit `feat: pull_main fast-forwards a clean tree repo`.

### Task 3: Connection check before the build step

**Files:**
- Create: `src/genea/collect/online.py`
- Test: `tests/test_collect_online.py`

**Interfaces:**
- Consumes: `genea.analysis.apply._exports`, `genea.gramps.client.open_client`, `snapshot.repo_of`,
  `snapshot.matches_main`.
- Produces:
  - `Probe = Callable[[str], bool]`; `default_probe(url: str) -> bool` — urllib GET, timeout 10 s, any 2xx/3xx/401
    is "answers", `OSError` is not.
  - `check_online(kb: KnowledgeBase, ged_file: str, transport: httpx.BaseTransport | None, run: Runner,
    probe: Probe = default_probe) -> None` — raises `ToolError`. Checks all three before raising, so one message
    names every unreachable service. Gramps Web: `open_client` + `_exports` (any `GrampsError`/
    `CredentialsMissing`/`httpx.HTTPError` = unreachable), then `matches_main(repo, ged_rel, exports)`; a mismatch
    raises the snapshot text (`Gramps Web has changes that are not in main. If a genea or snapshot PR for this tree
    is open, merge it and `git pull`; otherwise run `genea snapshot <ged>`, merge that PR, `git pull`; then run
    collect again.`). Immich: probe `<base>/api/server/ping` for `immich_url` then `immich_url_remote`, either
    answering is enough. Perlite: probe `perlite_url_remote`.

- [ ] **Step 1: Write the failing tests** (reuse `test_collect_apply.env`; probe is a fake recording URLs):

```python
def test_all_reachable_passes(env):           # probe -> True, env.fake.transport -> no exception
def test_gramps_down_names_it(env):           # transport raising httpx.ConnectError ->
                                              # "Connect to the Pi (Gramps Web unreachable), then run collect again."
def test_all_down_one_message(env):           # settings with immich + perlite, probe -> False, transport down ->
                                              # "(Gramps Web, Immich, Perlite unreachable)"
def test_export_differs_from_main(env):       # env.fake.add(...) after the repo commit -> "not in main" in message
def test_unconfigured_services_not_probed(env):  # no immich_key_file, no perlite_url_remote -> probe never called
def test_immich_remote_fallback(env):         # probe False for immich_url, True for immich_url_remote -> passes
```

- [ ] **Step 2:** Run `uv run pytest tests/test_collect_online.py -q` — expect FAIL (`ModuleNotFoundError`).
- [ ] **Step 3:** Implement `check_online` and `default_probe`.
- [ ] **Step 4:** Run the same command — expect PASS.
- [ ] **Step 5:** Commit `feat: collect checks Gramps Web, Immich and Perlite before building`.

### Task 4: Wire it into `collect_step`

**Files:**
- Modify: `src/genea/collect/run.py` (`collect_step`, `_person_notes`, remove `_client`/`_read_scope`)
- Modify: `src/genea/cli/analysiscmds.py:98` (pass `grampscmds.RUNNER`)
- Modify: `tests/test_collect_apply.py` (`_Exports.get("gramps")` returns `to_gramps_xml(self.fake.objects)`; the
  `env` fixture writes it to `tree.gramps`)
- Test: `tests/test_cli_collect.py`

**Interfaces:**
- Consumes: Task 1 `LocalTree.open`, `TreeReader`; Task 2 `pull_main`; Task 3 `check_online`, `Probe`.
- Produces: `collect_step(kb, person, ged_file, transport=None, run: Runner = default_runner,
  probe: Probe = default_probe) -> StepResult`. Order every step: `pull_main` (warning, if any, is the first line) →
  `LocalTree.open` → `read_scope(local, gid)` → existing first-run / waiting / stale logic → only when all readings
  are valid and none stale: `check_online(...)` → build with `ExistingCitations.from_tree(local)`,
  `_person_notes(local, now)`, `Resolver(local, ...)`. `Tree read from <file_name> (local copy)` is in `lines` of
  every state (preview state included).

- [ ] **Step 1: Write the failing tests** in `tests/test_cli_collect.py`:

```python
def test_first_run_and_waiting_need_no_gramps_web(cli, monkeypatch):  # TRANSPORT = MockTransport that fails the test
    # on any request; collect I1 twice -> exit 0 then 3; "Tree read from tree.gramps (local copy)" in output
def test_build_stops_when_gramps_web_down(cli, env, tmp_path, monkeypatch):
    # stored reading, then TRANSPORT raising ConnectError -> exit 1, "Connect to the Pi" in output,
    # readings/001.json still there, store.exists(env.kb, RUN) is False
def test_build_after_reconnect_prints_preview(cli, env, tmp_path, monkeypatch):  # same, then real transport -> preview
def test_pull_warning_does_not_stop(cli, env):    # env.repo has no reachable origin -> "could not pull (" and exit 0
def test_pull_brings_tree_change_marks_stale(...):  # reading proves person:eb; push a change of event eb's `change`
    # to origin's .gramps; next collect pulls it -> "must be read again", reading deleted
```

- [ ] **Step 2:** Run `uv run pytest tests/test_cli_collect.py -q` — expect the new tests FAIL.
- [ ] **Step 3:** Implement the wiring; update `_Exports`/`env` so existing apply and collect tests keep a `.gramps`
  file that matches the fake.
- [ ] **Step 4:** Run `uv run pytest -q` — expect the whole suite PASS (baseline 1500 passed plus the new tests).
- [ ] **Step 5:** Commit `feat: collect reads the local tree copy and needs the Pi only to build`.
- [ ] **Step 6: Live check (needs the Pi; ask the user before running).** With the tree repo pulled and in sync, for
  one person per configured tree (`latest_denisa.ged` I0231, one person of `latest_jrumanovsky.ged` with an enclosed
  place) compare `read_scope(open_client(...), gid)` with `read_scope(LocalTree.open(...), gid)`, and the
  `ExistingCitations.by_url` and `Resolver.match_place` results for that person's places. Expected: equal. Record
  any difference and fix the reader before merging.
