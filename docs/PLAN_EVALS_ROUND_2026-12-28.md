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

## State

| # | State | Where |
| --- | --- | --- |
