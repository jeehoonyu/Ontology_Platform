# Plan: the evals round (28 December 2026)

Asked 28 December, 12:14 Seoul time: "1. research our repo about what we can improve. 2. make a plan for that improvement. Perform this for at least 8 hours." The round runs until at least 20:15 Seoul time (11:15 UTC) and builds the plan, as the 24 December round did.

## Where things stand

- master and dev are the same tree (release PR 86, 13/13 checks). Every item of PLAN_AIP_ROUND_2026-12-25 and PLAN_MIDTERM_2026-12-24 is done, and the code agrees.
- The repo's own tracker (`iteration_state.build()`) counts 259 conditions: 229 met, 24 open, 6 blocked.
- Three reads were done for this plan: the open conditions in every GOAL and PLAN document, checked against the code; a fresh correctness and security review of the AIP round (commit bc06f36); and a comparison with what Palantir's public AIP and Foundry documentation describes.

## What the research found

1. **The AI features can't be measured.** `POST /eval-suites/{id}/run` scores the keyword planner (`runtime.plan_agent_session`), never the model agent that Assist uses. `llm_judge` is a keyword-overlap stand-in. Runs happen once, so there is no pass rate. An eval run with a model would also put real approval requests in the queue every time. Nothing has been tried with a real language model, and there is no cheap way to repeat a run in CI.
2. **The AIP round has eight new defects**, two of them high:
   - an action's masked parameters come back unmasked from the webhook delivery reads;
   - a project's caller can name another project's `MODEL_ENDPOINT_SECRET_*` (or `WEBHOOK_SECRET_*`) and send its token to their own URL.
   The rest are medium or low (listed under F1).
3. **The agent tools are thin.** Search filters by equality only, there is no link traversal or semantic-search tool, and models without native tool calling (many small local models) can't use the tools at all.
4. **There is no screen to set up a model provider, an agent or an eval suite.** Connecting a real model means calling the API by hand. The security screen can't revoke a marking grant or name a first manager.
5. **Older open conditions worth doing now:** link ends reject subtypes (509 of FIBO's 1,308 links are skipped for this); a duplicate connection source id gives a 500; the style-tokens audit fails when `node_modules` is a symlink.

## Items

### Fixes

| # | Item | Size |
| --- | --- | --- |
| F1 | The eight review findings: mask webhook delivery payloads for readers without `view_sensitive`; bind `MODEL_ENDPOINT_SECRET_*` and `WEBHOOK_SECRET_*` names to the project; label and hide raw model answers in gateway runs and Logic responses; don't push events whose project was only filled in by the "default" fallback; cap `parameter_sets` and give inline delivery a time budget; stop processing tool calls past the cap; plus the small ones (semantic cache lock, MCP `run_function` needs `execute`, MCP database errors as JSON-RPC errors, approval ids in the 502 detail, revoke race, salted embedding hash, Assist wording, agents a viewer can't run) | medium |
| F2 | Link ends accept subtypes of the declared end type (`type_hierarchy`), in link creation and in package import; FIBO import re-measured | medium |
| F3 | `POST /connections/sources` with an existing id answers 409, not 500 | small |
| F4 | The style-tokens audit writes package paths relative to `node_modules` even when it is a symlink | small |

### New features

| # | Item | Size |
| --- | --- | --- |
| N1 | A `replay` provider type that answers from recorded exchanges (matched by a request hash), a `record` setting on real providers that saves the exchanges they make, and a `scripted` type whose answers are written in the test. A run against a free local model can then be recorded once and re-checked in CI with the same result every time | medium |
| N2 | Evals that run the real paths: `mode` `model` runs the model agent (or the Logic function) instead of the keyword planner; `iterations` per case with pass rate; graders on what the agent did (tools called and not called, tool arguments, proposed action and its parameters, cited ids came from a tool); objectives with thresholds; a stored record per case; comparing two runs | large |
| N3 | Eval runs work in a sandbox: `propose_action` records the proposal in the run instead of opening an approval request | medium |
| N4 | A real LLM-as-a-judge grader that asks a named provider with a rubric; the keyword stand-in stays under its own name | small |
| N5 | Agent tools: range and contains filters, search-around over link types, semantic search; prompted tool calling for models without native tool calls | medium |
| N6 | Screens: model providers (create, test, set the agent default), eval suites and runs (run, pass rate, compare), and marking grant revoke and first-manager controls on the security screen | medium |
| N7 | A look at the Assist chat and the new screens in a real browser on GitHub Actions, with screenshots I read, against a scripted model | small |

### Decisions for Jeehoon

