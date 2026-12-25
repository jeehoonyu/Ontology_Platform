# Next round: an AIP that runs, and a platform other projects plug into · 25 December 2026

25 December 2026 · Starting point `d548456` (dev; master holds the same tree after release PR 84) ·
Branch `claude/ontology-interop`

Asked by Jeehoon on 25 December 2026: check the codebase and make a plan for improving it or
adding a new feature. The midterm plan ([PLAN_MIDTERM_2026-12-24.md](PLAN_MIDTERM_2026-12-24.md))
is finished: P1 to P62 and decisions D2 to D9 are on master.

## What the check found

The ontology itself, interchange, packages, tenancy and actions are real and tested. The parts
that make the platform an *AIP* are mostly stand-ins, and the parts that let another project
*plug in* stop at reading and writing over HTTP. Each finding below was read in the code on
25 December.

- **No language model is ever called.** `app/model_gateway.py` has a real OpenAI-compatible
  adapter (`/chat/completions`, host allow-list, private-network guard, per-provider
  `external_calls_enabled`), but only `main.py` and `system_hardening.py` import it. Agent
  Studio picks tools by keyword (`aip_agents._select`) and answers from a template. The AIP
  Logic "Use LLM" block is `runtime._deterministic_llm` (echo, truncate, substring classify).
  AIP Assist says so on screen: "keyword matching over local metadata; no language model is
  used" (GOAL_HOME H15).
- **No model is ever fitted or served.** Training stores metrics made from a hash
  (`modeling._pseudo_metric`); inference is the mean of the features or an md5 bucket
  (`modeling._predict_records`). Since D5, release checks use measured metrics, but a
  server-scored evaluation measures that stand-in, so every submission on one dataset scores
  the same (GOAL_REPAIR R9 stays partly met).
- **An action cannot reach an outside system.** A "webhook" side effect writes an outbox row;
  `webhooks_ops.py` states that it makes no HTTP calls and returns a stored `mock_response`.
  Event subscriptions are evaluated only when someone pulls them. The Kafka publisher in
  `event_outbox.py` is real.
- **A second project has no runnable client.** `/osdk/generate-client` emits classes whose
  methods are `...`. `mcp_tools.py` is REST shaped like MCP, not the MCP protocol, and has no
  tool that applies an action. Project-scoped tokens (`project:<id>:<perm>`) already exist.
- **Correctness debt that is small and known.** The ontology generator still writes the
  `__manager.project_id` label that migration 0072 removed (the write hook drops it when it
  agrees, so no row is wrong today); two tables hold tenant work without a project
  (`ReliabilitySnapshot`, `SharedPropertyType`) while the orphan ceiling stays at 5 with 2
  measured; `/system/migrations` reports a constant instead of the Alembic head (R8); the
  unbounded-read scan sees no write path (R10); 44 route and method pairs still repeat a
  statement more than 6 times (K10); three package-form pane tests failed in one long browser
  run and pass alone.

## Items, in order

