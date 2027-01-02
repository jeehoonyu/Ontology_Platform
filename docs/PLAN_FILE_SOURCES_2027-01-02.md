# Plan: link connected files that name each other's rows (2 January 2027)

## The goal

The round of [1 January](PLAN_FILE_SOURCES_2027-01-01.md) connects another project's output file
in one command and keeps it current. Each file becomes a type of its own, and that is where it
stopped: the trade decision for SPY, the chart levels for SPY and the funds that hold SPY were
three islands. Nothing said they were about the same SPY, and `search_around` had nothing to
follow. The larger aim is a trading program that brings the modules together, and a question
that needs two modules is exactly the one that could not be answered.

**Goal.** When one connected file's column names the rows of another (a ticker, a date), the
platform links them, and the links follow the files as they change, so an agent answers a
question that needs two modules' files.

## The measure

1. **Links on real module files.** The 20 files published in six of the owner's private
   repositories (the check of 1 January), connected into one project: every column whose values
   agree with another file's keys is linked (none missed), and no link names a wrong row.
   *Missed* is judged against every column pair whose distinct values are at least half keys of
   the other file, whatever the columns are called.
2. **Links follow the files.** A reload that drops a row removes its links, a new row gains its
   own, the same content changes nothing, and a reload with links stays under 5 seconds.
3. **Questions across two modules.** A new eval suite, `modules`, of five questions that each
   need two files, on small real models, with the links and without them.

## How a link is decided

`oms/app/file_source_links.py`. File B is keyed by one column; file A is linked to B when:

- A has a column of B's key's name, or of the same kind: a ticker (`ticker`, `symbol`, `Sym`,
  `symbolCode`) or a date (by its name, `as_of`, `observation_date`, or because every value is
  one, as pandas writes a date index as `index`). One agreeing value is enough (a signal's one
  `as_of` names that day's rates); or
- B is keyed by a generic name (`key`, as a JSON object keyed by ticker writes it; `index`) and
  A's column is named like a ticker, a code, a name or a date. Then at least two values must
  agree, because one can agree by chance (a file about `A`, a group `A`);
- and in both, at least half of A's distinct values are keys of B. Dates meet on the day.

One link type from a file to another (its first agreeing column: the key's own name, then its
kind, then a ticker, a date, the rest). Two files that each name the other's rows get one link
type, from the id that sorts first. A list inside a JSON file that is one record is linked to
that record. Two files of one type are not linked. The link type's id names what it joins
(`levels__ticker__decision`), so an agent can name it, and an agent's list of types names it.

Links are worked out again inside each load that changed something and inside a disconnect, in
the same transaction. Only link types marked as made from connected files are touched; a link
type made by hand, even between the same types, is left alone. `ONTOLOGY_FILE_SOURCE_LINKS=off`
makes none.

## Results

### 1. Real module files

The 20 files, read through GitHub's API into a throwaway platform (nothing copied): 43 link types.
16 link a list to the one record it sits in; 27 join on values: 3 on fund names among the PE
tracker's 13F summaries, 1 on a ticker (the SPY evidence file to the PE holdings that include
SPY), and 23 on the day (report dates, `as_of` dates and DGS10 observation dates to the daily bars
of the same day).

Against every column pair whose values agree (38 pairs), one was not linked: a file's `symbol`,
`A`, agrees with group `A` of a validation summary keyed by `key`. That is the chance agreement
the two-value rule is there for, so no link was missed and none names a wrong row. Two links
join a backtest's split date to a synthetic test series' bar of that day: true, and of no use
(see Limits).

### 2. Links follow the files

`oms/test_file_source_links.py` (39 checks): a decision file that drops AAPL and gains MSFT
removes AAPL's two links and adds MSFT's one; the same content changes nothing; a disconnected
file's link types go and the others stay; a hand-made link type stays; another project sees none.

Timing on SQLite, a 20,000-row file linked by ticker to a 500-row file:

| | Before links (1 January) | With links |
| --- | ---: | ---: |
| First load | 9.8 s | 11.2 s (20,000 links made) |
| One row changed | 1.18 s | 1.33 s |
| Unchanged | 0.13 s | 0.13 s (links not worked out) |
| The 500-row file, one row changed | | 0.61 s |

### 3. Questions across two modules

`oms/real_model_eval.py --suite modules`: five module files (a trade decision per ticker, chart
levels, fund holdings, a rate signal with its history, daily rates) and five questions that each
need two of them (the call for the stock Fund Beta holds most of; the support level of the stock
with a BUY call; the funds that hold the stock with a SELL call; the 10-year yield on the signal's
`as_of` date; SPY's call and its resistance). qwen2.5 1.5B and llama3.2 3B, each with native and
with prompted tool calling, on GitHub Actions; a run of the same code with
`ONTOLOGY_FILE_SOURCE_LINKS=off` is the comparison each time. Correct answers:

| What the agent had | With links | Without | |
| --- | ---: | ---: | --- |
| Links only (5 iterations) | 37 of 100 | 34 of 100 | no difference |
| `linked` in the context (5 + 10 iterations) | 144 of 300 | 109 of 300 | p = 0.004 |
| `linked` and `linked_from`, lineage left out (10 iterations, three of the four) | 78 of 150 | 52 of 150 | p = 0.003 |

By model, with `linked` in the context (75 answers each): llama native 51 against 28 (p = 0.0002),
llama prompted 39 against 31, qwen native 32 against 34, qwen prompted 22 against 16. Adding
`linked_from` brought qwen along: native 30 against 20 and prompted 25 against 17 of 50, llama
prompted 23 against 15. The fourth, llama with native tool calling, was still running when this
was written; with `linked` alone it had gained the most. p is a two-sided test of two proportions
on answers pooled across cases, which treats the answers as independent; they are not quite.

The question the models miss most is the one that starts from the named side ("the funds that
hold the stock with a SELL call"): 1 to 9 of 10 depending on model and calling, against 0 to 2
without links. qwen 1.5B still invents holdings now and then (a fund holding a ticker it does not).

The other two suites, run with the new context, did not get worse: the three connected files
138 of 200 (140 of 200 in round 6 of 1 January), the made-up customers 51 of 84 (49 and 57 of 84
in the two runs of 1 January).

## What the agent is shown

The first measure showed that links alone changed nothing for these small models: with so few
rows, every row is already in the agent's retrieved context, and the models answered from it
without calling a tool. So the context now carries the links too: each object shows, under
`linked`, the row each of its many-to-one links names (a holding shows the trade decision on its
ticker), and under `linked_from` the first five rows that name it (a decision shows the holdings
and levels of its ticker), each masked as its own type says, and only for types the agent may
read. To make room, a row's lineage is no longer put in front of the model (it is still kept on
the run); if the rows with their links still do not fit the 8,000 bytes, `linked_from` goes
first, then `linked`, before anything is cut.

## At a module's real size: the question picks the rows

The five rows of each file that an agent is shown are the first five, so at a module's real size
(40 tickers, 120 levels, 56 holdings in six funds, 250 days of rates and of the signal's history:
`--suite modules_large`) the rows a question needs are rarely among them, links or not. So the
agent's context now starts from the question: the rows whose values hold the question's words
(`COST`, `Fund Echo`, `SELL`) come first, up to ten of a type, with their links, and the first
rows fill the rest. A word that is one of the type's property names is left out (every row holds
it), and a masked property's value never picks a row. When the context is too long, the links of
the rows the question did not pick are dropped first.

`--suite modules_large`, 10 iterations, correct answers of 50 for each model and tool calling:

| | No links | Links, first rows | Links, rows the question picks |
| --- | ---: | ---: | ---: |
| qwen2.5 1.5B, native | 0 | 1 | 24 |
| qwen2.5 1.5B, prompted | 0 | 3 | 15 |
| llama3.2 3B, native | 3 | 11 | 24 |
| llama3.2 3B, prompted | 7 | 12 | 28 |
| All four | 10 of 200 | 27 of 200 | 91 of 200 |

