# Goal — Repair, in the order the code allows

Stated 2026-08-23 on `phase-00-enforcement`, after an external read of the tree at `000e50f`.

This goal is subordinate to [`GOAL_STANDING.md`](GOAL_STANDING.md) and continues
[`GOAL_2026-08-13.md`](GOAL_2026-08-13.md), whose C1 is still blocked. It does not restate
the tiers in [`GOAL_2026-08-03.md`](GOAL_2026-08-03.md); it names the defects standing
between the code and the claims already made about it, and orders them by dependency rather
than by severity, because three of them cannot be done correctly before another one is.

## The finding

The verification discipline here is better than the code it verifies, and the gap is not
where the documents assume. `GOAL_2026-08-13` found that the enforcement layer had never
run, and built the pre-push hook as the reachable substitute for a CI runner that billing
will not provision. That was the right move. What nothing checked afterwards is whether the
substitute runs.

It did not. `scripts/hooks/pre-push` was tracked mode `100644`, and git skips a
non-executable hook with a hint rather than an error. The only installer was
`scripts/install-hooks.ps1`. And the hook resolved `${PYTHON:-python}`, where `python` is
not a command on a stock macOS or a modern Linux. Three independent reasons, each silent,
each producing a clone on which the nine ratchets enforced nothing — and none of them
visible to a test that read the hook's contents rather than its mode.

The same shape appears one level up, in the gate that was built specifically to stop Tier A
being asserted rather than computed. `audit_tier_a.py` has eight sub-condition checkers.
Two of them — `check_alembic_postgres` and `check_images` — are single `return` statements
that emit `unavailable` unconditionally and inspect nothing. Since `unavailable` is not a
pass by that gate's own rule, **Tier A cannot be claimed by any amount of work**, on any
machine, with any infrastructure present. The commit that introduced it is titled *"Compute
Tier A instead of asserting it"*; it computes six of eight and asserts the other two.

Both are the same defect the standing goal exists to catch, applied to the layer that does
the catching: a mechanism whose silence is indistinguishable from its success.

## What is now true on a POSIX clone

Measured 2026-08-23 on macOS 15 (arm64), Python 3.12.13, Node 25.8.0, from a fresh clone:

| Thing | Before | After |
| --- | --- | --- |
| `scripts/hooks/pre-push` tracked mode | `100644` — skipped by git | `100755` |
| POSIX installer | none | `scripts/install-hooks.sh` |
| Interpreter resolution | `${PYTHON:-python}` — not a command here | venv, then `python3.12`, then `python3`, then `python`, and it says which it took |
| Hook checks passing | 0 of 9 — the hook never ran | **9 of 9** |
| Missing-dependency reporting | `FAIL`, beside real regressions | `unavailable`, counted apart, still blocking |
| `oms/verify.py --fast` | not runnable — no interpreter with the pins | **19 of 19 in 0.1 min** |
| `npm run build` | not runnable — no Node | typecheck and production build clean |
| `npm audit --omit=dev --audit-level=high` | not runnable | 0 vulnerabilities |
| `audit_tier_a.py --deep` | 5 met, 1 unmet, 2 unavailable (2026-08-18) | 4 met, **0 unmet**, 4 unavailable |

The Tier A movement is a re-measurement, not progress: `--deep` was not run on 2026-08-18,
and the sub-condition recorded `unmet` there — the browser matrix — now reports
`unavailable` because no browser report exists at this head on this machine. Nothing
regressed from `met`. The number to read is `0 unmet`.

Docker's CLI is installed here at 28.4.0 and its engine is not running, so the compose
sub-condition remains genuinely unavailable — but it would remain unavailable with the
engine running, because `check_images` never looks.

## Conditions

Ordered by dependency. R3 is the keystone: R4 and R5 are wrong to attempt before it, and
R6 and R9 must ship their measurement before their fix or the fix is unrecordable.