| # | Item | What it gives Jeehoon | Verified by | Size | Needs his decision |
| --- | --- | --- | --- | --- | --- |
| A1 | **Agents and Logic call a real model through the gateway, with ontology tools.** Agent invoke and the Logic "Use LLM" block send their prompt to a gateway provider when the project has one enabled, using OpenAI-style tool calling. Tools: object search, object read, aggregate, ontology function, and *propose action*. A proposed action is staged and goes to the existing approval flow; the model never applies one. Without a provider, today's deterministic behaviour stays. | An agent that answers questions about the ontology in words and drafts changes for a person to approve, running on a local model (Ollama, llama.cpp) or any OpenAI-compatible service he chooses. | A test against an in-process fake OpenAI-compatible server: tool calls are executed under the caller's permissions and property mask, a proposed action stays pending, a provider without `external_calls_enabled` is never called. | Medium–large | No |
| A2 | **An MCP server.** `POST /mcp` speaks MCP (JSON-RPC 2.0, streamable HTTP) with the same five tools as A1, authorized by a project token. | Claude Code, Claude Desktop or any MCP client can work with a project's ontology directly. | Protocol test: `initialize`, `tools/list`, `tools/call`; a token for project A cannot read project B. | Small–medium | No |
| A3 | **Outbound webhooks that deliver.** A webhook marked `live` is POSTed with an HMAC signature, retried with backoff and dead-lettered; action side effects and event subscriptions use it. Hosts must be on `WEBHOOK_ALLOWED_HOSTS` in production, with the gateway's private-network guard. Webhooks without `live` keep the stored mock response. | Other projects (the trading modules, for example) are told when an object changes or an action runs, instead of polling. | Tests against a local receiver: signature, retry, dead letter, refused host, and that existing mock webhooks are unchanged. | Medium | No |
| A4 | **Real models in ModelOps.** (a) *Bring your own model*: a submission can point at an HTTP model endpoint; evaluation and deployment call it. (b) A local fit for linear and logistic regression written in plain Python (no new dependency), stored with the submission and used at inference. `_pseudo_metric` and `_predict_records` remain only for submissions that declare no model. | A model from another project can be released through the gates on its own numbers; R9 can be met. | Tests: a fitted model beats the mean on a known dataset; two different models score differently; a BYOM endpoint is called and its answers measured. | Medium | No |
| A5 | **AIP chat panel.** The Assist panel talks to an agent (A1) when a provider is on: answers with citations to the objects and functions used, and Approve or Reject buttons on proposed actions. Without a provider it keeps today's keyword search and its honest label. | The AIP experience on screen, closing GOAL_HOME H15. | Playwright spec with the fake provider; typecheck and build. | Medium | No |
| A6 | **A Python client that runs.** `/osdk/generate-client?language=python` returns a single-file client using only the standard library: typed object sets (`where`, `fetch_page`, `aggregate`), links, functions and actions, authenticated by a project token. | A second project imports one file and works with the ontology in Python. | A test generates the client for a fixture ontology and runs it against the app. | Medium | No |
| A7 | **Semantic search.** Content sources and global search use gateway embeddings when a provider offers them; the hashed bag of tokens stays the fallback. | Search finds things by meaning, not only by spelling. | Tests with the fake provider's embeddings. | Small–medium | No |
| C1 | **Project records in one place, finished (T10, T11).** The generator stops writing the label; `ReliabilitySnapshot` gets a project; `SharedPropertyType` gets an optional project as interfaces did in D2; the orphan ceiling is locked at what is measured. | No table holds tenant work without saying whose it is. | Orphan audit at 0; migration test. | Small–medium | No |
| C2 | **Honest system status and wider scans (R8, R10, R13).** `/system/migrations` reports the Alembic head; the unbounded-read scan covers write paths; request cost measures POST routes. | The repo's own checks see the places its past defects came from. | The audits and their tests. | Medium | No |
| C3 | **Fewer repeated statements (K10).** Drive back the next routes over the ceiling, starting with `/decision/evaluate` and `/decision/scenarios`. | Faster decision screens on large object sets. | Suite-cost census; the over-ceiling count falls from 44. | Medium | No |
| C4 | **The three package-form pane tests.** Find why they fail only in a long full browser run and fix the cause. | A browser suite that passes the same way every time. | The full run passes on the measuring workflow. | Small–medium | No |
| C5 | **Marking permissions (R15).** Granting a marking permission requires `manage` on that marking; whoever creates a marking holds `manage` on it. | An administrator can no longer grant themselves the right to remove a marking. | Test: grant without `manage` is 403. | Small | **Yes, E1** |

Order of work: C1 and C2 first, as one small PR, because they are short and remove known
debt. Then A1, A2 and A3, the core of the round, in one PR. Then A4, then A5 and A6, then A7,
C3 and C4. C5 waits for E1.

## Decisions for Jeehoon

| # | Decision | My recommendation | Why |
| --- | --- | --- | --- |
| E1 | Who may grant permissions on a security marking (R15) | Only a holder of `manage` on that marking; the creator of a marking holds `manage` | Today an administrator can grant themselves REMOVE on any marking. GOAL_REPAIR R15 has waited on this choice since November. |