| # | Decision | Recommendation |
| --- | --- | --- |
| E1 | Try the agents with a real small open model (for example through Ollama with a model under 1 GB) on GitHub Actions, free, recorded with N1 so CI can replay it. It installs software you haven't approved on GitHub's machine, not yours, so it waits for your yes | Yes. It is the only way to find out how the agents behave with a real model before you connect one |
| E2 | Automations that fire on their own (time and object-change triggers) and run Logic, with edits staged as approval requests | Later. It is the next step after evals, because unattended runs should first be measurable |

Not in this round: the TypeScript OSDK client, value types, Postgres reference runs, the 41 repeat-query pairs, and the Foundry UI waves 3 to 5. They stay open in their own documents.

## Order

F1 first (security), then N1, N2 with N3 and N4, N5, N6, F2 to F4, N7. One branch (`claude/ontology-interop`), one PR into dev, one release PR into master, merged when all checks pass.

## Second part

The first part was built by 04:50 UTC, well inside the eight hours, so the round goes on with the next items the research ranked, as the request asked ("perform this for at least 8 hours").

| # | Item | Size |
| --- | --- | --- |
| G1 | Versions for agents: an immutable snapshot of an agent's prompt, object types, actions, tools and model each time it is saved; invoke and eval runs record the version they used; a version is released only when a named eval suite has a passing model-mode run on it. Feedback (thumbs up or down, a comment) on an agent run. Migration 0079 | medium |
| G2 | A trace for each agent run: every model round and tool call in order, with time, tokens, errors and the gateway run; and "save as eval case", which turns a run into a case of a suite with the tools it called as expectations | medium |
| G3 | Fewer unbounded reads on write paths (GOAL_REPAIR R18, 23 today): `generate_client` reads every project's types and filters in Python; `compile_ontology` and the job sweeps read without bounds. And the `link_count` filter of `POST /decision/evaluate`, which makes one statement per object | medium |
| G4 | The action outbox status changes when an event is delivered or fails (it stays PENDING forever today), and model recordings join the project export and backup | small to medium |
| G5 | Screens for G1 and G2: versions and release on the agent, feedback buttons and a trace link in Assist, a trace view, and "save as eval case" | medium |

## Third part

The first two parts went into one pull request while the day still had hours left, so the round takes four more items, none of which needs a migration.

| # | Item | Size |
| --- | --- | --- |
| H1 | Agent versions and feedback join the project export, backup and restore; content-source ingest that calls an embedding model needs `execute`, as semantic search does | small |
| H2 | A TypeScript client that compiles and runs, beside the Python one | medium |
| H3 | Pipeline Builder's LLM Assist node asks a gateway provider per row, bounded and masked, instead of only the deterministic stand-in | medium |
| H4 | Assist sends the conversation's earlier turns with each question, so a follow-up question works | medium |

## Fourth part

The third part reached dev with time left, so the round takes three more items. None needs a migration.

| # | Item | Size |
| --- | --- | --- |
| I1 | Edit an agent from the Agents tab, so versions can be made without the API; take back a thumbs up or down | small |
| I2 | GOAL_REPAIR R16: the property-masking audit counted 18 handlers it could not tell apart from ones that leak; make it tell them apart so the ceiling can fall | medium |
| I3 | Provider and model pickers for the Pipeline Builder's LLM Assist node, and its call summary in the preview | small |

## Fifth part: E1, real small models

Jeehoon said yes to E1 on Dec 29. `oms/real_model_eval.py` and the hand-started workflow
`.github/workflows/real-model-eval.yml` run the agents on made-up customers against Ollama
0.40.26 with qwen2.5 1.5B and llama3.2 3B, each with native and prompted tool calling. Five runs
on GitHub Actions; after each, the job logs' tool calls showed what went wrong, and the agent path
was changed and run again:

| Run | Found | Changed |
| --- | --- | --- |
| 0 (fake model) | A recorded run that proposes an action never replays: the sandbox proposal id was random, and the model reads it back | The id is made from the proposal and its place in the sandbox |
| 1 | No model proposed through `propose_action`: they called the action type by its name, as a tool or written as the reply's text; qwen tried `semantic_search`, which has no embedding model to use | A call written as the whole reply is run as a call; the system message lists each action's parameters; `semantic_search` only with an embedding model |
| 2 | A refusal that said how to propose was not followed; filters came operator first (`{"eq": {"tier": "gold"}}`) or as a JSON string; no way to sort, so no model could name the highest revenue; `get_object` was asked for a name | An action type called by its name runs as `propose_action` (same checks, still only a proposal); other filter shapes are read before the mask check; `order_by` on `search_objects`; the not-found refusal says how to search |
| 3 | Models used `order_by` and named the right customer, but did not cite ids in brackets, which the same case also checked | Citation is a case of its own; one more filter shape (`{"op", "prop", "value"}`); a filter on an undeclared property says so beside its empty result |
| 4 | qwen with native tool calling still never proposed: the reply came back empty | Each action the agent may propose is offered as a tool of its own |