| # | Condition | Threshold | Baseline 2026-08-23 | State |
| --- | --- | --- | --- | --- |
| **R1** | The enforcement hook executes on a clone that is not Windows | 9 of 9 checks run | 9 of 9, tracked mode `100755` | **Met** — `oms/test_hook_installable.py`, 43 assertions; reverting the mode fails it |
| **R2** | A CI run provisions a runner and executes at least one step | >= 1 completed run | 0 of 69 | **Met** — 2026-08-25. Runners provision; jobs execute 9 to 25 steps against 0 for all 69 runs before. The repository was made public, so hosted runners are free and unmetered |
| **R3** | Every `ObjectInstance` write passes one chokepoint that validates and records a change event | 7 of 7 sites | 4 of 7 validated, 5 of 7 recorded a change | **Met** — 7 of 7, ceiling 7 -> 0. `oms/audit_object_writes.py` fails the build on a new direct construction; `oms/test_object_writes.py`, 26 assertions |
| **R4** | Declared property constraints are enforced on write | 6 of 6 kinds | 0 of 6 — `enum`, `pattern`, `minimum`, `maximum`, `min_length`, `max_length` stored, never checked | **Met** — 6 of 6, plus the two halves that made the fix inert: `base_type` is read where `type` is absent, and an archived property is no longer enforced. `oms/test_property_constraints.py`, 41 assertions |
| **R5** | Valid time is implemented, or withdrawn from the API and the README | no unproven claim | `valid_to` hardcoded `None`; `valid_from` never supplied by any caller | **Met** — implemented. Intervals close, `valid_from` is a caller's business time, and a correction makes the two axes disagree. `oms/test_valid_time.py`, 12 assertions |
| **R6** | Authorization coverage is measured, ratcheted, and falling | `unauthorized_mutating_ceiling` at 0 | 42 modules with zero `require_permission`; no ratchet existed | **Met** 2026-12-13 — `unauthorized_mutating_ceiling` **0**. The last two: `POST /ontology/validate-api-name` now requires `view` (it writes nothing), and the inbound listener receiver is counted as authorized by its sender's secret, which the middleware now lets through for exactly that method and path (see "The inbound receiver under oidc"). Earlier: 282 -> 23 -> 16 -> **11**: a0e9c65 (2026-09-02) took `platform_core`'s seven handlers, and 8195e11 (2026-09-23, R15) the five cipher handlers. 38 routers mounted, `main`'s 23 gated per-route. The four added last were never considered: `ROUTER_PERMISSIONS.get(name, [])` mounted them with no gate at all |
| **R7** | Every Tier A sub-condition is computed rather than asserted | 8 of 8 | 6 of 8; `check_alembic_postgres` and `check_images` were constant returns | **Met** — 8 of 8 compute; `oms/test_tier_a_computed.py`, 47 assertions; reintroducing either stub fails it. Compose now renders here, and the postgres chain names what it needs |
| **R8** | No claim in the documentation lacks an implementation behind it | 0 | 6 named | **Open** — 4 of 6 closed: `AgentStudio.py` and `ontology_value_types` removed, and the `/system/migrations` fabrication replaced (2026-12-25, plan C2): it reports the Alembic head read by `ScriptDirectory`, the database's `alembic_version` revision, whether they match, and `state` (`current`, `different`, `unversioned`, `unknown`); a stamped database at another revision now answers WARN. `current_version`/`expected_version` are kept as integers and documented as the length of the migration-record list, not the schema. The three create_all fixtures stay green because an unstamped database reports `unversioned` and is judged by the schema check, rather than passing on a constant (`oms/test_system_migrations_head.py`, 25 assertions). The `action_outbox` status transition is closed too (2026-12-28, plan G4, no migration): a row lists, when it is written, the live webhook deliveries its action owes (a webhook side effect naming a live webhook of the project, and the `action.executed` event that `POST /actions/execute` pushes to each live webhook an active subscription points at) and its status follows them: PENDING while one is owed, DELIVERED when every one has landed or at once when there are none (a `url`-only side effect or a webhook that is not live still sends nothing; the row says `in_app_consumers: 0`), DEAD_LETTER with the last error when one gives up, back to PENDING when that delivery is redelivered. The table has no time or error columns, so `delivered_at`, `failed_at`, `error` and each consumer's state are kept in `payload.delivery`; the webhook worker moves the row in the commit that records each attempt (`app/action_outbox.py`). `POST /actions/execute` answers `outbox_status`, `POST /ontology/action-types/{id}/execute` now names its `outbox_event_ids`, and `GET /actions/outbox/{outbox_event_id}` (`view` in the row's project, another project's row answers 404) reads the state without the parameters (`oms/test_action_outbox_delivery.py`, 57 assertions). Not covered: the Debezium connector reads the table outside the app and is not tracked, and a row written before this change has no consumer list and keeps PENDING. Still open: the P0 witness decision for the shadowed interface check, and the schedule endpoints |
| **R9** | No release gate decides on a hash-derived metric | 0 gates | 1 — `_evaluate_submission_checks` thresholds `sha256(objective_id:algorithm)` | **Met** 2026-12-25 (plan A4, migration `0075_model_artifacts`). Since D5 (migration 0073) an automatic check on hash-made metrics, marked `metrics_source: "placeholder"`, stays pending and blocks release; it decides only on measured numbers: the latest stored evaluation, or metrics training measured itself. Training on a dataset with a target now fits a model in plain Python (`app/model_adapters.py`: least squares linear regression with a small ridge term, logistic regression by Newton steps, one-vs-rest for more than two classes, standardized numbers and one-hot text) and measures it on a seeded held-out quarter; a submission may instead name its own HTTP model endpoint (`model_endpoint`, token from the environment variable `secret_ref` names, URL checked as the model gateway checks it), measured on the training rows. Server-side evaluation, deployments and ModelOps monitors predict with the submission's own model, so two models on one dataset score differently and the gate passes one and fails the other (`oms/test_model_fitting.py`, 72 checks). What is left: `_pseudo_metric` still writes placeholder metrics for a submission that declares no model (no dataset, under 10 rows, or data that cannot be fitted; `model_artifact.reason` says which), and such a submission still predicts with the deterministic stand-in, which an evaluation then measures honestly but which is no model; the local fit is two model families, capped at 2,000 rows and 40 encoded columns because it runs inside the request; an endpoint is called synchronously |
| **R10** | The unbounded-read scan sees the write paths | scan covers writes | ceiling records 0 while inspecting a 2-entry dict; 7 unbounded sites known and unseen | **Met** 2026-12-25 (plan C2) — the scan covers writes. `audit_query_bounds.write_path_reads` reads every POST, PUT, PATCH and DELETE handler and each same-module helper it calls, and counts an `.all()` with no limit, no streaming, no grouping and no predicate narrower than the project, a status flag, or (for object and link instances) the type. It found **26**; three were fixed: `POST /interfaces/{id}/query-objects` streamed columns and stops at its limit instead of loading every implementer's instances and slicing, and reads only the implementers' own types; `POST /project/import` reads the streams its snapshot names instead of every stream. `write_path_unbounded_reads_ceiling` **23** in `docs/query-bounds-baseline.json`, may only fall (`oms/test_query_bounds_write_paths.py`, 22 assertions). The seven sites the baseline named were never listed here, so which of them these are cannot be checked. Of the 23 left, 20 read ontology definitions or policy rules, bounded by the ontology's size rather than its data (four are the OSDK client generator, which still reads every project's definitions and filters them in Python); 2 are the job scheduler's sweeps of RUNNING and BLOCKED jobs; 1 is the asset-reliability report, which scores every asset of its type |
| **R13** | The request-cost ratchet can see the route whose cost defect created it | POST measured | GET only; `POST /pipeline-builder/workers/run-next` is outside it | **Met** 2026-12-25 (plan C2) — `audit_request_cost.py` measures POST routes after every GET: each collection POST is called with the smallest body its OpenAPI schema accepts and recorded on a 2xx (64 of the 150 walked), and `run-next` is measured as a scenario on a real queued delivery at 25 and 250 rows. It is held to the same repeat ceiling and also fails if its statement count follows the rows: 88 and 88 statements, worst repeat 5. Getting under the ceiling took one fix: the job's lease was read 8 times in the request; `complete` and `heartbeat` now reuse the lease they just checked (`platform_runtime._job_dict(lease=...)`, `_release_job_lease(lease=...)`). `docs/request-cost-baseline.json` re-recorded, 229 routes, 65 POST; `oms/test_request_cost_audit.py` checks POST routes and the scenario are measured. Not covered: POST routes with path parameters or a body no schema placeholder satisfies (the other 86 walked answer 4xx, or one 5xx, to it), and PUT, PATCH and DELETE |
| **R14** | A new alembic revision does not redden the suite | 0 tests pinning the head literal | 27 of 243 asserted `version == "0042_stream_outer_joins"` after `upgrade head`; 55 files repo-wide | **Met** — 0 pins. Proven by adding a throwaway revision and re-running everything: 6 of 243 at the moved head, the same 6 as at `0042`. `oms/test_migration_head_not_pinned.py`, 259 files scanned |
| **R15** | No route grants a privilege the role model withholds, or authorizes from its own request body | 0 | 6 found while classifying R6 | **Met** 2026-12-25 (plan C5, owner's decision E1) — **0** left. The last finding: the marking grant routes checked no `manage` on the marking, so an administrator could grant themselves REMOVE. Now only a holder of `manage` (or a full grant) on a marking may grant or revoke on it, the `administer` tier is still required too, and whoever creates a marking holds `manage` on it. Markings made before have no recorded creator, so a platform-wide administrator may name one first manager, once (`POST /markings/{id}/bootstrap-manager`, 409 once a manager exists). `oms/test_marking_manage.py`, 45 assertions; see "Who may grant on a marking". All six named findings and the two found beside them were closed 2026-09-23 (see "R15: what each finding became"); three more found on 2026-11-27 are closed, see "What reviewing two merges found" |
| **R12** | The suite passes on a host that is not the one it was written on | 243 of 243 | 237 of 243; six encoded Windows or x86 assumptions, one of them a product defect | **Met** — **243 of 243**, `verify.py` 21 of 21 in 12.0 min. Tier A went from 5 met / 1 unmet to **7 met / 0 unmet** |
| **R11** | Approvals are consumed, and idempotency keys are tenant-scoped and expiring | both | an approval is reusable with a fresh key; keys have no project and no TTL | **Met** — 2026-09-23, migration `0047_approval_consumption` (decision E). An approval is consumed by the run it authorizes, and a key is `(project, key)` for a day. `oms/test_approval_consumption.py` and its migration test; see "R11: one approval, one run" |
| **R16** | Every read applies the property mask to a caller without `view_sensitive` | every read path; `unmasked_object_readers_ceiling` (property-masking) at 0 | 1 helper, on 2 routes' returned page only: their aggregates, filters, sort and cursor ran on the raw value, a property not ACTIVE was never masked, and history, events, search, object sets, Object Explorer, GIS, agents, logic, MCP and the model gateway returned raw values | **Met** 2026-12-28 on its measure — `unmasked_object_readers_ceiling` **0** (was 18). All five steps in (2026-11-13): `app/property_masking.py`, on the v1 query, graph and history; every past state; the object routes, object sets, GIS and Object Explorer; global search; an agent's context pack, session and eval run; the AIP agents' tools, retrieval, workers and stored runs; the function runner, the interface query and the Sentinel case reads; AIP Logic's blocks, its run route and its graded evals; the MCP object tools; the model gateway's context. The long tail was ratcheted from **38** of 79 handlers to **18** of 73 (2026-12-24, PLAN_MIDTERM P5), where the audit could go no further: read one by one, 16 of the 18 returned no property value, and the other two (an incident's `linked_objects`, an industrial decision checkpoint in a job payload) now return references only, `oms/test_stored_object_values.py`. On 2026-12-28 the audit learned to tell the two kinds apart. Of 75 handlers that read objects, 59 consult the mask: it now sees a mask helper imported from another module, so the two Notepad renders count as masked through `notepad.LiveScope`. The other 16 are followed value by value from what they read into what they `return`, `raise` or `yield`: 13 answer no property value (counts, ids, whether a row exists, the caller's own input) and are listed, not counted; 3 in `pilot_recovery` answer their own outbox row's payload, which the flow cannot clear, and sit in the audit's `ALLOWLIST`, a reason each, pinned to a hash of the handler and its own module's helpers, so any change to them fails the gate until read again. Read again one by one the same day: none of the 16 can return a property value, and none needed a fix. What the measure does not see, and this row does not claim: a handler that reaches objects only through another module's helper outside `OBJECT_SOURCES`, a value that only steers a branch, a count filtered by a value (rule and scorecard scores, the owner's call in step 2), and a create refused because its primary key is taken. `oms/test_property_masking_v1.py` 94 assertions, `_history` 111, `_reads` 139, `_audit` 72, `_search` 139, `_agents` 270; see "R16: two ways a read gives a value away" |
| **R17** | An audit entry, a review or a checkpoint record names the signed-in caller, not a name typed into the request | `caller_named_actor_ceiling` (caller-actor) at 0 | 45 mutating handlers wrote a caller-supplied `actor`, `reviewer` or similar as the one who acted: checkpoint passes, ontology proposal and model check reviews, project role grants, schedule triggers, action-log undo, property edits, runbooks, webhooks, streams, syncs and exports, Sentinel cases, the domain bootstraps (2026-12-12) | **Met** — `production_auth.acting_as` is the one rule: the authenticated caller under OIDC, the request's name in local mode, where there is one principal. It replaces two private copies (`execute_action_faithful`, the asset-reliability scenario). `oms/audit_caller_actor.py` keeps it at 0 on every push; `oms/test_caller_actor.py` passes a checkpoint with a bearer token while naming someone else and finds the holder in the record and the audit log. A route handler also never writes the constant `"system"` as the actor of its own change: 14 did (marking-category roles, key rotation, retention sweeps, schedules, media sets, traces, metrics, webhooks), and `oms/test_route_audit_actor.py` scans every handler and checks the caller is recorded (2026-12-13) |
| **R18** | A write path reads no more rows than its request names | `write_path_unbounded_reads_ceiling` (query-bounds) at 0 | 23 on 2026-12-25, the scan R10 widened: 20 read ontology definitions or policy rules (four in the OSDK client generator, which read every project's definitions and filtered them in Python), 2 were the job scheduler's sweeps of RUNNING and BLOCKED jobs, 1 is the asset-reliability report. **1 on 2026-12-28** (G3 of PLAN_EVALS_ROUND_2026-12-28). Narrowed in SQL: `POST /osdk/generate-client` and `POST /osdk/generate` read only the caller's projects (plus default-project types, whose `__manager` record may place them there; `semantic_scope.object_types_in`), so another project's definitions are no longer loaded to be dropped; policy evaluation and both policy simulations read only the active rules whose scope columns are empty or equal the request's (`platform_core._candidate_policy_rules`); compiling with object types named reads those types, their property rows and the link types that touch them, and index definitions by id; ontology health with a type named reads only the link types that touch it. Bounded per call: the two job sweeps read at most `JOB_SWEEP_BATCH` (500) jobs of a status and the next call continues after the last one read, wrapping round, so every stale or blocked job is still reached, within ceil(jobs / 500) calls (at or under 500, one call, as before). Streamed in batches, still the whole project because the answer needs it: a full compile, the revision manifest's action types, and the action types the type manager and the object explorer match against each action's rules (which type an action touches is in its JSON rules, so SQL cannot pick them portably). Every change gave byte-identical output against the tree before it; `oms/test_write_path_bounds_r18.py` | **Open** — 1 left: `industrial_workflow._report_payload` scores every active asset of the reliability workflow's type, because the report's findings are all of them. Bounding it means capping or paging the report's findings, a change to what the report says, so it waits for a decision. `oms/audit_query_bounds.py`, `oms/test_query_bounds_write_paths.py` |

## R6: 258 to 75, and what choosing the permission turned up

Ten agents read the 42 ungated routers and proposed a permission for each; one more attacked the
mapping looking only for permissions set **too low**, on the argument that an under-permissioned
router is worse than an ungated one because it looks addressed. That second pass changed four
answers and stopped one module being broken outright, which is what paid for it.

**Mounted (34 routers).** `administer` for the security plane — `security_data`,
`security_access`, `security_propagation`, `classification_ops`, `cipher_ops`, `mcp_tools`.
`deploy` for the marketplace pair. `edit` for the twelve authoring modules. `execute` for the six
that run something. `view` for the six that only compute. Plus `main`'s own 23 handlers, gated
per-route: thirteen at `view`, nine at `edit`, one — `POST /automations/{id}/run` — at `execute`.

Seven of those thirteen `view` handlers do write, but only a `create_audit_log` row: the record
that the query happened, not domain state. A viewer running AIP Assist should leave an audit
trail, and requiring `edit` to ask a question would be the wrong reading.

**Not mounted, on purpose.** `webhooks_ops` is left out entirely. Fifteen of its sixteen routes
already carry their own permission; the sixteenth is `POST /listeners/{id}/events`, the inbound
receiver, which authenticates the *sender* by HMAC or bearer secret because an external system
has no platform principal to present. A router-level dependency would 401 every real delivery and
silently drop inbound data.

**The inbound receiver under oidc (2026-12-13).** Leaving `webhooks_ops` unmounted kept a
router-level dependency off the receiver, but `ProductionAuthorizationMiddleware` did the same
thing on its own: under `AUTH_MODE=oidc`, which production requires, it asked every
`POST /listeners/{id}/events` for a platform principal and answered 401 before the handler
could check the sender's signature. A bearer listener's secret was read as a platform token and
refused. So inbound delivery worked in development and in no production deployment.
`production_auth.sender_authenticated` now names exactly that method and path (and its
`/api/v1` twin) and the middleware passes it to the handler, which still refuses a bad
signature; listing a listener's events stays behind a principal. `auth_type "none"` listeners,
which need `administer` to create, become the open endpoints they were declared to be.
`oms/test_listener_receiver_oidc.py`; the old middleware fails it with a 401.

**Deferred as genuinely per-route (8).** `dev_toolchain`, `platform_core`, `cipher`,
`ontology_core`, `apps`, `lineage_ops`, plus `slate_runtime` and `automate_ops` which the
challenge moved here, plus `object_views_ops` — mounting its `publish` tier would make the
object-detail read path unreachable for viewers, which fails closed but breaks the product.

### Six findings a permission mount does not fix

Choosing a tier meant reading what each route actually does, and that surfaced defects the tier
cannot close:

- **`webhooks_ops`**: `ListenerCreate.auth_type` defaults to `"none"`, `create_listener` permits
  it, and `_check_listener_auth` returns `True` unconditionally for that value. An editor can
  stand up a permanently unauthenticated endpoint that appends caller-controlled records into a
  project's `DataAsset`.
- **`slate_runtime`**: `POST /apps/slate/{id}/event` mutates objects through
  `apply_action_mutations` without the project check and approval staging its own sibling
  `workshop_runtime` performs, and hardcodes `actor="slate"` so the trail never names the caller.
- **`automate_ops`**: `_run_action_effect` skips the approval gate `POST /actions/execute`
  enforces. `approve` is a permission the role model deliberately withholds from operators, so
  mounting `execute` would hand it to them anyway.
- **`ontology_core`**: `PUT`/`DELETE /ontology/object-types/{id}` are the only object-type
  mutate and destroy path, they call neither `assert_project` nor `object_type_for`, and they
  audit as actor `"system"`. `properties["__manager"]["project_id"]` is an authorization *input*
  elsewhere, so an editor can re-home another project's object type.
- **`cipher`**: `POST /cipher/decrypt` authorizes off a principal named in the request body, and
  `/cipher/encrypt` and `/cipher/hash` skip their licence check entirely when the caller supplies
  neither `license_id` nor `principal`. *Closed 2026-09-23; see "R15: what each finding became".*
- **`security_propagation`**: `DELETE /security/resource-markings/{id}` strips a mandatory access
  marking, and its only check is opt-in on a caller-supplied query parameter. *Closed 2026-09-23;
  see "R15: what each finding became".*

**And the systemic one.** A router permission is a *tier*, not a tenancy check. `fusion_ops`,
`datasets_ext`, `ontology_core`, `quiver_runtime`, `osdk_ops`, `analytics` and others reach
across projects because none of them calls `semantic_scope`. This batch closes privilege. It does
not close tenancy, and saying otherwise would be the same mistake as mounting `view` on a router
that deletes.

## R2: the first CI run in this repository's history

The block was exactly what `GOAL_2026-08-13` diagnosed, still, five days later and on a
fresh dispatch: *"The job was not started because recent account payments have failed or
your spending limit needs to be increased."* Every job, 0 steps.

Two smaller things had to move first. The workflow triggered only on `push` to `master` and
on `pull_request`, so eighteen commits on a branch produced no run at all and *"is a runner
available today?"* could only be answered by merging something; `workflow_dispatch` answers
it without merging. And the repository went public, which makes hosted runners free and
unmetered — chosen over paid minutes and over a self-hosted runner on a laptop.

Before the switch, `foundry-docs-full/`, `foundary-images/`, `foundry-docs/README.md` and
the ten topic directories were removed from the working tree **and from all 288 commits**:
118 files of notes derived from Palantir's documentation, in Palantir's palette under
`PALANTIR · FOUNDRY` headers, plus five screenshots of the Foundry product UI showing a real
object catalog. This project's own analysis stayed — `VALIDATION_MATRIX.md`,
`VALIDATION_REPORT.md`, `COVERAGE.md`. No credential appears in any of the 3,795 objects
scanned beforehand.

### What running it found

Runners provision and steps execute — 9 to 25 per job. The frontend job passes. The rest is
the first honest look at steps that had only ever been typed by hand:

| Job | First run | Second run |
| --- | --- | --- |
| Frontend type, build, dependency audit | **success** | **success** |
| PostgreSQL migration chain | failed on a pinned head | failed later, at the mixed-workload benchmark |
| Backend, conformance, SQLite migrations | failed on a UI readiness assertion | **cancelled at the 20-minute job budget** |
| Production container and Compose | plugin egress `403 Forbidden` | same |

Two were ours and are fixed. **`ci.yml` pinned the migration head** in an inline assertion —
R14's exact defect, in the one file my gate did not scan, so the file that runs the gates
carried what the gates exist to stop. The gate scans `.github/workflows/` now.
And `test_human_ui_readiness` asserted `/workspace/*` serves the React shell, which is true
only once the bundle is built; the backend job set up Node and never used it, so the
assertion could not hold there and passed locally only because someone had built for another
reason.

Three remain, and all three are the same kind of discovery: **a budget or an environment
that has never been exercised.** The backend job's `timeout-minutes: 20` was written without
a run to size it against and the suite does not fit. The mixed-workload benchmark and the
egress rehearsal have never executed anywhere but their author's machine. None of these is a
regression; each is a number or an assumption meeting reality for the first time, which is
what C1 was opened to make possible.

## R12: the six, and what each was really hiding

Every one was a host assumption, and three of them were hiding a check that had never run.

| Was | Really |
| --- | --- |
| `test_s3_snapshot_pipeline` | **A product defect.** `_parquet_manifest_metadata` compared an unresolved base against resolved children, so on macOS — where `/var` is a symlink to `/private/var` — it rejected the Parquet file it had just written. Worse, the bare `except Exception` reported a path bug as *"Registered snapshot is not valid Parquet"*, naming a file that was perfectly valid. Both sides are resolved now, and a file genuinely outside the directory says so in its own words. |
| `test_signed_plugin_runtime` | **A sandbox check that never ran off Windows.** The escape attempt opened `C:/Windows/System32/drivers/etc/hosts`. On Windows that path exists, so the sandbox denies it and the case proves something. Everywhere else the open failed with `FileNotFoundError` *before the sandbox was consulted*. It now opens a path that exists on the host, and the denial is real: `PermissionError: Plugin filesystem access is outside the sandbox`. |
| `test_recovery_scripts` | **Two shims, one platform.** It invoked `powershell.exe`, which exists only on Windows, and stubbed docker with a `docker.cmd` batch file that POSIX `PATH` lookup can never resolve as `docker` — so the scripts found the *real* docker and tried to reach a daemon. It resolves `pwsh` now and writes an executable POSIX shim beside the `.cmd`. |
| `test_dependency_provenance` | SQLAlchemy declares `greenlet` for `platform_machine` in `{aarch64, …}`; Apple Silicon reports `arm64`, so the *exact* pins resolved to a different closure per platform — inside the file whose entire subject is that a measurement names the code that produced it. Declared explicitly. |
| `test_plugin_executor_production_rehearsal` | `import yaml`, and PyYAML was undeclared — the same defect `requirements.txt` already records for httpx, found the same way. |
| `test_partitioned_snapshot_pipeline` | `removeprefix("file:///")` leaves `C:/…` on Windows and a *relative* `var/…` on POSIX. It now calls `data_plane._file_uri_path`, the product's own helper, instead of keeping a second copy of the rule. |

## Tier A: 8 met, 0 unmet, 0 unavailable — met

| Sub-condition | 2026-08-18 | now |
| --- | --- | --- |
| validation matrix | met | met |
| documentation conformance | met | met |
| backend suite passes sequentially | met | **met** — 243 of 243 |
| alembic twice on postgres, with downgrade | unavailable | **met** |
| production compose renders and images build | unavailable | **met** — the model renders and all three images build: application, plugin executor, egress proxy |
| browser matrix, attributable skips | **unmet** | **met** — 0 failures, 136 attributable skips |
| alembic twice on sqlite | met | met |
| frontend typechecks, builds, audits clean | met | met |

**Tier A is met**, and recorded as such in its own contract,
[`GOAL_2026-08-03.md`](GOAL_2026-08-03.md). Nothing about the product's features changed to
get there. What changed is that the suite could finally run somewhere else (R12), and that
PostgreSQL and Docker were present for the first time.

One last thing the run exposed. `audit_tier_a`'s verdict was a single unconditional line —
*"Tier A is not claimable while {n} of 8 are unmet or unavailable"* — formatted with the
count. So a complete run printed **"not claimable while 0 of 8 are unmet or unavailable"**:
the gate built to compute the tier could not report the one answer it existed to find. That
is the shape of the two constant checkers R7 replaced, surviving in the sentence that
reports them. It can say it now.

PostgreSQL was installed here to earn its row. It runs on port 5433 and is not registered as
a login service, so it stops with `pg_ctl -D /opt/homebrew/var/postgresql@16 stop`.

## Moving the head found the staleness gate running nowhere

The first revision past R14 immediately invalidated four head-bound baselines, which is
correct — their measurements describe a schema that no longer exists.
`audit_iteration_state` said so and **exited 1**. Nothing noticed.

Its cadence is `every suite run` and its suite home is
`oms/test_iteration_state_audit.py`, which applied five of the audit's six readings to the
live tree — unparsed documents, unrecorded conditions, cadence gaps, undated baselines, and
the gate's own baseline — and tested the sixth only against synthetic reports. The sixth is
`overdue`, and it can fire only when a head-bound baseline records a head that is no longer
current, which was **unreachable until R14**: nobody could add a revision while twenty-seven
scripts pinned the head. The check was untestable in practice, so its home inspected the
report instead of judging it, and that read as covered.

That is `test_check_homes.py`'s own thesis one level further down — *it matters that they
are executed here rather than inspected*. The live gate is now applied whole; re-staling one
baseline fails the suite.

All four were then re-earned by measuring, not by re-stamping:

| Baseline | How it was re-earned |
| --- | --- |
| `query-bounds` | static AST scan, re-run |
| `request-cost` | 150 routes re-measured against a scratch database |
| `suite-cost` | a real census — 3,579 requests over 688 route+method pairs, which also dropped the stale `/value-types` rows |
| `browser-evidence` | a real Playwright run, 4 viewports |

### The browser matrix passes here

Running it took four attempts, and the first three failures were worth more than the run.
`playwright.config.ts` and `evaluator.spec.ts` both defaulted to `python`, which is not a
command on this machine — the **third and fourth** instances of the assumption R1 fixed in
the hook, one of which surfaced as `spawnSync python ENOENT`, a test reporting a missing
interpreter as a product failure. Four more failures were mine: I ran `npm run build`
instead of `measure_browser_evidence.py --build`, so the bundle carried no provenance.

And one was a defect this repository cannot currently catch: my first fix to
`evaluator.spec.ts` shipped a `ReferenceError` because **`frontend/tsconfig.json` includes
only `src`**, so `npm run build`'s `tsc --noEmit` never typechecks the Playwright specs. A
type error in a test is found only by running it.

The result: **134 passed, 0 failures, 2 flaky**, 136 skips all attributable. `audit_tier_a`
reports *"browser matrix passes with attributable skips: now met"* — the single `unmet` that
had blocked Tier A since 2026-08-18.

The Tier A baseline is deliberately **not** re-recorded. The same run reports `backend suite
passes sequentially` as unmet, because the sequential run carries the six R12 host failures.
Those six pass on the machine the tier was last measured on, so writing this host's answer
into the tier's record would turn a portability gap into a permanent regression. It is
reported here instead: Tier A on this machine is 5 met, 1 unmet, 2 unavailable, and the
unmet one is R12.

## The first revision past R14

`ontology_value_types` is gone: 765 lines, two tables, seven routes, a constraint engine
covering nine families, and an immutable version-snapshot classifier — none of it reachable.
Its one integration point was a `value_type_id` on a property spec, and no route, migration,
frontend file, script or SDK ever wrote one, so its own consumer scan could only return
empty.

`0043_drop_orphaned_value_types` is the first revision added since R14 removed the head
pins. It applies twice idempotently and survives a downgrade/upgrade round trip, and it
deliberately does not name `ix_value_types_id` or `ix_value_type_versions_id`:
`0041_drop_redundant_pk_indexes` derives redundant primary-key indexes from the live schema
and has already taken them, so naming them would fail on any database at that head.

One number is worth stating rather than passing quietly. `test_api_v1_route_coverage.py`
floors the generated alias count at 890; it was 897 before this and is **exactly 890** now.
That is coincidence — the floor happened to carry seven of margin and this removed seven
routes — not a designed boundary. The next legitimate removal will need the floor lowered
deliberately, with the reason recorded, which is the normal way a ratchet moves.

Reported drift, not gated: `docs/suite-cost-baseline.json` still names the `/value-types`
routes. `audit_suite_cost` is declared `manual: needs a full suite census (~20 min)` and was
not re-run here, so the next census is expected to drop them.

## R14: the schema could not move

Twenty-seven suite scripts asserted the head as a literal immediately after `upgrade head`,
and `scripts/rehearse-recovery.ps1` seeded a synthetic `alembic_version` row with the same
string. The effect was not a safety net but a lock: **any new revision reddened
twenty-seven scripts at once**, none of them for a reason connected to what the revision
did — and that lock was quietly blocking three of the five items under R8, two of which
need a table dropped.

No new helper was needed. `tier_b_evidence.current_head()` already reads the chain and
returns the single head, and `audit_evidence_corpus` already used it. The 24 mechanical
sites now call it.

Three sites were not mechanical, and the distinction between them is the rule worth keeping:

- **`scripts/rehearse-recovery.ps1`** seeded a pinned head into a fake database. The value is
  only meaningful as *whatever this repository currently declares* — the rehearsal proves
  backup and restore preserve the schema version, not that the version is any particular
  string. It now reads the head. *Unverified on this machine: there is no PowerShell here,
  and the test that guards it is one of the six R12 host failures.*
- **`test_pipeline_worker_recovery_contract.py`** compared a committed evidence file's head
  to the literal. Staleness already has an owner that treats it as a reported ratchet rather
  than a broken build — `audit_evidence_corpus` reads every `docs/*evidence*.json` and
  reports CURRENT / STALE. The test now asserts the head's *shape* and that the declared
  head equals the observed one, which is the thing no staleness report would catch.
- **`test_external_evaluator_evidence.py`** built a synthetic bundle; it now describes the
  tree it is tested against.

The gate forbids only the **head**, and the first draft got that wrong — forbidding every
revision id reported 60 offenders, all of them correct. A migration test seeds a database at
an older revision on purpose; `0003_platform_job_leases` is the starting point of the
upgrade being tested and will never move. The head is the one id that changes whenever
anyone adds a revision, so it is the only one a literal can go stale against.

**Proven rather than asserted.** A throwaway `0043` revision was added, the whole suite and
every static audit re-run against the moved head, and the revision removed: 6 failures of
243, the same six as at `0042`.

## R8: five of the six were not deletable, and finding that out was the work

Twelve agents traced every consumer of the six candidates and then tried to refute each
verdict. **Four of six verdicts were overturned by the refutation pass**, which is the
justification for having run it: every one of those four would have been a broken build.

**`AgentStudio.py` — removed.** Inert as claimed: no importer, no test, no CI step. But not
free-standing — `oms/Dockerfile:20` copied it into the production image, so deleting the
file alone would have broken the container build, `docker compose up --build`, the CI
container job, the production-acceptance rehearsal, *and* the `check_images` checker written
two commits earlier for R7. The Dockerfile line went with it, along with four documentation
claims that told readers to run it. Its replacement text was checked against the running
app rather than written from memory — the first draft named a response key
(`staged_actions`) and an agent id (`maintenance_copilot`) that do not exist, which is
exactly the defect being repaired.

**`action_outbox` — do not delete.** The premise said rows are written and never read. That
is false twice over. Ten application call sites read the table as the ledger of the last
executed action — `asset_reliability_scenario` and `industrial_workflow` build workflow
state, proof reports and the Command Center's execution-evidence panel from it, and
`outbox_event_id` is the only execution handle `POST /actions/execute` returns to a client.
And the dispatcher does exist; it is simply not written in Python.
`debezium-connector.json:13` captures `public.action_outbox`, and `docker-compose.yml:106`
runs the connector. What is missing is not the consumer but the status transition. *(Closed
2026-12-28, plan G4: the in-app consumers are the live webhook deliveries an action owes, and
the row's status follows them; see the R8 row above.)*

**`ontology_value_types` — blocked by R14.** Genuinely unwired: nothing writes the linking
key through any route. But dropping two tables needs a revision past `0042`, and 27 test
scripts assert that literal head immediately after `upgrade head`.

**`system_migration_records` — blocked, and the honest version is redder.** Twelve
consumers, including `/project/validate`, `/project/readiness`, `/ui-state/validation` and
the React Validation workspace, plus two whole test files. The refutation's finding is the
one that matters: a truthful `/system/migrations` returns no head on every SQLite
`create_all` fixture in this repo, so replacing the fabrication turns three green tests red.
The fabrication is worth removing and it is not a deletion.

**The shadowed interface check — one assertion away.**
`oms/test_api_v1_route_coverage.py:22` asserts `len(authoritative) >= 4`, and the count is
exactly 4. The shallow handler is authoritative *only because* it claimed the `/api/v1`
shape first; removing it drops the count to 3 and fails the build. Worse, the other three
entries are the `/automations` duplicates — fixing all four the same way drives the bucket
to 0 and leaves a **P0** row in `VALIDATION_MATRIX.md` with no witness. That is a design
decision about what evidence the P0 claim rests on, not a deletion.

**The schedule endpoints — cheaper to wire than to delete.** Inert as described, with no
consumer anywhere including the vanilla UI. But bare deletion strands `GET /builds` and
`GET /schedules/{id}/metrics`, and dropping the table needs a revision — R14 again. One
correction to the premise: `POST /project/import` also writes `builds` rows, so fabricated
`success` rows propagate through snapshot export/import and survive either fix until they
are purged.

## Authorization, counted before it is closed

The census counts **handlers, not routes**, because `api_v1_compat` clones every eligible
legacy route into `/api/v1` reusing the same endpoint object -- counting routes would report
a surface twice its real size and halve the apparent severity of every gap. It takes its
public paths from `production_auth.PUBLIC_PREFIXES`, which is now a module constant used by
the middleware itself, so the audit cannot judge a route the gate exempts.

| | |
| --- | --- |
| non-public handlers | 1,012 |
| authorized | 535 → **568** |
| unauthorized | 477 → 444 |
| **unauthorized and mutating** (the gate) | 282 → **262** |

Mutating handlers are gated; unauthorized reads are reported and not gated, because several
are deliberately public and the rest are a larger argument than one ratchet should try to
win. A handler counts as authorized only when **every** route reaching it authorizes -- one
gated on its legacy path and open on its generated twin is an open handler, and the
optimistic reading would have called it covered.

The first twenty closed are `admin_auth` and `admin_directory`, mounted with
`administer` at the include site rather than on twenty signatures. That mechanism was
available all along: nothing in this codebase used `APIRouter(dependencies=...)` or
`include_router(..., dependencies=...)`, so it was unused rather than unsuitable.

**This closes authorization, not tenancy.** Several of these tables carry no `project_id` at
all, so a gated route can still read across tenants. That is a separate condition and must
not be mistaken for finished here.

## Valid time: implemented rather than withdrawn

The plan offered both, and said retraction was smaller. Reading the code changed the
answer. `_query_source` has always filtered `valid_from <= t AND (valid_to IS NULL OR
valid_to > t)` -- the correct half-open predicate, written correctly, the whole time. The
read side was finished. Only the write side was missing, in two ways:

- **No caller ever supplied a business time.** `valid_from=` appeared once in the whole
  backend, as the recorder's own default of `now`. Every event had
  `valid_from == transaction_time`, so the axes moved together and `as_of_valid_time`
  could not answer anything `as_of_transaction_time` did not answer identically.
- **No interval was ever closed.** `valid_to` was written as `None` at the only write site
  and set to a non-NULL value nowhere, so the predicate's second half was dead code.

Withdrawing would have meant deleting a working query planner to match a missing parameter.
Both gaps are now closed at the chokepoint, and the claim is testable: an object is silver
in January and gold from June; an auditor in December records that it was really bronze all
along. *What we believe now about March* is bronze; *what we believed in June about March*
is silver. One object, one question, two answers, one per axis.

What is deliberately not implemented is interval splitting. A correction effective before an
existing interval supersedes rather than divides it, and `_close_prior_interval` says so in
its docstring rather than implying more. The cost is bounded too: the close is skipped
entirely at version 1, so a bulk hydrate of new objects pays nothing for it and the numbers
below still hold.

## What history costs on a bulk hydrate

Measured by `oms/measure_object_write_cost.py`, recorded in
`docs/object-write-cost-evidence.json`, at 100 and 1,000 records because a repeat count
means nothing until you know how it moves with the data.

| records | history | statements | outbox rows | ms |
| --- | --- | --- | --- | --- |
| 1,000 | no | 1,005 | 0 | 238 |
| 1,000 | yes | 2,010 | 1,000 | 498 |
| 1,000 | yes, project with no production environment | 3,009 | 1,000 | 729 |

Measured first at **+1,005 statements per 1,000 records** -- one extra read each, from
`_next_change_version`. `a6a4218` removed the per-object *flush* from that path and said so
plainly, *"the worst shape is now a read"*; this was that read. A bulk hydrate writes a
thousand *distinct* objects, so the pending-version map it left behind never hits.

`prime_change_versions` answers the whole batch with one grouped query before the loop
starts. The cost of history then falls to **+7 statements at 1,000 records, and +6 at 100**
-- constant, not linear -- leaving only the inserts it must do:

| records | history | statements | outbox rows | ms |
| --- | --- | --- | --- | --- |
| 1,000 | no | 1,005 | 0 | 236 |
| 1,000 | yes | **1,012** | 1,000 | 371 |
| 1,000 | yes, without the batched read | 2,010 | 1,000 | 490 |
| 1,000 | yes, project with no production environment | 2,011 | 1,000 | 608 |

So the answer to what history costs a hydrate is: two rows per object and seven statements
per batch. The remaining O(N) shape on that path is `record_object_snapshot`'s own
per-object read, which predates this work and is now the worst one left.

The third row is a separate finding. `_active_revision_id` caches the environment row per
session but caches only a *found* one, deliberately, so that a project acquiring an
environment mid-request still sees it. A project without one therefore re-queries per
record and pays a third statement. Correct, documented, and worth knowing before anyone
measures a bare project and concludes history costs 3x.

### The ratchet cannot see this route

`audit_request_cost` selects `"GET" in route.methods`. Every route it measures is a GET, so
`POST /pipeline-builder/workers/run-next` -- the route whose 1,006 outbox inserts prompted
the ratchet's own rule -- has never been measured by it. That is R13, and it is why this
measurement had to be written by hand.

*2026-12-25 (plan C2):* it is measured now, on its own queued delivery at 25 and 250 rows:
88 statements at both sizes, worst repeat 5 after the lease stopped being re-read by the
`complete` and `heartbeat` steps that had just checked it. The audit fails if that count
follows the rows again.

## The suite is green on one machine

Measured 2026-08-23 by running all 240 scripts individually on macOS 15 arm64, which
reproduces `verify.py`'s count exactly. Six fail, none of them for a reason the product
would fail in production, and none of them introduced by the commits above:

| Script | Why it fails here |
| --- | --- |
| `test_recovery_scripts.py` | executes `powershell.exe` by name |
| `test_dependency_provenance.py` | asserts `greenlet` is in the closure. SQLAlchemy declares it for `aarch64`; Apple Silicon reports `arm64`, so the pins resolve to a different closure per platform -- which is the defect D1 was opened about, in the file that checks for it |
| `test_plugin_executor_production_rehearsal.py` | `import yaml`, and PyYAML is not in `requirements.txt`. The same undeclared-import defect the file's own header records fixing for httpx on 2026-08-13 |
| `test_partitioned_snapshot_pipeline.py` | `removeprefix("file:///")` yields `C:/...` on Windows and a *relative* `var/...` on POSIX |
| `test_signed_plugin_runtime.py` | expects `PermissionError` in a denial the sandbox words differently here |
| `test_s3_snapshot_pipeline.py` | **a product defect, not a test one.** `/var` is a symlink to `/private/var` on macOS, so the snapshot path-safety check compares an unresolved parent against a resolved child and rejects its own file: *"is not in the subpath of"*. It fires on any host whose temporary directory traverses a symlink |

Five are the suite encoding its author's host. The sixth is `data_plane` rejecting a Parquet
file it just wrote, and it would do that in production on any such host.

This is R1 one layer further out. The hook ran on one machine; the suite passes on one
machine; and in both cases nothing said so, because the only host that ever ran them was the
one they were written on.

## What the first conversion found

Routing `domain_sentinel` through the chokepoint failed immediately, on its own bootstrap:
`Property 'assignee' expected string, got NoneType`. The Python signature says
`Optional[str] = None` and the ontology declares `{"type": "string"}`, so an unassigned task
wrote a `None` into a typed property and nothing objected, because nothing on that path
validated.

The property language has `required` and no `nullable`, so absence is how it says "no
value" -- which makes dropping unset keys the fix in the vocabulary the ontology actually
has. Two more writers produced the same `None` afterwards, so the rule moved to the
chokepoint as `drop_unrepresentable_nulls`, narrow enough that a `json` property keeps a
null that was meant. An optional typed property is now expressible, which is what R4 was
waiting on.

R4 then found two halves that would have made it inert. The type key is spelled `type` in
the object type's column and `base_type` in the profile, and `_schema_type` read only the
first -- so pointing validation at the live schema, which R3 did, validated *nothing* for
exactly the types that had been edited. And a property retired with `status: "archived"`
kept its `required` flag, so retiring one made every later write fail against a schema
nobody meant to apply. Enforcing the six constraints without those two would have been more
validation and less checking.

## R15: what each finding became

Re-read against the code on 2026-09-23, before anything was changed. Three of the six had
been closed by GOAL_TENANCY: `ontology_core` by T6, the unauthenticated listener by T4, and
`slate_runtime` by T5. `automate_ops` had its approval gate from T5, but not its scope.
`cipher` was half closed by T3, and the marking strip not at all.

**`cipher`, 2026-09-23.** T3 had made decrypt check the caller's licence, but an
administrator could still name anyone. Encrypt and hash checked no licence when the body
named nobody. A licence id matched whoever held it. And granting a licence answered only to
the `edit` a middleware inferred. An operator gave themselves an `admin` licence (200) and
then decrypted with it (200): the licence gate checked for exactly what anyone could issue
themselves. The owner decided (decision D) to close it the way decrypt was closed, accepting
that a call naming no identity now gets 403 instead of 200.
- **Who may grant.** Granting a licence and creating a channel need `administer`, and both
  are audited with the caller's id.
- **Who may operate.** Encrypt, hash, decrypt and tokenize need `execute` and a licence of
  the caller's own that permits the operation. The bulk transform needs the same, in every
  mode.
- **What a body may say.** A body may name the caller and no one else, so a client that
  sends its own id keeps working and one that names someone else is refused. A `license_id`
  narrows to one of the caller's own licences. The decrypt and bulk-transform audits name
  the caller.
- **Tokenize.** It was not named in the finding and had the same hole. It now takes
  encrypt's licence types, because a token is reversible through the vault.
- **The Security screen.** Its forms asked whom to act as. They now run as the signed-in
  caller, and a new Grant a Licence panel issues one, defaulting to that caller.
- **Proven by** `oms/test_cipher.py`, rewritten to act as real callers: 51 assertions. An
  operator cannot create a channel or grant themselves an `admin` licence. Each operation
  is refused without the caller's own licence, even when the body names a licensed
  principal or quotes another's licence id. An administrator can no longer decrypt on
  someone else's licence. Every grant, and the one authorized decrypt, is audited with its
  caller. `test_foundry_tools.py` and `test_secondary_tools2.py` now grant the local caller
  a licence first, and pass.
- **The browser test.** `Cipher operations run as the signed-in caller, with a licence
  granted on the screen`, in `evaluator.spec.ts`. The screen must ask no one's principal,
  and an encrypt without a licence must be refused. It then grants a `data_manager` licence
  from the screen, encrypts, and decrypts.
- **Negative runs.** Eight backend mutations each failed at their named assertion:
  - the grant answering to anyone;
  - channel creation answering to anyone;
  - encrypt checking only when the body names someone;
  - a body naming anyone;
  - a licence id reaching whoever holds it;
  - administer delegating decrypt again;
  - tokenize checking no licence;
  - the bulk transform checking none.

  One browser mutation, a grant that does not default to the caller, failed at the encrypt
  that followed it. Restored, all three sources are byte for byte what they were.
- **The census.** `audit_auth_coverage` falls from 16 unauthorized mutating handlers to 11,
  and its ceiling with it.
- **Not closed here.** The encryption is still hex, and `GET /cipher/channels` still
  returns `key_ref`, the hash pepper, to any viewer. This change closes authorization, not
  confidentiality. Licences granted before it under free-text names match no signed-in
  principal, so they now authorize nothing until re-granted to a real id.

**The marking strip, 2026-09-23.** `DELETE /security/resource-markings/{id}` never looked at
its caller. The router's `administer` tier was the only gate, and every caller passes it.
With no `actor` query parameter the route stripped anything. With `actor=<someone holding
REMOVE>` it stripped under that name and audited the name. A probe as an administrator with
no grant on the marking got 200 both ways.
- **The fix.** The route checks the caller's own REMOVE, or a full grant, on the marking, and
  audits the caller. `actor` is still accepted when it names the caller and refused when it
  names anyone else.
- **No administer bypass.** Administering the platform is not holding the marking. A bypass
  would make the check vacuous, since every caller of this router already administers.
- **Grants name their issuer.** A grant is how an administrator comes to hold REMOVE, and
  both grant routes audited as `system`. They now audit their caller.
- **Proven by** `oms/test_security_governance.py`, whose strip section now acts as real
  callers: 42 assertions. A caller without REMOVE is refused, even when naming one who holds
  it. An administrator with no grant is refused. A caller with REMOVE, or with a full grant,
  strips, audited under their own name. Both grant routes are audited as their caller.
- **Negative runs.** Five mutations each failed at their named assertion:
  - no REMOVE check;
  - a named actor lending their REMOVE;
  - administer treated as holding the marking;
  - the strip audited as `system`;
  - a grant audited as `system`.

  Restored, both sources are byte for byte what they were.
- **Not closed here.** An administrator can still grant themselves REMOVE and then strip.
  The grant routes check no `manage` permission on the marking, because no marking has a
  first manager to check against. Both steps are now audited under the administrator's own
  name, which they were not. Requiring `manage` to grant needs someone to decide who manages
  a new marking. *Closed 2026-12-25; see "Who may grant on a marking".* The sibling
  `POST /security/resource-markings` still takes an opt-in `actor` for APPLY. It fails
  safe, since applying narrows access, but its trail is still the caller's choice.
  *Closed 2026-09-23, below.*

**`automate_ops`, 2026-09-23.** T5 closed the approval gate but not the scope. The action
lookup read any project's ActionType by id. A probe as a caller who could execute only in
`default` ran another project's action through an automation: 200 SUCCEEDED, and that
project's object changed. The requester and the mutation named `automation:<id>`, and the
person who pressed Run was recorded nowhere. The retry route staged approvals and mutated
objects without committing, so its work was discarded while its ids were returned.
- **The fix.** Every run starts from an HTTP route, so the caller is passed down.
  - The action resolves through `semantic_scope.owned_row` at `execute`.
  - An action the caller may not execute fails the effect, with the reason, and runs its
    fallback. It does not abort the run, so the run history keeps the attempt.
  - Requester and mutation actor are the caller, with the automation named in the result.
  - A staged approval is audited.
  - The retry commits.
- **Proven by** `oms/test_automate_action_effect.py`, 63 assertions.
  - A caller of `default` alone runs an automation naming another project's action. The
    effect fails, saying why, and the object is untouched.
  - An administrator's retry of the same batch succeeds.
  - Its mutation survives the request, recorded as the caller's.
  - A staged approval names the caller, with the automation in the result and the audit.
- **Other tests.** `test_automate_ops.py` and `test_governed_automation_tenancy.py` pass
  unchanged.
- **Negative runs.** Four mutations each failed at their named assertion:
  - the action read from any project;
  - the automation named as requester;
  - the retry left uncommitted;
  - the mutation recorded as the automation. On its first run this one passed, because
    nothing read a mutation's actor. The test now reads it from the object's lineage.

  Restored, `automate_ops.py` is byte for byte what it was.
- **The census.** Tenancy's unscoped reads fall from 345 to 344.
- **Not closed here.** An automation is checked against whoever runs it, not whoever
  configured it. `AtmAutomation` still has no project, so T2's column is still owed. Its
  condition reads still count objects in every project.

**A seventh, found beside them: Logic's `apply_action`, 2026-09-23.** The same re-read found
the sibling T5 never looked at. A logic function's `apply_action` block applied any action
outright. So `POST /logic-functions/{id}/run`, which answers to `execute`, took a high-risk
action with none of the approval `POST /actions/execute` requires for the identical call.
- **The fix.** A gated action becomes a proposal. It uses the same test as
  `/actions/execute`, now one helper, `runtime.action_requires_approval`. The run reads
  ACTION_PROPOSED, and the change goes through `/actions/execute`.
- **What does not gate it.** The function's own `approval_required` flag defaults to true
  and describes proposals, so gating on it would have turned every `apply_action` into a
  proposal. The first version did, and `test_aip_logic.py`'s ordinary apply failed.
- **Proven by** `oms/test_aip_logic.py`, 31 assertions. A logic run applying a high-risk
  action reads ACTION_PROPOSED, mutates nothing, and proposes the action as requiring
  approval. The ordinary apply still mutates.
- **Other tests.** The nine other test files that build logic functions pass.
- **Negative run.** With the gate removed, the test failed at `a high-risk action applied
  through logic ran without approval: SUCCESS`. Restored, `runtime.py` is byte for byte
  what it was.

**`webhooks_ops`, what T4 left, 2026-09-23.** T4 stopped an editor creating an
unauthenticated listener. It did not stop one existing. The receiver compared a missing
secret as `""`. So a bearer or api_key listener with no secret accepted a request carrying
no credential, and an hmac one accepted `sha256("" + body)`, which anyone can compute. A
snapshot restore produces exactly those rows: it nulls every listener secret and warns
`rebind_required`. A restored listener was therefore open to anyone until rebound.
- **The fix.** A secret-bearing listener with no secret now authenticates nothing, and the
  three comparisons are constant-time.
- **Proven by** `oms/test_webhooks_ops.py`, 88 assertions. Each of the three types, created
  with a secret and then nulled as a restore leaves it, refuses a request that carries none
  with 401. `test_recovery_runtime.py` and `test_project_snapshot_tenancy.py` pass.
- **Negative run.** With a missing secret read as `""` again, the test failed at the bearer
  listener, 200 for 401. Restored, `webhooks_ops.py` is byte for byte what it was.
- **Not closed here.** There is still no route to rebind a secret, so a restored listener
  stays refused until it is deleted and recreated. That is the safe side of the same gap.

**Applying a marking, 2026-09-23.** The strip's sibling, `POST /security/resource-markings`,
checked APPLY only when the body named an actor, and then checked that name. That is
authorizing from the request body. The owner's decision D withdrew that for markings, so
applying now takes the strip's rule.
- **The fix.** The caller's own APPLY, or a full grant, is required, with no administer
  bypass. The body may name only the caller, and the audit names the caller.
- **The screen.** The Security screen's "Actor (optional, enforces APPLY)" field is gone.
- **Proven by** `oms/test_security_governance.py`, 44 assertions, and
  `test_secondary_tools2.py`, which now grants the local caller APPLY before assigning.
  Refused: an administrator with no grant, a caller naming a holder, and a caller holding
  only REMOVE. A holder of APPLY and a full grant succeed, audited as themselves.
- **Negative runs.** Three mutations each failed at their named assertion: the opt-in
  check, a named actor lending APPLY, and the audit as `system`. Restored,
  `security_propagation.py` is byte for byte what it was.
- **Not browser-tested.** No browser test assigns a marking, so the removed field is held
  only by the type check.

**Who may grant on a marking, 2026-12-25 (plan C5).** The last open finding. The grant
routes answered to the router's `administer` tier alone, and every caller of the router
administers, so any administrator could grant themselves REMOVE and then strip. It waited
on a decision about who manages a new marking. The owner decided (E1, 25 December): only a
holder of `manage` on a marking may grant permissions on it, and whoever creates a marking
holds `manage` on it.
- **Creating.** `POST /markings` names its caller, grants them `manage`, and audits
  `security.marking.created` with them as actor and manager. It never audited before.
- **Granting.** `POST /markings/{id}/grant` and `/grant-permission` need `manage` on that
  marking, or a full (`*`) grant, which has always satisfied every permission. Otherwise
  403, and nothing is written. `administer` is still required as well. The legacy grant's
  idempotency now looks for an existing full grant, not any grant, so a creator who
  already manages a marking gets the full grant they ask for.
- **Revoking.** New: `DELETE /markings/{id}/grants/{grant_id}`, same two requirements,
  audited `security.marking.grant_revoked` with the grantee and permission. The last grant
  that carries `manage` (or `*`) answers 409, so a marking is never left ungoverned.
- **Category Admin is not manage.** `grant_marking_category_role`'s docstring said category
  Admins "can manage the category and its markings", but nothing read the role.
  `Marking.category` is a free label, not a key to `mkcat_categories`, and the role route
  answers to `administer` alone, so honouring it would hand every administrator `manage`
  again. It confers nothing; the docstring now says so.
- **Markings made before.** No migration: the model never recorded a creator, and creation
  was never audited, so there is no one to grant to. `POST /markings/{id}/bootstrap-manager`
  names a marking's first manager (the body's `principal`, default the caller). Only a
  platform-wide administrator may call it: `administer` and every project (`*` in
  `project_ids`, tenancy's own test for "every project"). It answers 409 once the marking
  has any `manage` or full grant, so it cannot take over a governed marking, and it audits
  `security.marking.manager_bootstrapped`. To find markings that need it, read
  `GET /markings/{id}/grants`: a marking whose list has no `manage` or `*` grant has no
  manager. Until then no one can grant on it, which fails closed.
- **Proven by** `oms/test_marking_manage.py`, 45 assertions. The creator alone holds
  `manage`, and the creation is audited. An administrator without `manage` is refused
  REMOVE, a full grant and `manage` for themselves, with no row or audit written. So is a
  category Admin. A manager's grants succeed, audited as the manager; a manager they
  appoint can grant; a full grant can grant. A manager without `administer` is refused.
  Revoking needs `manage`, is audited, and the last manager stays. An old marking takes
  one bootstrap from a platform-wide administrator, audited, and refuses a second, one
  from a project-scoped administrator, and one on a marking whose creator or legacy full
  grant manages it. Even a platform-wide administrator needs `manage` to grant.
  `test_security_governance.py` (44), `test_security_data.py` (46),
  `test_foundry_tools.py` and `test_secondary_tools2.py` pass unchanged, since each creates
  its markings as the caller that grants on them.
- **Negative runs.** Eight mutations each failed the new test: no `manage` check on either
  grant route; the creator not made manager; bootstrap over an existing manager; bootstrap
  by any administrator; revoke without `manage`; the last manager revocable; a category
  Admin treated as `manage`. Restored, `security_data.py` is byte for byte what it was.
- **The census.** `audit_auth_coverage` stays 0, `audit_tenancy_scope` 235.
- **Not closed here.** The Security screen has no revoke or bootstrap control yet; both are
  API only. Category role grants still answer to `administer` alone, harmless while the
  role authorizes nothing.

## R11: one approval, one run

Re-read on 2026-09-23. The execute route checked an approval for being APPROVED and nothing
more. A probe approved one request and ran it under keys k1, k2 and k3: three SUCCESS
responses and three outbox events naming the same approval. The keys had a `project_id`
column but were keyed by `key` alone and never expired. A key another project had used came
back 409 with a message saying so, and a key used once was held forever. The owner chose the
full fix (decision E): consume approvals and backfill the ones that already ran, key by
project, and give every key a day, old keys included.

- **Approvals.** `approval_requests` gains `consumed_at` and `consumed_by_outbox_event_id`.
  - **At run time.** The run that executes an approved action sets them, in the same
    transaction as its outbox event. The approval is read under a row lock, so two runs with
    different keys cannot both see it unspent. A second run is 409, naming the outbox event
    that spent it.
  - **What stays.** `status` stays APPROVED, which five callers read as the decision.
  - **A retry.** The key is read before the approval, so a retry with the same key within
    the day still gets its first result back.
  - **Industrial staging.** It no longer hands back a spent approval as the one to run.
  - **The screen.** The Command Center stops offering "Execute approved action" for a spent
    approval and says why.
- **Keys.** `idempotency_keys` is keyed by `(project_id, key)` and gains `expires_at`, a day
  after the key was written.
  - The same key in two projects is two keys, and neither learns of the other.
  - An expired key is overwritten in place and runs as new.
  - Snapshots carry the new columns. Keys now import at all: `_upsert_model` needs an `id`,
    which a key row never had, so every key in a snapshot had been skipped without a word.
- **The migration, `0047_approval_consumption`.**
  - **The backfill.** It consumes every approval that an `action_outbox.payload` names in
    its `approval_request_id`, by the earliest such run. That payload is the only durable
    link, and the route has written it since approvals existed.
  - **Key expiry.** Keys expire a day after `created_at`, or at the migration if they have
    none.
  - **The key rebuild.** It is done in batch mode, keeping the project index.
  - **The downgrade.** It refuses while one key is used by two projects, rather than choosing
    whose receipt to lose.
- **Proven by** `oms/test_approval_consumption.py`, 27 assertions:
  - one approval runs once, and a second key is refused with no second outbox event;
  - the same key replays within the day;
  - two projects each use one key, without disturbing each other;
  - an expired key runs as new, overwriting its row;
  - an expired key does not revive a spent approval.

  `oms/test_approval_consumption_migration.py` rebuilds the old shape at 0046 and seeds an
  approval run twice, one never run, a pending one, and keys that are old, recent and
  undated. It requires the backfill to pick the earliest run, the expiries dated, the new
  primary key with both indexes, the downgrade refused and then clean, and the chain applied
  twice. A browser test in `evaluator.spec.ts` serves a spent approval and requires the note
  and no Execute button. Thirty neighbouring test files pass, including every migration test
  that passes through 0047.
- **What moved in other tests.** `test_governed_automation_tenancy.py` expected another
  project's reuse of a key to be refused with 409. It now requires success, and reads the
  receipt by `(project, key)`.
- **Negative runs.** Nine mutations each failed at their named check:
  - a consumed approval running again;
  - a run not consuming its approval;
  - a key read across projects;
  - a key that never expires;
  - an expired key inserted twice, a 500;
  - no consumption backfill;
  - old keys never dated;
  - keys left keyed by `key` alone;
  - the screen offering a spent approval.

  Restored, every source is byte for byte what it was.
- **Not shown.** The key rebuild's Postgres branch drops `idempotency_keys_pkey` before
  recreating it. It is written from the dialect's naming, and not run here, because no
  Postgres is available.
- **The head moved again**, and the four head-bound baselines are re-measured at 0047.
  - **The census.** It recorded 4,243 requests over 702 route and method pairs, 26 of them
    above the ceiling of 6, and no route repeats a shape more than before.
  - **Execute and import.** `POST /actions/execute` costs one statement more at its dearest
    call, because an approved run now also writes the approval it spends. `POST
    /project/import` costs one more, because keys are now written rather than skipped.
  - **Demo reset and observability.** `POST /project/demo/reset` read 825 statements
    against 808, and `GET /runtime/observability/summary` read 107 against 95. The same
    scripts, run in a worktree at 282d3d9, give 825 and 107, so neither is this change.
  - **Readiness.** `GET /project/readiness` read ×22 against ×33. That count follows
    timing, as recorded on 2026-09-11, so it stays at 33. It is the one entry set by hand.
- **Found on the way.** `test_suite_cost_audit.py` required at least 30 routes above the
  ceiling. The baseline written at 282d3d9 has 26, because the debt was paid down, so that
  test had failed since that commit. It now requires only that some debt remains: the debt
  may only fall, and any floor fails the day it is paid. A baseline with no debt still fails
  it, which a negative run confirmed.

## R16: two ways a read gives a value away

Found on 2026-11-12 while comparing against NVIDIA's auto-ontology. A property whose spec says
`sensitive` (or `masked`) was masked for a caller without `view_sensitive` by one helper,
`_masked_fields_for_types`, called by `POST /api/v1/objects/query` and `POST /api/v1/graph/query`
on the page they returned. A probe as a viewer holding only `view` read a masked salary as
`max(salary)`, decoded it from the `next_cursor` of a query sorted by it, tested an SSN digit by
digit with `starts_with`, and read a deprecated sensitive property in the clear, because the
helper read only ACTIVE definitions. The object's history returned it in `before_state` and
`after_state`.

- **One module.** `app/property_masking.py` decides which properties a caller may not read and
  applies it. Clearance is the caller's own `view_sensitive` (an administrator's `*` includes
  it); anything that is not a `Principal` is uncleared, so it fails closed where
  `semantic_scope` falls back to the local administrator.
- **Where a spec lives.** Both places: the materialized definitions of any status (a deprecated
  or archived property's values are still on the objects), and the live specs on the profile
  and the type, flat or nested, which a writer that skips materialization leaves behind.
- **Returned.** A masked value is replaced with `***` in the page, the graph's nodes and both
  states of every history event.
- **Computed.** A filter, sort, aggregate or radius that names a masked property is 403 before
  any SQL runs, naming the fields and the uses and no value. `properties.salary` and
  `salary.amount` both name `salary`; the bare `properties` names every masked field, since a
  distinct count over the whole blob tells rows apart by them. Refusing the sort also keeps the
  masked key out of the cursor. A filter or sort is still held first to the ACTIVE indexed
  fields, so a deprecated property there is 422 as unknown; an aggregate is not, and is where
  the refusal is proven for the deprecated and archived cases.
- **Unchanged.** `query_plan.masked_fields` keeps its shape: bare names on the query, `type.field`
  on the graph. A cleared caller costs no extra query.
- **Proof.** `oms/test_property_masking_v1.py`, 94 assertions, as a viewer, a caller holding
  `view_sensitive` and the local administrator. Seven negative runs each fail it: no refusal;
  definitions read as ACTIVE only (the archived property leaks); no live specs (the spec-only
  type leaks); no history mask; the graph unmasked; `properties.` not stripped; the bare blob
  not expanded. The neighbouring tests stay green: the runtime core, the SQL compiler, the
  industrial materialization lifecycle, AUTOMATE, docs conformance, ops investigations and the
  read path bounds.
- **Step 2: every past state.** The current state was masked on two routes, and no record of a
  past one was. A viewer read the salary from the timeline, the diff, Explain's object and its
  duplicate warnings, a candidate's `reasons` (which quote both objects' values for each field
  matched), a scenario's baseline, overrides and impact, the outbox, the event log and the SSE
  stream. An operator read it from evaluate's findings, an accepted or split candidate, and the
  outbox worker's and replay's answers.
  - **Lineage.** Accepting a merge writes each conflicting value into the canonical object's
    `lineage.merge_conflicts`, and every read returns lineage as metadata. The mask now covers
    that key wherever it masks an object, and in a diff of lineage.
  - **Diffs.** Computed on the raw values, then masked: a masked key still says it changed, which
    `masked_fields` already tells anyone.
  - **The outbox.** An `ontologyos.object_change` payload has both states masked on every read.
    The stream re-reads the mask for each batch, so a property flagged mid-stream is masked from
    then on. Delivery to a subscriber, a webhook or Kafka stays raw: each is configured at its own
    tier and is not a read.
  - **Stream bindings.** Copying events into a stream is a read for whoever may read the stream,
    so the copy is masked for nobody in particular. A stream processor over a masked field now
    sees `***`; the owner may prefer masking on the stream's read instead.
  - **Proof.** `oms/test_property_masking_history.py`, 108 assertions; 20 negative runs, one per
    site, each fail it. 24 neighbouring tests stay green, among them decision intelligence and its
    tenancy, entity-resolution coverage, the three outbox tests, event-to-stream routing, Kafka
    delivery and the industrial workflow.
  - **Not covered.** A rule, scorecard or entity-resolution job an uncleared editor writes over a
    masked field still answers through `matched` and the score. Whether such authoring needs
    clearance is the owner's call. Stored decision runs keep raw findings for the industrial
    workflow, which step 3's ratchet counts.
- **Step 3: what Object Explorer reads.** O2 of `FOUNDRY_UI_PLAN_2026-09-24.md` found it and
  `GOAL_FOUNDATIONS_2026-09-25.md` filed it. A viewer read the salary from the object list, the
  object, its profile and its neighbours, an object-set search, search-around and a saved set. A
  group-by returned every SSN as a group key, from the stored rollup when one existed, and property
  statistics returned min, max and sum. Searching an SSN's text found its object, and a masked
  latitude came back as a map's coordinates.
  - **Where it is applied.** At the route, where the filters, group-by, metrics and geometry
    field are all known, so the runtime readers and their internal callers are unchanged.
  - **Returned.** Masked: the list, get and profile; search, search-around and a saved set's
    objects; the GIS objects and features; the explorer's objects and selected profiles.
  - **Refused.** 403 for a filter, group-by, metric or rollup refresh over a masked property, and
    for a filter in either shape `_normalize_filters` reads. The refusal comes before the rollup
    read, whose stored keys are raw. The same holds for a saved set whose stored filter names one,
    since its membership answers the filter, and for every Object Explorer chart over one.
  - **Geometry.** A spatial read whose geometry could come from a masked property is refused
    whole: the field asked for, or any fallback `extract_geometry` reads (`geometry`, `location`,
    `geojson`, `latitude`, `lat`, `longitude`, `lon`, `lng`). Its pre-filter has already used the
    value. A profile drops its spatial summary instead.
  - **The explorer.** Objects are masked before the text search and the facets read them.
    Default chart fields skip masked properties, and an explicit one is refused.
  - **Lineage.** `lineage` and `lineage.merge_conflicts...` as a filter name every masked
    property, since step 2's conflicts live there.
  - **The ratchet.** `oms/audit_property_masking.py`, the twenty-sixth fast check, counts route
    handlers that name an object store or reader and never name `property_masking`. It reads 73
    such handlers, 31 masked: `unmasked_object_readers_ceiling` **42**, in
    `docs/property-masking-baseline.json`. The tail it holds: industrial workflow 5; asset
    reliability, `gis_ops`, pilot recovery and three `main.py` routes (create, and the two
    Sentinel case reads) 3 each; the outbox's summary and binding enqueue, Fusion, object views,
    `ontology_core`, Quiver, system hardening and Vertex 2 each; and eleven modules with 1. Found by it: the entity-resolution job's own
    response returned its candidates raw to the editor who ran it. It is masked now.
  - **Proof.** `oms/test_property_masking_reads.py` (139 assertions) and
    `oms/test_property_masking_audit.py` (17), the audit's home. 27 negative runs each fail one of
    them: 25 over the routes and the mask, and two over the audit. A handler that drops its mask
    breaks the ratchet at 43.
  - **Sharpened (2026-12-28).** The count was coarse: it counted a handler that read objects only
    to count them. It now follows what each unmasked handler read into what it answers (a small
    taint analysis, `_Flow`), clears one that answers only counts, ids, existence or the caller's
    input, sees a mask helper imported from another module, and holds what it cannot clear in an
    allowlist pinned to the code. The ceiling fell from 18 to 0; the row above has the numbers.
  - **Visible to users.** A saved set, map layer or exploration defined over a masked property
    is 403 for an uncleared viewer. Analytics' chart pickers still offer masked properties, so a
    viewer who picks one sees the refusal. Hiding them belongs to the UI.
- **Step 4: what search finds.** H2a of `GOAL_HOME_2026-10-01.md` named it as BV and left it
  to O2. A viewer who searched an SSN's text was handed the person whose SSN it is, and with
  `include_payload` the SSN itself. The hit answers the value with no payload at all, because it
  says which object holds it. Quicksearch and Assist both ask `GET /search`.
  - **Matched.** For a caller without `view_sensitive`, the object table is rebuilt per request
    with `dataclasses.replace`; the cached one is never changed. Each masked type's properties
    are matched with its masked keys removed: `json_remove` on SQLite, jsonb `-` with a `text[]`
    on Postgres. A type whose masked key no JSON path names safely (outside `runtime._SAFE_FIELD`,
    since no property-name pattern is enforced) is not matched by its properties at all, and is
    found by its id, its type and its title.
  - **Titled.** The title is the name, else the title, else the id, with whichever of the first
    two is masked skipped. The title is matched and sorted on too, so it is scrubbed in all three.
  - **Returned.** The object payload is masked like every other read.
  - **Counted.** `total` and `counts` come from the same scrubbed match, so a count cannot answer
    either.
  - **Cost.** A cleared caller, the administrator among them, takes the old path with no extra
    statement, so the request-cost baseline for `/search` holds. A search that asks for no object
    reads no mask.
  - **Proof.** `oms/test_property_masking_search.py` has 139 assertions, as a viewer, a cleared
    caller and the administrator, through both routes. It covers an SSN, a salary, a PIN, a masked
    name with and without a title to fall to, and an unsafe key. Every kind is searched with its
    payload, so an event or incident carrying a value would show. 8 negative runs each fail it:
    raw properties matched, a title from a masked name, an unmasked payload, no mask, the mask
    read when no object is asked, an unsafe key matched raw, Postgres taking the SQLite branch,
    and the cached table mutated.
  - **Not run.** Postgres, which is compiled only.
- **Step 5: what agents, logic, MCP and the model gateway read.** An agent reads objects for
  whoever invokes it, and so do a logic function, an MCP tool and the model gateway. None of them
  asked whether that person may read a masked property. In five parts.
  - **5a, the context pack.** A viewer read the salary from `GET /agents/{id}/context`, and an
    operator from the context stored in the session they ran. `runtime.build_context_pack` and
    `plan_agent_session` take the caller's mask. The pack's objects and their lineage come back
    masked, and an equality filter on a masked property is refused with 403, since which objects
    it keeps answers the value. The session's decision context quotes both objects' values for
    each duplicate it names, so a masked reason is `***` there too: the explain route was masked
    in step 2, but this copy of it was not. The context route, the session route and an eval
    suite's run each build the mask from their caller. A cleared caller's session holds the raw
    values, which is safe because no route reads a session back except backup and export.
    `build_context_pack` and `plan_agent_session` join the audit's object readers. Its three
    callers among the routes all mask, so the ceiling holds at 42 of 76.
  - **Proof.** `oms/test_property_masking_agents.py` (42 assertions then), as a viewer, an
    operator, a cleared caller and the administrator. 7 negative runs each fail it: pack objects
    raw, a pack filter not refused, duplicate reasons raw, and each of the three routes, or the
    plan, without the mask. One more fails the audit's own test: the two readers taken out of its
    list.
  - **5b, the AIP agents.** An operator read the salary from an agent's tool rows and its
    retrieval, a function tool answered `max(salary)`, and any viewer read whatever a cleared
    caller's run had stored. In `app/aip_agents.py`:
    - **The tools.** An object query masks its rows. A function masks nothing it returns,
      because it returns one value: one that reads a masked field's values (sum, avg, min, max)
      is denied, and a count is not.
    - **Denials.** A tool whose filter names a masked property is denied in the tools' own
      shape, `masked_fields` with `policy_decision: DENIED`. The run goes on and counts the
      denial, as an invalid action does, instead of failing whole.
    - **Scope and retrieval.** Both tools now read in the agent's project. Retrieval reads
      through the masked context pack.
    - **Whose mask.** A synchronous invocation uses its caller's mask. A worker (an async
      invocation, a task graph's context, tool and synthesis stages) uses nobody's, whoever
      submitted the job. The worker knows the submitter only as an actor string, and any execute
      caller may post a job's payload. An invocation that names no mask uses nobody's.
    - **Masked on read.** A stored run is masked again for whoever reads it, as are the four
      shapes of agent job result: `GET /aip/agents/{id}/runs` and `GET /api/v1/agents/tasks/{id}`.
      That covers a cleared caller's run, and every run and job stored before R16. A function's
      output now names its type, field and op, so it can be masked on read; an older one is
      looked up by the function it names.
    - **The readers beside them.** Three routes the ratchet named handed values back.
      `POST /ontology-functions/{id}/run` now masks a query function's rows and refuses an
      aggregate that reads a masked field's values. `POST /interfaces/{id}/query-objects` refuses
      a filter whose mapped property is masked and masks the mapped values. `GET /cases` and
      `GET /cases/{id}` mask the Sentinel case objects. The function runner and the case reads
      took no principal at all, so each now takes one. They still authorize no project, which is
      T2's: `unauthorized_reference` in the tenancy census rose 50 → 53 for exactly these three.
    - **The audit.** `AgentToolRun` and `_invoke_agent` join its readers, and their three routes
      mask. With the three readers above, the ceiling falls **42 → 38** of 79. Step 5a had
      re-recorded the baseline with the ceiling unchanged, which `audit_ratchet_motion` rightly
      read as a ratchet recorded twice and never lowered. This lowering is what clears it.
      `unscoped_reads_ceiling` falls 343 → 342, because the function tool now reads in the agent's
      project.
  - **Proof.** The same test, now 128 assertions. 23 negative runs each fail it:
    - the agents (15): tool rows raw; a tool filter, or a function over a masked field, not
      denied; either denial not recorded; the synchronous invocation, the worker or an omitted
      mask cleared; either retrieval raw; stored runs or task results not masked on read; a stored
      function output not masked, or an old one not looked up; stored retrieval not masked;
    - the readers (8): function rows raw, an aggregate not refused, the runner cleared; an
      interface filter not refused, or read by the interface's name rather than the mapped one;
      interface values raw; either case read raw.
  - **Named, not done.** A cleared caller who submits an async job or a task graph gets masked
    results. Honouring their clearance would need it stored on the job, which is a migration and
    the owner's choice. `GET /jobs/{id}`, the generic job read, still returns an agent job's
    result as stored. From now on that result is masked when it is written; one stored before
    R16 is not.
  - **5c, AIP Logic.** An operator who may run a logic function read the salary from its
    `object_query` rows, took `max(salary)` from an aggregate, and could write back what it read.
    `runtime.execute_logic_blocks` takes a mask, and every block that reads objects applies it:
    - **Reads.** `object_query` and a `for_each` over a type mask their rows. `retrieve_context`
      reads through the masked pack of 5a. `explain_object` masks the object and its duplicate
      reasons, and `run_scenario` masks the scenario as its own route does.
    - **Refusals.** A filter on a masked property is refused in `object_query`, `object_aggregate`,
      a `for_each` over a type, and a condition's `object_count`, since which objects it keeps
      answers the value. An aggregate that reads a masked field's values (sum, avg, min, max) is
      refused; a count is not. A refusal fails the run with the 403's message, naming the field.
    - **Write-back.** `apply_action` and `propose_action` refuse a parameter that holds `***`,
      anywhere inside it. Without this, a run that read a masked row and passed it on would write
      the literal `***` over the real value, or stage it for approval.
    - **Whose mask.** `POST /logic-functions/{id}/run` and `POST /aip/evals/grade-logic` build it
      from their caller. A grade reads what its caller reads, so a masked value fails its grader
      and a pass cannot answer it; a stored eval run keeps only metrics, and no route reads a
      stored logic run but a backup. The mask threads through nested branches and loop bodies.
      `ontology_core._run_function_backed` passes none: it turns a function's outputs into edits,
      and its caller sees only the mutated ids.
    - **Scope.** The four blocks that read objects now read in the function's project. They read
      across projects before.
  - **Proof.** The same test, now 214 assertions. 20 negative runs each fail it: the refusal a
    no-op; rows raw; masked parameters allowed, or read only at the top level; a proposal or an
    apply not refused; a condition's filter not refused, or its mask dropped; a query's or a
    loop's filter not refused; a value aggregate allowed, or a count refused; an explanation's
    object or its duplicate reasons raw; a scenario raw; the mask dropped in a branch, in a loop
    body or at the top; and either route cleared.
  - **Named, not done.** `score_risk` returns a score, its band and its drivers, not a value, but a
    scorecard feature over a masked field still moves the score. Who may author one over a masked
    field is the owner's question, already named with rules and match jobs.
  - **5d, MCP.** `POST /mcp/tools/{name}/call` and the proposal commit took no principal. Their
    router asks `administer`, which a scoped token can hold without `view_sensitive`, and such a
    token read every salary from `query_foundry_objects`. Both routes now take the caller and pass
    its mask to the tool. `query_foundry_objects` masks its rows and refuses a filter on a masked
    property. `aggregate_foundry_objects` refuses the same filter, a group key on a masked
    property (each group's key is the value itself), and a sum, mean or bound over one; a count
    is not refused. `*` reads raw, as before. The masking audit does not see these two routes,
    because they reach `_logic_object_rows` through a dispatch table, so the ceiling is unchanged
    and the test pins them instead.
  - **Proof.** The same test, now 248 assertions, as an operator (403 at the router), a scoped
    token, a cleared token and the administrator. 8 negative runs each fail it: rows raw; the
    query's filter, the aggregate's filter, a group key or a value aggregate not refused; a count
    refused; the call cleared; the mask built for nobody rather than the caller.
  - **Named, not done.** The tools still read across projects, and `run_sql_query_on_foundry_dataset`
    returns a dataset's rows by id. Both are tenancy's (D3b of the tenancy designs): a dataset
    holds no property specs to mask by.
  - **5e, the model gateway.** `POST /models/gateway/infer` put each named object's raw properties
    into what it sent the provider, for any caller who may execute. `_ontology_context` now takes a
    mask:
    - **Uncleared callers.** Their context is masked. A request whose `fields` name a masked
      property is refused with 403 before anything is sent: the caller asked for the value, and
      `***` would answer a different question without saying so.
    - **Cleared callers.** Their context goes raw, as it did. Whether it may go raw to an
      external provider is the owner's decision (D2b of the masking designs). Until then the run
      records which it was: `policy_decision.sensitive_context` is `masked`, `raw`, or `none` when
      no named type has a sensitive property.
    - **The digest.** The deterministic adapter sends nothing out, but its digest is stored in
      the run, and `GET /models/gateway/runs` hands it to every viewer of the project. Over a
      cleared caller's raw salary it was an offline oracle, since a salary has few values to try.
      It now hashes the context as anyone may read it, so a cleared caller's digest and an
      operator's are the same.
  - **Proof.** The same test, now 270 assertions, with the adapter replaced by one that records
    what it was sent. 7 negative runs each fail it: the context raw; a named masked field not
    refused; every caller cleared; a cleared caller masked; the decision not recorded; the digest
    over raw values; the readable context sent to an external provider in place of the caller's.
  - **Named, not done.** A cleared caller's run stores whatever its provider answered, and a
    viewer reads it from the run list. A provider that echoes a value it was sent leaks it there.
    Scrubbing free text for values is unreliable, so this goes with D2b.
- **What is left.** The ratchet's tail, 38 handlers. Export, and whether a cleared caller may send raw values to an external
  model, are the owner's decisions.

## What reviewing two merges found

On 2026-11-27 two branches from parallel sessions were merged. 071cd61 makes the sign-in
redirect refuse `//host` and `/\host`, has `/health/ready` answer 503 when not ready, and puts
the plugin OCI daemon on a unix socket only the executor mounts. 2d94c12 makes `find_token`
refuse a stored `hashed:` marker presented as a secret. One reviewer per fix and two refuters
per finding found no way past either. They confirmed three defects beside them, all older than
the merges.

- **A session's cookie in the audit log.** `oidc_callback` recorded `auth.session.created` with
  `subject_id=session.id`, and that id is the whole value of the `ontology_session` cookie.
  `/audit-logs` and `/audit-logs/search` list rows to any signed-in viewer. A viewer could copy
  an administrator's cookie off the log and be that administrator until the session expired.
  Logout recorded the presented cookie the same way. Both rows now record
  `production_auth.session_reference(id)`: `sha256:` and the hex digest of the id. A sign-in
  and its sign-out still pair, and the reference presented as a cookie signs nobody in.
  - **Copies.** The outbox's flush listener copies each audit row into `event_outbox`, keyed by
    its `subject_id`. The dispatcher copies that into `platform_event_log`, and into the Kafka
    envelope where Kafka is configured. These rows name no project, so they land in `default`,
    whose viewers read them from `/api/v1/outbox/events` and `/api/v1/events/log`. After the fix
    every copy carries the digest.
  - **Proof.** `oms/test_auth_session_audit.py`, 22 assertions, runs a real sign-in with the
    identity provider's three calls stubbed. It checks the outbox and the event log as well as
    the audit log. 7 negative runs each fail it:
    - either row logging the raw cookie;
    - sign-out naming no session;
    - sign-in naming the principal;
    - a reference that is the cookie with a prefix;
    - an empty logout recording a digest of nothing;
    - the row hashed on insert, which is too late: the outbox has already copied the cookie.
  - **Named, not done.** Sign-ins before the fix left live cookies in the audit log, the outbox,
    the event log and any Kafka topic. They work until those sessions expire, at most
    `SESSION_TTL_SECONDS` (8 hours by default) after each sign-in. Rewriting the old audit rows
    does not close the other copies, and a copy already sent to Kafka cannot be rewritten. Only
    ending the sessions closes every copy. Whether to do that is the owner's call, and so is
    who may read the audit log and the event log at all.
- **A deactivated user's token kept working.** Deactivating a user answers that "tokens are
  invalid while the account is inactive", and `/admin/tokens/validate` agreed. Bearer
  authentication checked only revocation and expiry. So a deactivated administrator's token
  kept every scope: it could issue service-account tokens and reactivate its own account.
  - **The rule.** Both paths now ask `admin_auth.token_refusal`. It refuses a token that is
    revoked, expired, or a user's token whose account is missing or not active.
  - **Expiry.** Both paths now refuse at `<=`. Validate used `<`, so a token expiring that
    second was valid there and refused at sign-in.
  - **Unchanged.** Service-account tokens. Deactivation still does not revoke, so reactivating
    the account brings its tokens back.
  - **Proof.** `oms/test_inactive_user_tokens.py`, 29 assertions. 7 negative runs each fail it,
    the first being the code as it was.
  - **Named, not done.** The collaboration WebSocket and the server-sent event streams check
    authorization once, at connect. They keep serving after the account
    is deactivated, or the token revoked or expired, until the client disconnects. This
    predates the fix. Closing it means choosing how often a live stream re-checks its caller.
- **Production published the API and Postgres past Caddy.** `docker-compose.production.yml` set
  `ports: []` on oms-api and postgres, meaning to publish nothing. Compose appends `ports`
  across `-f` files, so the base file's `8000:8000` and `5432:5432` survived. Run on the two
  files, `docker compose config` listed both on every interface. The API answered without
  Caddy's TLS and headers, and Postgres answered anyone who could reach the host. Both services
  now say `ports: !reset []`. Of the services that start without a profile, the rendered model
  publishes only Caddy's 80 and 443.
  - **Readers.** `yaml.safe_load` refuses the tag. The two tests that parsed the production
    file now read it through `oms/compose_files.py`, which keeps a merge tag on the value it
    marks and applies Compose's rule for `ports` and `profiles`. `!override` replaces the list
    with its value. `!reset` clears the list and ignores any value it carries. The first
    version treated the two alike, and the review below caught it.
  - **Proof.** `oms/test_production_compose_ports.py`, 32 assertions. It checks the file model
    and, when docker is installed, `docker compose config` itself. It also checks the model's
    merge rule against Compose on four small overlays: `[]` keeps the base's port, `!reset []`
    empties it, `!reset` with a port still empties it, and `!override` replaces it. 10 negative
    runs each fail it:
    - either service back to `[]`;
    - postgres on loopback through `!override`;
    - the executor or Caddy publishing a port;
    - `!reset` taking its value, or `!override` clearing;
    - the model appending tagged lists, letting a bare list replace, or reading through the
      tags.
  - **Named, not done.**
    - Services behind a profile publish on every interface when the profile is enabled: the
      demo identity provider (8080), and the CDC, object-storage and connector stacks from
      the development file. The test names them and does not hold them.
    - The rehearsal's pipeline daemons listen on TCP 2375 on its default network. That is a
      local fixture, and the reviewers split on it.

A second review of the three fixes ran one reviewer per fix and two refuters per finding.
Eleven findings came back and three stood:
- the cookie copies above;
- the streams above;
- the `!reset` model above.

Of the rest, one split. Token issuance and user creation always record the actor `admin`, so
nothing ties a service-account token to the administrator who minted it. That predates the
fix and is named here, not done. The other seven were refuted.

## Non-completion rule

Inherited unchanged from `GOAL_2026-08-03`: no condition is marked met while it lacks
objective evidence, partial progress is reported as a measurement rather than a status word,
and `unavailable` is not a pass. R1 is claimed against a test that fails when the defect is
reintroduced, which is the only form of evidence this document accepts for a mechanism.

## What this goal deliberately excludes

- **The typed `/api/v1` migration.** `ROUTE_COVERAGE.md` reports 43 of 1,001 handlers with a
  typed twin. Tier C's own note already draws the conclusion: reading the condition broadly
  "would turn a cleanup into a rewrite." Retire the 35 dual-registered handlers, log the
  rest as scope.
- **Reopening the Tier B availability window.** Blocked on replicated infrastructure, not
  effort. Reopening before R2 settles buys a second stalled window and another closed
  schema freeze.
- **New ratchets before R1.** Nine existed and none of them ran. Ratchet count was never the
  constraint.
- **Removing the legacy shell.** `oms/app/ui/` is 6,316 lines of vanilla JS beside a
  16.7k-line React app. Real duplication, inert, and nothing above depends on it. It needs a
  reachability audit first — which features are served *only* there — because that list
  decides whether removal is a deletion or a migration.
