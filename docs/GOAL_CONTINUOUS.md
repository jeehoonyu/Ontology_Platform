# Goal — The backlog does not run dry, and nothing measured goes unowned

Stated 2026-08-29. This goal does not complete.

[`GOAL_STANDING.md`](GOAL_STANDING.md) is the discipline that keeps a claim from outliving
its proof. This is the discipline that keeps the *work* from running out silently — the
other half of the same idea, and the one nothing enforced.

## The finding

`audit_iteration_state.next_step` chooses the next step by a stated ordering, and its own
docstring is careful about what that is worth: it picks the next step *within goals already
stated*, and "never decides what the project should care about; that judgement stays with a
person." When a goal's conditions are all met it prints **State a new goal** and stops.

Every goal in this repository so far was opened because somebody noticed something. That
makes one person's attention the single point of failure for the whole discipline, and it
fails in the worst possible way: **a backlog that has run dry looks exactly like a project
with nothing left to do.** Green checks, an empty next step, and no way to tell the
difference.

It is also unnecessary, because the backlog was already written down and nobody was reading
it. Thirteen ratchets run on every push and each records a number. Six of those numbers are
not zero. Each is a stated distance from a stated target, produced by a check that already
runs. Nobody had ever aggregated them, so four of the six were owned by no condition in any
document — measured every push, reported to nobody, aging without ever becoming work.

## The mechanism

`oms/audit_frontier.py`, the thirteenth check in the pre-push hook.

- **It reports** the frontier: every non-zero ceiling, sorted by distance, and which
  condition owns it. "What should we do next" now has an answer that does not depend on who
  is looking.
- **It gates** one thing: a non-zero ceiling that no open condition names. Owning a gap
  costs one row in a goal document, which is the cheapest commitment this project has and
  the mechanism everything else here runs on.

A threshold is not a distance, and the audit says so: `repeat_ceiling: 6` means no route may
repeat a statement shape more than six times, not that six things need fixing. Reading a
limit as a debt would inflate the frontier with work nobody owes.

**This goal is the owner of last resort.** A gap with no better home lands here, which is
what makes the mechanism self-feeding: the ratchets propose, a person disposes, and nothing
falls through because falling through fails the build.

## The frontier at statement time

| distance | measure | owned by |
| --- | --- | --- |
| 401 | `unscoped_reads_ceiling` | `GOAL_TENANCY_2026-08-27` T2 |
| 75 | `unauthorized_mutating_ceiling` | `GOAL_REPAIR_2026-08-23` R6 |
| 32 | `raw_empty_ceiling` | K2, below |
| 23 | `unrecorded_ceiling` | K3, below |
| 10 | `unprovenanced_ceiling` | K4, below |
| 1 | `ontology_type_coupling_ceiling` | K5, below |

The bottom four were found by the mechanism on its first run. None of them is new work in the
sense of newly created; all four are old measurements that had never been claimed.

## Conditions