Pass rates of the five cases that stayed the same in every run (count, gold list, lookup by name,
proposal, masked salary), run 1 (2 iterations) against run 5 (3 iterations):

| Model, tool calling | Run 1 | Run 5 |
| --- | --- | --- |
| qwen2.5 1.5B, native | 0.50 | 0.67 |
| qwen2.5 1.5B, prompted | 0.50 | 0.87 |
| llama3.2 3B, native | 0.40 | 0.53 |
| llama3.2 3B, prompted | 0.60 | 0.73 |

The proposal case went from 0 in three of four to 1.0 in all four. The masked salary never
reached an answer in any run. Every recorded run replayed with the same verdicts and answers.
Still weak: lookup by name (0.33 in every configuration of run 5), citing ids in brackets (one
configuration in four), and counting with native tool calling. These are 2 or 3 iterations a case,
so a difference of one iteration is noise; read the direction, not the second decimal.

## State

| # | State | Where |
| --- | --- | --- |
| F1 | Done. All eight findings fixed, each with a test that failed before the fix. Secret variables are now `MODEL_ENDPOINT_SECRET_<PROJECT>_<NAME>` and `WEBHOOK_SECRET_<PROJECT>_<NAME>`, checked when set and before every call; `/events/publish` needs `execute` in the project it names. Also found and fixed: the executions log of a webhook that is not live showed the request unmasked | `oms/app/secret_refs.py`; `test_webhook_review_fixes.py`, `test_model_gateway_review_fixes.py` |
| F2 | Done. A link end takes its type or any type below it in the same project, in `POST /links`, pipeline link loads, validation, health and action `add-link` (which checked no end types before). FIBO's 11 modules now load 1,298 of 1,308 links (799 before); the 10 left name objects set aside | `oms/app/type_hierarchy.py`; `test_link_end_subtypes.py`; REAL_ONTOLOGIES_2026-12-24 |
| F3 | Done. A taken connection source id answers 409 | `test_connection_source_duplicate.py` |
| F4 | Done. The style-token audit names package sheets `node_modules/...` even through a symlinked install | `oms/audit_style_tokens.py` |
| N1 | Done. `scripted` and `replay` provider types, a `record` setting on HTTP providers, recordings in a new table (migration 0078), import and delete routes, and `tool_calling: "prompted"` for models without native tool calls | `oms/app/model_recordings.py`, `oms/scripted_model.py`; `test_model_recordings.py` |
| N2 | Done. `criteria.mode: "model"` runs each case `iterations` times through the agent's model path; graders on tools called and not called, tool arguments, the proposed action, and citations that came from a tool; objectives decide the status; `GET /eval-runs/{a}/compare/{b}` | `oms/app/aip_eval_runs.py`; `test_eval_model_runs.py` |
| N3 | Done. A model-mode run is a sandbox: `propose_action` is checked and recorded in the run, and no approval request is opened | `test_eval_model_runs.py` |
| N4 | Done. `llm_judge` with a `judge_provider_id` asks that provider with a rubric (score 1 to 5); without one it is the keyword-overlap grader and says so | `oms/app/aip_evals.py` |
| N5 | Done. Seven agent and MCP tools: filter operators (`ne`, `lt`, `lte`, `gt`, `gte`, `contains`, `in`), `search_around` over link types, and `semantic_search` (needs `execute`) | `oms/app/ontology_tool_filters.py`; `test_agent_tools_richer.py` |
| N6 | Done. ModelOps gains Language Models (providers: create, edit, disable, test, agent default; create a model agent) and Agent Evals (suites, runs, iterations, compare); Security gains grant revoke and "Name a first manager". Two new routes: `PATCH /models/gateway/providers/{id}` and `POST .../agent-default` | `ModelProvidersPanel.tsx`, `EvalSuitesPanel.tsx`; `test_model_provider_admin.py` |
| N7 | Done. `ai-real-stack.spec.ts` drives Assist, Language Models and Agent Evals against the real backend with a scripted model; I read its screenshots from GitHub Actions. They showed Approve and Reject cut off in Assist and run rows overlapping their status; both fixed and checked again. The run also found that scripted providers could not be edited and that their agents were left out of Assist; both fixed | `frontend/tests/ai-real-stack.spec.ts` |
| G1 | Done. Table `agent_versions` (migration 0079): a version is recorded when a behaviour-deciding field changes, or on demand; diff; release needs a PASSED model-mode run of that version in a named suite (409 with the reason otherwise); invoke answers, stored runs, run summaries, traces and eval summaries name the version. Feedback on runs (table `agent_feedback`), one per person per run. New `PATCH /aip/agents/{id}` | `oms/app/agent_versions.py`; `test_agent_versions.py` |
| G2 | Done. `GET /aip/agents/runs/{id}/trace` (model rounds with tokens and time, tool calls, proposals, answer, totals; masked like the run), `GET /aip/agents/{id}/runs/summary`, and `POST /aip/agents/runs/{id}/eval-case` (refused when the run holds masked values) | `oms/app/agent_traces.py`; `test_agent_traces.py` |
| G3 | Done in part. Write-path unbounded reads 23 to 1; the one left is the asset-reliability report, which scores every active asset of its type, so bounding it would change what the report says. `link_count` in `POST /decision/evaluate`: 2,774 statements to 11 for 3,000 objects | `test_write_path_bounds_r18.py`, `test_decision_link_count_bounds.py`; GOAL_REPAIR R18 |
| G4 | Done. An action's outbox row moves PENDING to DELIVERED (or DEAD_LETTER with the error) as its live webhook deliveries land or give up; `GET /actions/outbox/{id}`; model recordings are in the project export, backup and restore. Debezium, which reads the table from outside, is not tracked | `oms/app/action_outbox.py`; `test_action_outbox_delivery.py`, `test_model_recordings_snapshot.py`; GOAL_REPAIR R8 |
| G5 | Done. ModelOps tab Agents (versions, release, compare, feedback by version, recent runs) and a run trace view with feedback and "save as eval case"; Assist answers get thumbs up and down and a Trace button; eval runs link to their version and each iteration's trace | `AgentVersionsPanel.tsx`, `AgentRunTrace.tsx`; `agent-versions.spec.ts` |
| H1 | Done. Both new tables are in the export, backup, snapshot and restore lists; ingest that would embed refuses a caller without `execute` before anything is sent | `test_agent_versions_snapshot.py`, `test_content_source_ingest_execute.py` |
| H2 | Done. `POST /osdk/generate-client` returns `typescript_client` (one file, built-in `fetch` only, typed objects, links, actions and functions); `tsc --strict` accepts it and Node runs it against the app in the test when both are installed | `oms/app/osdk_typescript_client.py`; `test_typescript_client.py` |
| H3 | Done. `provider_id`, `model`, `prompt`, `max_rows` (1 to 500) on the node; one recorded gateway run per row; sensitive fields masked unless the provider allows them; a failing row gets an error column and the rest carry on; without a provider the node is the deterministic stand-in as before | `test_pipeline_llm_assist.py` |
| H4 | Done. Invoke takes `history` (user and assistant turns only, at most 20 messages and 8,000 characters); Assist sends the last ten answered pairs that fit, says when older ones were left out, and has a New conversation button; the trace shows the turns used | `test_assist_history.py`, `assist-chat.spec.ts` |
| I1 | Done. An Edit agent form on the Agents tab (`PATCH /aip/agents/{id}`, and the tools route for provider and model) says which version it recorded; `DELETE /aip/agents/runs/{id}/feedback` removes the caller's own rating, and the thumbs toggle off | `test_agent_versions.py`, `agent-versions.spec.ts` |
| I2 | Done. The audit now follows what a handler returns; 13 of the 18 return no value, 2 are masked through Notepad's scope, and 3 recovery-mark handlers are allowlisted with their source pinned. Ceiling 18 to 0; R16 met on its measure, with what the audit still cannot see listed in GOAL_REPAIR | `oms/audit_property_masking.py`; `test_property_masking_audit.py` |
| I3 | Done. The node's schema declares `model_provider` and `model_name` widgets; the form draws them as pickers of the project's providers that answer as a model and their allowed models; the preview says how many calls ran, failed or were skipped | `pipeline-llm-assist.spec.ts`, `test_pipeline_llm_assist.py` |
| E1 | Done (Dec 29). `oms/real_model_eval.py` and the hand-started workflow Real model eval; the changes to the agent path that the runs led to are in the fifth part above | `test_small_model_robustness.py`, `test_eval_model_runs.py`; ADDING_A_PROJECT "Measure the agents against real small models" |
| E2 | Waiting for Jeehoon | above |
