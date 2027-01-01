# Plan: connect another project's output file and keep it current (1 January 2027)

Asked 1 January 2027, 13:55 Seoul time: "check my project, and make a goal so that we can upgrade our program", then "work at least 18 hours in straight". The round runs until 07:56 Seoul time on 2 January (22:56 UTC on 1 January).

## The goal

**Another project's output file (CSV, JSON or JSON Lines) is connected with one command and stays current on its own: a changed row updates its object, a removed row retires it, no old value is left, and an agent asked about it answers with the file's current values.**

Why this goal. This repository's stated use is to join the other projects' results into one ontology that agents and the trading screens read. Those projects write their results as files: a signal document with a dated history, a table of levels, a fund's holdings, positioning keyed by contract. A hands-on trial on master (0c2cc97) with three such files, done before any code changed, found:

- connecting them took about 15 commands and five hand-written pieces (two JSON Schemas, a CSV-to-JSON converter, a pipeline with a derived key and a rename);
- `json-records` stopped with a Python traceback on a CSV file;
- step 9 of [ADDING_A_PROJECT](ADDING_A_PROJECT.md) sent a pipeline without `id` and `display_name` (422);
- nothing refreshed on its own: schedules are records only (decision D6), and pipelines run only when called;
- loading a changed file again without a key left the old rows beside the new ones, and the agent cited a stale support level.

Other goals considered, and why not first:

| Candidate | Why not first |
| --- | --- |
| Better answers from small real models (the 29 December measure: pass rate 0.70 on five cases) | The answers can only be as current as the data; stale objects were the nearer failure |
| A real metric for server-measured models (today a fixed stand-in scores every submission the same) | Useful, but no project feeds models through it yet |
| Automations that fire on their own (E2) | Still a decision that is yours (below); the watcher here is a process you start |
| Paging the asset report (R18) | Changes the report's shape; waits on your decision |
| The financial ontology queue O1 to O5 (branch `codex/financial-ontology-roadmap`) | A research programme with its own benchmark; file sources are what its later steps need to read the other projects at all |

## The measure

Three made-up files of the trial's shape (a JSON signal with a nested series, a CSV of levels, a CSV of holdings), against a real server on this machine, through the command line a person runs: `python oms/measure_file_sources.py --interval 5`.

| Measure | Before (master 0c2cc97, by hand) | Round 1 | Round 2 | Target |
| --- | ---: | ---: | ---: | ---: |
| Commands to connect the three files | about 15 | 4 | **3** | 3 |
| Hand-written pieces | 5 | 0 | **0** | 0 |
| Files current after an edit with no command, watcher on | 0 of 3 | 3 of 3 | **3 of 3** (2.6 to 5.1 s) | 3 of 3 within 60 s |
| Old values left after the edits | 2 of 3 files | 0 | **0** | 0 |
| Agent's answer (`search_objects` over `/mcp`) has the current values | no | yes | **yes** | yes |

Round 2 reached the target, so the bar was raised: **the files our other projects really write**, not made-up ones. `python oms/measure_real_files.py --list files.txt` connects each file to a scratch project and counts, by a reading of its own, the record sets in them (a CSV, a list of objects, objects keyed by name, a table by columns, at the top of a file or one level in) and how many became one object per record. Run on the 179 CSV and JSON files committed in four of our other repositories (read on this machine only; nothing from them is in this repository). Record sets are counted outside configuration files:

| Measure | Round 2 | Round 3 |
| --- | ---: | ---: |
| Files connected with one command and no error | 177 of 179 | **179 of 179** |
| Record sets that became rows | 32 of 107 | **107 of 107** |
| of which objects keyed by name | 0 of 16 | 16 of 16 |
| of which tables by columns | 0 of 57 (55 are one price-bar shape) | 57 of 57 |
| Sources keyed by row position (no columns tell the rows apart) | - | 0 |

First loads run at about 1,000 rows a second on SQLite on this machine (5,000 rows in 5 s; a 26,000-row file in 14 s), twice the first version's speed.

Round 4 raised it once more: **a file a module publishes** (as its GitHub Actions job commits it) rather than one on this machine. `python oms/measure_file_sources.py --published --interval 5` serves the three files from a stand-in for GitHub's contents API and connects them with `add-source --github`:

| Measure | Round 4 |
| --- | ---: |
| Commands to connect | 3 |
| Files current after a new version is published, no command | 3 of 3 (2.6 to 5.1 s) |
| Old values left | 0 |
| Agent's answer current | yes |

Against one real private repository of ours, read through GitHub's API with a token from the environment: the file (8 KB) came in 0.38 s, and asking again with its ETag answered 304 (not changed) in 0.2 s.