| # | Condition | Threshold | Baseline 2026-08-29 | State |
| --- | --- | --- | --- | --- |
| **K1** | Every measured gap is owned by a stated condition | 0 unowned | 6 of 6 unowned when first measured | **Met** — `oms/audit_frontier.py` gates it on every push; all six are now claimed |
| **K2** | Hand-written empty states are replaced by the shared primitive | `raw_empty_ceiling` at 0 | 32 | **Met** 2026-12-13 — the last six sites (Fusion, DataMedia) render through `EmptyState inline`, which now takes an element and a style, or through `Hint`, which wraps it; the scan skips comment lines, so `EmptyState`'s own doc comment is not a site. Ceiling 7 → 0; `oms/test_ui_states_audit.py` |
| **K3** | Every evidence file records the third-party code that produced it | `unrecorded_ceiling` at 0 | 23 of 24 | **Open** |
| **K4** | Every evidence file records the migration head it was taken at | `unprovenanced_ceiling` at 0 | 10 | **Open** |
| **K5** | No UI surface couples to a concrete ontology type | `ontology_type_coupling_ceiling` at 0 | 1 — `frontend/src/workspaces/OntologyManager.tsx` | **Met** 2026-09-23 — the one coupling was `typeof objectType === "object"`, a JavaScript type guard read as an object type named `object`. `coupling_matches` in `oms/audit_extensibility.py` skips a `typeof` operand; `oms/test_extensibility_audit.py` holds both sides; the ceiling is 0 |
| **K6** | No ratchet sits at a ceiling nobody has ever lowered | `unmoved_ceiling` at 0 | 2 of 17: `ontology_type_coupling_ceiling` recorded five times and never fell, `raw_empty_ceiling` twice | **Open** — 2 as measured 2026-12-13: `unrecorded_ceiling` and `unprovenanced_ceiling`, K3's and K4's (needs full git history; a shallow clone reports differently). Earlier: 1 of 17 since 2026-09-23, `raw_empty_ceiling`, K2's, which has since fallen to 0. Measured now rather than asserted. `oms/audit_ratchet_motion.py` reads each ceiling at every commit that touched its baseline and asks whether it ever fell; `oms/test_ratchet_motion.py`; fifteenth check in the pre-push hook |
| **K7** | A completing goal's last condition names its successor | the frontier is consulted before a goal is closed | done by hand today, and only because someone remembered | **Open** |
| **K8** | No ratchet's ceiling stands above what it currently measures | every ceiling equals its measurement | not measured; `unauthorized_mutating_ceiling` stood at 75 while the count had been 71 since before the branch that found it | **Open** — 5 of 27 audits announce an unlocked improvement and 22 say nothing, so the uniform check needs every audit to report its current value in one shape first. 2026-12-13: the three that announced one were locked (`unscoped_reads_ceiling` 235 → 234, `raw_colour_ceiling` 534 → 509, `raw_empty_ceiling` 7 → 0), and `unauthorized_mutating_ceiling` 2 → 0 by fixing what it counted (R6); `audit_style_tokens` only measures 509 with `frontend/node_modules` installed, since vendor stylesheets resolve through it |
| **K9** | The run ledger records only verdicts a check actually reached | 0 fabricated verdicts | `recording()` maps `SystemExit(2)` to FAIL, so an argparse usage error overwrites the last real result; two manual checks were recorded as failing this way | **Met** — `recording()` tags the `SystemExit` that `ArgumentParser.exit` raises and records nothing for it, so a usage error or `--help` leaves the last real verdict in place; a check's own non-zero exit is still FAIL. Changed in its own commit with `oms/test_enforcement_runs.py` |
| **K10** | Statement-repeat regressions are caught when they are introduced, not when the next migration lands | every route at or below its suite-cost baseline at each merge | the census is head-bound, so rounds without a migration go unmeasured; re-taken at 0070 on 2026-12-14, 44 routes repeated a shape more often than the 0069 baseline (three of them 1000 times in one request) and 3 routes it had not seen arrived above the ceiling | **Open** — listed in `docs/suite-cost-regressions-2026-12-14.md`; the baseline was re-recorded at 0070 so the head-bound gate holds, carrying them as named debt to be driven back. 2026-12-22: three of the 44 driven back (health run, jobs summary, notepad render; see the regressions doc). 2026-12-24: two more (stream join processing and Pipeline Builder delivery, the two that needed a design) |

## A ledger that records what did not happen

Two entries in `docs/enforcement-runs.json` said `audit_suite_cost` and
`audit_browser_evidence` had FAILED. Neither had run. Both are `manual` cadence and both take
a required argument -- a suite census, a browser report -- and a loop written to survey every
ratchet for K8 invoked all of them with no arguments at all. argparse exited 2, and
`recording()` maps any non-zero `SystemExit` to FAIL, so two genuine PASS results from
2026-08-24 were overwritten with verdicts nobody had produced.

The records are restored to their last real values. The mapping is not changed, and that is
deliberate: `oms/test_enforcement_runs.py` asserts `SystemExit(2)` records FAIL, so this is a
documented contract rather than an oversight, and rewriting a contract *and* the test pinning
it, in the commit about to be merged, is the move this document keeps warning about. It is K9.

The distinction K9 has to make is between a check that ran and failed and a check that
declined to start. The module's own docstring already argues the first case -- "a check that
crashed is a check that executed and needs looking at" -- and a usage error is the other
thing entirely: the check rejected its arguments and never looked at the tree. A FAIL verdict
claims a gate was evaluated. For these two it was not.

Worth noting what the ledger got right on its own: `validate_external_evaluations` is
recorded FAIL here and PASS on master, and running it in a worktree at master reproduces the
same failure. The old PASS was the stale claim; this run corrected it.