Nothing else in this plan needs a decision before it is built. A1, A5 and A7 call an outside
model only for a provider that an administrator creates and enables; none is created by
default, and which model to run (local or hosted, free or paid) stays his choice when he
creates one. A local model needs nothing installed on this platform's side; Ollama or
llama.cpp runs on his own machine.

## What is not in this round

- Tier B and Tier C acceptance (GOAL_2026-08-03) and the Postgres reference runs (B1, B5, B7):
  they need infrastructure and a measuring window, not code.
- The GOAL_HOME conditions built and waiting only for his look (H2 to H15 except H15, A10):
  marking them Met is his call after opening the screens.
- Floating panes (M8) and full-grid virtualization (N7e): no layout or table asks for them yet.

## How the round is delivered

On `claude/ontology-interop`, in about four PRs into `dev`, each merged when its 13 checks pass
with no conflict, then one release PR from `dev` into `master`.

## State

Answered 25 December: "Build it" (the plan), and "Yes, add the fix" (E1, so C5 is built).

| # | State | Where |
| --- | --- | --- |
| A1 | Done. Agents (`model_provider_id`, or a project provider with `agent_default`) and the Logic `llm` block (`provider_id`) ask the model through the gateway; at most 6 requests, 20 tool calls, 16 KB a result; sensitive values go as `***` unless the provider allows them; migration 0076 | `oms/app/ontology_tools.py`; `test_llm_tool_agents.py` |
| A2 | Done. `POST /mcp`, protocol 2025-06-18; Origin must be loopback or in `MCP_ALLOWED_ORIGINS`, Host loopback, the public host or in `MCP_ALLOWED_HOSTS` | `oms/app/mcp_server.py`; `test_mcp_server.py` |
| A3 | Done. `live` webhooks, signed, five tries with backoff, dead letters and redelivery; subscriptions push; connections go to the address that was checked; migration 0074 | `test_webhook_delivery.py` |
| A4 | Done. Local linear and logistic fits in plain Python, and bring-your-own endpoints whose secret must be named `MODEL_ENDPOINT_SECRET_*`; GOAL_REPAIR R9 met; migration 0075 | `oms/app/model_adapters.py`; `test_model_fitting.py` |
| A5 | Done. Assist chats with a model agent, cites, and puts Approve, Reject and Run on proposals; ran in a browser on GitHub Actions with the network mocked, never opened by hand | `frontend/tests/assist-chat.spec.ts` |
| A6 | Done. One standard-library file per project, run against the app under project tokens | `oms/app/osdk_python_client.py`; `test_python_client.py` |
| A7 | Done. `GET /search?mode=semantic&project_id=` and content-source retrieval use gateway embeddings; needs `execute` in the project | `oms/app/semantic_search.py`; `test_semantic_search.py` |
| C1 | Done. Migration 0077; GOAL_TENANCY T10 met (orphan ceiling 0); the generator stops writing the old label | `test_spt_projects.py` |
| C2 | Done. R10 and R13 met; R8 three of six parts; the 23 write-path reads the wider scan found are owned by the new R18 | `test_system_migrations_head.py`, `test_query_bounds_write_paths.py` |
| C3 | Done. 16 routes under the repeat ceiling; 41 pairs over it in the census at 0077, down from 44 | `docs/suite-cost-regressions-2026-12-14.md` |
| C4 | Done. The tests asked for `getByLabel("Package")`, which also matched the list of installed packages once an earlier test had installed one | `movement-contract.spec.ts`, `evaluator.spec.ts` |
| C5 | Done. Granting or revoking on a marking needs `manage` on it; a creator holds it; an old marking gets its first manager from a platform administrator; GOAL_REPAIR R15 met | `test_marking_manage.py` |
| Review | A separate reviewer read A1 to C1 and found ten defects; all are fixed with tests. The most serious: a model endpoint could be handed any server environment variable as its token; the MCP Origin check could be passed by DNS rebinding; "true"/"false" labels scored all-negative predictions as perfect | the tests above |