### Round 5: small real models asking about the files

Once files load, the question is whether an agent answers from them. `real_model_eval.py --suite files` (Actions > Real model eval, suite `files`) connects the three files, publishes a second version of each, and asks five questions whose answers only the current version holds (the current support level, the funds holding a ticker, a value on a date, the current regime, how many levels). Each model runs on Ollama in GitHub Actions, with native tool calling and with calls written as text ("prompted").

| Model, tool calling | Before (3 runs of each case) | After (10 runs of each case) |
| --- | ---: | ---: |
| qwen2.5 1.5B, native | 0.47 | 0.56 |
| qwen2.5 1.5B, prompted | 0.53 | 0.60 |
| llama3.2 3B, native | 0.80 | 0.86 |
| llama3.2 3B, prompted | 0.47 | 0.72 |
| All four | 34 of 60 (0.57) | 137 of 200 (0.69) |

The rise is probably real but not proven: runs of the same code moved by as much as 0.32 (qwen native: 0.80 on 3 runs, 0.48 on 5), and a two-proportion test on the totals gives p = 0.10, treating every run as independent, which they are not quite. No answer in either set gave a value the file no longer held.

What the fixes were, each from a failure in the traces (tests in `test_small_model_robustness.py`, `test_model_recordings.py`, `test_llm_tool_agents.py`, `test_file_sources.py`):

- **An agent's context showed retired objects** beside current ones (`runtime.build_context_pack`). It shows current objects only; this was a correctness fault on master, found by reading the traces, and `test_file_sources.py` now fails without the fix.
- Calls written slightly wrong are read as what they can only mean: a prompted call one closing brace short; a call that ends a reply after a sentence; `get_object` with `id`, a one-item `object_ids` or a key without its type; `search_around` with nothing to follow (a search of the type); filters written as Python, as JSON a brace short, wrapped as `properties`, `in` with each value as an object, or a list of values for a one-value property.
- Refusals and empty results say what to do: a null filter that found nothing, a link type that is not there, a missing `object_type_id`.
- When the tools are spent, the last request asks for the answer; three of llama3.2's prompted runs had ended with no answer.

What is left is mostly the model: qwen2.5 1.5B often reads a row of another ticker as SPY's or counts rows it imagines, with or without a tool call. The older customer suite did not get worse: with 7 cases and 3 runs of each, this branch answered 57 of 84 (0.57 to 0.76 per model and calling style) and master 0c2cc97, run the same way the same morning, 49 of 84 (0.52 to 0.71).

### Round 6: telling the model what each type holds

The system message now names each object type's properties and the link types between them, or says there are none (`aip_agents._type_lines`). On the same 10 runs of each case the pass rate did not move (140 of 200 against 137 of 200), but the models wasted fewer calls:

| Across the four models, 200 questions | Round 5 | Round 6 |
| --- | ---: | ---: |
| Answers right | 137 | 140 |
| Tool calls | 277 | 230 |
| Refused calls | 60 | 40 |
| search_around calls (the files have no link types) | 33 | 14 |
| Calls naming a link type that does not exist | 22 | 11 |

Fewer calls means fewer model rounds and tokens per answer; it is kept for that, not for accuracy.

### Round 7: tried and taken back

- **The number of objects in an agent's context.** Models answered "how many levels are there" by counting the rows they were shown, so each context pack carried the type's count (from SQL, no rows loaded). On 10 runs the count question scored 0.4, 0.4 and 0.1 on the three setups measured first, against 0.5, 0.5 and 0.0 without it. It cost one query per type on every agent call and did not help, so it was taken back.
- **Reloading a large file**, measured in process on SQLite: a 20,000-row CSV loads in 9.8 s the first time; again with one row changed in 1.2 s; unchanged in 0.13 s. Nothing was changed for this.
- **`watch` as a service**: ADDING_A_PROJECT shows a systemd user unit and what a macOS LaunchAgent needs, so it keeps running without a terminal open.

### Three checks that were still open