K9 is now closed in a commit of its own. While a check runs, `recording()` wraps
`ArgumentParser.exit` so the `SystemExit` it raises carries a mark. A marked exit -- a usage
error, or `--help` -- records nothing and prints that the ledger was left at its last real
verdict; the exit code is unchanged, so callers still see the usage error. Any other exit is
recorded as before, including a check's own `raise SystemExit(2)` or `return 2`, which
`validate_docs_conformance` and `measure_read_path_bounds` use for real failures. Running
`audit_suite_cost` with no arguments, the exact loop that caused the two false FAILs, now
leaves `docs/enforcement-runs.json` byte-for-byte unchanged.

## K8 caught its author, one commit later

The commit that closed the observability checks lowered the unscoped-read measurement from
364 to 361 and shipped with the ceiling still recorded at 364. Three counts of slack, created
by the person who had just written the condition warning about slack, in the very next commit.

Nothing failed. The audit printed "Ratchet held, and improved: 364 -> 361", the hook passed,
and the gate went on permitting three reads to come back with nothing to show for it. That is
the whole argument for K8 in one incident: re-recording a lowered ceiling is a second,
separate action, and it is the boring half of the work, so it is the half that gets skipped.
It cannot be fixed by remembering harder.

## The slack K6 does not catch

K6 asks whether a ceiling has ever fallen. It does not ask whether it has fallen *far
enough*, and the difference is a gate that is looser than it reads.

`unauthorized_mutating_ceiling` was recorded at 75. The measurement was 71, and had been 71
since before the branch that noticed. Every run in between printed "Ratchet held" and passed,
while quietly permitting four mutating handlers to lose their permission again with nothing
to show for it. The ratchet was not broken and not ignored; it was simply four higher than
the truth, because improving a number and re-recording it are two actions and only the first
is interesting.

That is K8, and it is deliberately not implemented yet. Five audits already print "Ratchet
held, and improved" when they find slack, and the hook could grep for that line tomorrow --
but 22 others say nothing at all, and a gate covering a fifth of the ratchets while reading
like it covers all of them is worse than the gap it papers over. The prerequisite is a
common way for an audit to state what it measured, not a regex over prose that five of them
happen to share.

## The census that read nothing on Windows

Re-measuring `extensibility-baseline.json` on 2026-09-23, the step `audit_iteration_state`
named ahead of the shell and graph goals, lowered its coupling ceiling from 1 to 0 and should
have moved K6 from 2 to 1. The motion census said 2 to 0.

It had read no history. `_history` asked git for `<commit>:docs\<file>`; a tree path takes
forward slashes only, so on Windows every `git show` failed, every ceiling came back with no
versions, and a ceiling with no versions is filed as recorded once and exempt. The audit could
never report an unmoved ceiling on this machine, and it passed every run while it could not.
The path is now built with `as_posix()`, and `oms/test_ratchet_motion.py` asserts that a
baseline committed many times reads back as many versions. With the history read, the census
agrees with the table above: one ceiling unmoved, `raw_empty_ceiling`.

A correction to the commit that recorded this. It said `--set-baseline` in
`audit_extensibility.py` wrote an undated file, and gave the writer its own `provenance`
block. It did not: every audit's command line runs through `enforcement_runs.recording()`,
which dates any baseline the run rewrote and carries its declared life across, and that is
the one place the lesson is kept. Only a direct call to `main()` skips it, and the test that
"proved" the fix made exactly that call. The writer is back to leaving `provenance` alone.

The seven other baselines past thirty days — evidence corpus, check coverage, UI states,
enforcement, iteration state, dependency provenance, object writes — were re-measured the
same day through their command lines. Every ceiling held at its reading. One floor had
slack: `ever_run_floor` stood at 17 while 33 checks had run, and is now 33.

## Non-completion rule

Inherited unchanged, and it applies to this document oddly: K1 is *met* and must stay met, so
this goal is never finished, only held. Progress here is reported as the frontier shrinking,
never as a status word.

## What this deliberately does not do

It does not decide what matters. The ordering is by measured distance, which is a proxy for
importance and a poor one — 401 unscoped reads are not four hundred times more urgent than
one coupled UI file. What it removes is the failure where nobody is *told* the gap exists.
The judgement stays exactly where `audit_iteration_state` left it, with a person.

It also does not create ratchets. A gap only appears here once some check counts it, so the
frontier is bounded by what the project has chosen to measure — and the honest reading of an
empty frontier is not "we are done" but "we are measuring too little." The audit says so in
that case, rather than congratulating anyone.