The question the models still miss is the one whose answer is a maximum ("the stock Fund Echo
holds the most shares of"): the fund's ten rows are shown with their linked decisions, and the
models rarely pick the largest.

Run again with the rows the question picks: the small modules suite is unchanged (76 of 150 for
the same three, 78 before), the three connected files go from 138 to 156 of 200, and the made-up
customers stay at 53 of 84.

## Most and least, and calls written as text

A question that asks for the most or least of a number property ("the stock Fund Echo holds
the most shares of") now gets the rows it names sorted by that property. On the large modules
suite (run 53283554355, 10 iterations, links on) that question went from 1 to 4 correct answers
of 40 across the four combinations. The other four questions, whose context did not change, moved
by up to 7 of 40 between the two runs (91 and 80 of 200 in all), so run-to-run variation is at
least that large and the gain on the one question is not shown to be real.

The run's logs showed why so many calls failed: of 172 calls refused with 422, 62 gave
`search_around` its start ids as text ('["decision:AMD"]', "['decision:AMD']", "[decision:AMD]"
or one bare id), 11 gave filters as Python text lacking its last brace, and 10 compared a number
property with a number written as text ("4.387"). All three are now read as what they can only
mean: the ids as the list, the Python text as the object, the number text as the number (only on
a number property, and only when the whole text is a number). An empty list as text is still
refused, and so is text that is not a number. The measure of this change is in RESULTS-6 below.

RESULTS-6: (filled in after the run)

## The three modules whose real output was untried

Interest_rate_model, smart-money-flows and trade-decision commit only test files, so the check
of 1 January read their shapes from fixtures. With the owner's yes, pandas and numpy were
installed in a throwaway environment to run their own code. Their data sources (FRED, CFTC,
FINRA, Yahoo) cannot be reached from the environment this work runs in, so the modules ran on
their own offline inputs: Interest_rate_model's `publish` on its synthetic world (written out as
FRED csv files), and trade-decision's `call --json` on its test configuration. Smart-money-flows
has no offline path to its `signals` output and was not run.

Both outputs, written by the modules' current code, connect in one step: `rate_signal.json`
(schema 2, with `caution`) as a record with its 442-row history, `rates.json` as a record with its
events, and the trade decision's call as a record with its cautions and evidence. Six link types
are made among them: each list to its record, the signal's `as_of` to its history row, and the
rate events' dates to the signal's history. The values are synthetic; only the shapes are the
modules' own.

## What was built

- `oms/app/file_source_links.py`: the rules above, `refresh` called from a file's load and from
  its disconnect; `GET /file-sources/links?project_id=` lists the link types with their counts.
- `build_context_pack(..., with_links=True, prompt=...)`, used for model-backed agents: the rows
  the question names first (`matched`), and `linked` and `linked_from` on each context object.
- The load's answer, `watch`'s line and the Connected files panel say how many links moved; the
  panel lists the links between files (checked by eye at 1280 and 375 pixels).
- `oms/real_model_eval.py --suite modules` and `--suite modules_large`, and the workflow's
  `links` input (`on`, `off`).
- `oms/test_file_source_links.py`.

## Limits

- One file with a single ticker, matched to a generic key only by what its column holds, links
  nothing: two values must agree there.
- Links join on equal values. A file keyed by two columns (ticker and date) is never a link's
  target; a row that should meet another on ticker *and* date is linked on one of them.
- Dates link any two dated files on the same day, related or not: a split date in one module's
  backtest names that day's bar in another's. Such a link is true, and of little use.
- The question picks rows by the words it shares with their values, not by meaning: "the
  biggest holding" names no row, so the agent still has to find the largest of the fund's rows
  it is shown (at most ten).
- The links are worked out from every row of the project's files on each changed load, which
  is what keeps them right; a project of many large files will feel it.