- **Postgres.** On PostgreSQL 16 with the migrations run to 0080, `test_file_sources.py` passes all 124 checks (the same file that CI runs on SQLite, pointed at Postgres). A 20,000-row CSV loads the first time in 13.8 s (SQLite: 9.8 s), again with one row changed in 1.4 s (1.2 s) and unchanged in 0.16 s (0.13 s).
- **Files published in our private repositories.** 20 files from six of them (PE_tracking, Swing_Trade_Algorithm, Correlation_finder, trade-decision, Interest_rate_model, smart-money-flows), read through GitHub's API with `add-source --github` into a throwaway platform and counted, nothing copied: all 20 loaded (1 to 1,932 rows, 0.2 to 1.4 s each), none was keyed by row position, and asking again answered 304 for all 20. Three of those repositories commit only test fixtures; their real outputs are not in the repository, so those files stand in for the shape.
- **The screen, by eye.** The Connected files panel was captured in a browser at 1280 and 375 pixels wide, with no files, with 13 files one of which failed its last load, and after a refused connect. Four faults showed and are fixed: on the desktop the Actions cell was a fixed-height flex box, so **Disconnect… was cut off under Load again…**; source names and the refusal were cut to one uppercase line (`CAP_DESKTOP_1280_LEVEL…`, `THE KEY DOES NOT NAME ONE RO`), so thirteen alike names could not be told apart; a refused connect printed its rows as JSON (`[{"row": 2, "error": ...}]`); and `levels_10` sorted before `levels_2`. Now the Source column wraps and keeps its case, the failure names its first row ("row 2, same key as row 1"), the server says the same refusal in words ("row 2: same key as row 1 (ticker AAA)"), and ids sort as numbers read. At 375 pixels the table already stacked each file into a card; it gained a rule between files.

## What was built

1. **File sources** (`oms/app/file_sources.py`, migration 0080). `POST /file-sources` with a file's content makes the source, its type from the columns when none exists, and an object per row; `POST /file-sources/{id}/sync` makes the objects match a new file: changed rows update in place (history kept), new rows are created, rows that are gone are retired (`is_active` false, an `ontology.object.retired` event), rows that come back reactivate, and the same content writes nothing. A file with a repeated key or a value the type refuses changes nothing and names the rows. A type the source made gains new columns and widens changed ones; a type that existed before is never changed.
2. **Retired objects are out of agents' sight.** `runtime._logic_object_query` (34 call sites: agents, Logic, tools) and `search_around` skip them; `get_object` says an object is retired.
3. **The key is found in the file**: `id`; a date column that alone tells the rows apart; otherwise the fewest text columns with the date columns always in them, then whole-number columns, never a decimal; a record keyed by name uses the name; row position only when nothing else works, and the answer says so.
4. **One command per file.** A JSON file that is one record with record sets inside (a list, objects keyed by name, a table by columns) makes a child source for each, loaded by the same command and synced with the parent. A file that is itself records keyed by name, or a table, is read as that table. An unnamed first CSV column (a pandas index) is `index`.
5. **The command line**: `add-source`, `sync-source`, and `watch`, which looks at each connected file every few seconds and syncs the ones that changed. `add-source --github OWNER/REPO/PATH` (a token from `GITHUB_TOKEN` or `GH_TOKEN`, kept on your machine) and `--url` connect a file where a module publishes it; `watch` asks those every minute with their ETag. `json-records` on a CSV now says to use `add-source` instead of a traceback. While the platform does not answer (a restart), `watch` says so once, keeps looking and loads what changed meanwhile when it is back.
6. **A file loads whole or not at all**: the file and its children in one transaction, so a part that cannot be loaded leaves every part as it was, and says which part and which rows. Connecting a file with three record sets runs 81 statements (the first version ran 158), and loading it again 27 (41).
7. **A screen**: Data Onboarding's "Connected files" panel connects a chosen file, lists each source with its rows, key, last load and error, loads a file again and disconnects one.
8. **Agents read files' data more reliably** (round 5 above).
9. **Docs**: "Connect another project's output file" in ADDING_A_PROJECT, and step 9's pipeline body fixed.

## What is yours to decide

- **Run migrations 0071 to 0080 on your own database** (whichever are not run yet). 0080 adds `file_sources`.
- **E2, automations that fire on their own**, is still open. `watch` is a process you start, like the worker; the server's default (D6: schedules do not run) is unchanged.
- **R18**: paging the asset report changes its shape.
- **Secret names**: rename model endpoint and webhook secrets to `MODEL_ENDPOINT_SECRET_<PROJECT>_<NAME>` and `WEBHOOK_SECRET_<PROJECT>_<NAME>`.
- **Branches**: `claude/ontology-interchange` and `claude/tmp-browser-evidence*` can be deleted; GitHub refuses deletes from here.

## Limits

- The server never opens a path or an address: the content comes from the command line or the browser, so keeping files current needs `watch` running on a machine that has the files or can reach the addresses.
- A child source is one level deep: record sets inside a child's rows stay values of those rows.
- Source ids, like object ids, are unique across the platform.
- The key is kept from the first file. A later file that breaks it is refused (and says why) rather than guessed at again; `--key` at connection time chooses another.
