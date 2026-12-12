# Resume here — the Foundry look work

Started 2026-09-24 and updated at the end of each working session. The last update was
2026-11-07, after the evaluator sweep went green (`dc689d9`); before that, 2026-10-10, after GOAL_HOME
H15, AIP Assist, the last of its stages. Read this first, then the goal. Check `git status` and `git log` against
it before trusting it.

## Where things stand

| Commit | What |
| --- | --- |
| `c08a73a` | [`UI_CONFIG.md`](UI_CONFIG.md), [`FOUNDRY_UI_PLAN_2026-09-24.md`](FOUNDRY_UI_PLAN_2026-09-24.md), [`GOAL_LOOK_2026-09-24.md`](GOAL_LOOK_2026-09-24.md), [`frontend/src/tokens.css`](../frontend/src/tokens.css) |
| `2b2e0c3` | **U1**: `oms/audit_style_tokens.py` counts undefined custom properties and raw colours |
| `836a67d` | **U2**: the route-payload gate weighs fonts |
| `20b5f20` | The census "before U1" ([`look-census-before-u1.json`](look-census-before-u1.json)), and the owner's decisions J, G, L, K and H |
| `e81cf4e` | Route cost fixed: the 663-byte `graphLayout` chunk folded into `dragdrop-vendor`, so graph and pipeline are back at their request ceilings |
| `4302225` | **U3**: `tokens.css` imported before `styles.css`; the seven undefined names resolve; `frontend/tests/look.spec.ts` begins |
| `00a620d` | **U4**: Source Sans 3 (400, 400 italic, 600) bundled from `@fontsource/source-sans-3@5.3.0` in `frontend/src/assets/fonts/`, with `fonts.css`, the preloads and `var(--font-family)` |
| `32d53a0` | This note |
| `0133bd8` | **U5**: body text 14px on an 18px line |
| `5e4bbdb` | The narrow top bar kept to its contents on short pages (`.app-shell` rows `auto 1fr`), found while measuring U5 |
| `fa95d93` | This note, updated |
| `abd02d3` | **U6, buttons**: `:where(button)` base, the ring as the border, primary and friends, opt-outs, the small canvas toolbar |
| `9797be1` | **U6, fields**: one base rule for text inputs, selects and textareas, a focus halo, disabled fields; U6 Met |
| `8735cf9` | This note, updated |
| `b686e61` | **U7, 1**: card titles 14px/16px 600, panels as ring-shadow cards, the `#f6f7f9` ground |
| `a6246f6` | **U7, 2**: panes and pane headers ruled with the divider |
| `ce87e4d` | **U7, 3**: tables — 30px uppercase muted header, 40px rows, `0 11px` cells, ink rules |
| `48937ed` | **U7, 4**: pane titles 14px 600; U7 Met |
| `1b05324` | This note, updated |
| `2b90ee3` | **U8**: `StatusBadge` takes its intent from the caller (`components/data/intents.ts`); 20px tags; OFFLINE no longer reads as success; warning text `#935610` |
| `17f4ec9` | **U9**: the sidebar in the original's dark gray, 400 labels, 600 on the active item; still 286px |
| `8bd4a56` | `test_route_payload_audit` proves the graph split by the graph screens' own bytes, not `shared < 500 KB`, which U8's re-baseline had broken |
| `ef69159` | This note, updated |
| `0537980` | **U10, 1 (Tag)**: the last hand-made tags use `StatusBadge`; the dead `.status-badge` selectors name `.badge` |
| `f598d63` | **U10, 2 (NonIdealState)**: `EmptyState`'s card centred with a 48px icon and an 18px muted title; 25 raw empty divs through `EmptyState inline` (raw-empty ceiling 32 → 7) |
| `764e10b` | **U10, 3 (SectionCard)**: every `Panel` has a 50px ruled header over a 20px body (`--panel-padding`); Object Explorer's inspector is a focusable region |
| `38b096a` | **U10, 4 (AppHeader)**: `Page`'s name is a 16px 600 `h1` in a 50px white bar running to the workspace's edges (`--workspace-gutter`) |
| `46bc6e3` | **U10, 5**: the 39 legacy alias uses moved to real tokens and the alias block deleted; U10 Met |
| `935f5d8` | **U11**: [`GOAL_FOUNDATIONS_2026-09-25.md`](GOAL_FOUNDATIONS_2026-09-25.md) states the plan's A goal; GOAL_LOOK Met |
| `2b87964` | This note, updated |
| `03a3237` | **A2**: `lib/storage.ts` guards storage; `ScreenBoundary` keeps the shell standing; `frontend/tests/trust.spec.ts` begins |
| `d5c8164` | **A3a**: Platform Graph no longer promises to expand neighbourhoods |
| `db24fe8`, `356ec94` | **A3b**: Automate says "disabled", not "paused" (the second commit regenerates a stale reference the first let through) |
| `d999cc3` | **A3c**: the release endpoint refuses a gate-blocked submission; the button reads the Gates tab (`oms/test_model_release_gate.py`) |
| `dfb3056` | **A3d**: Ops' test-event form has its own severity and source |
| `9cd9395` | **A3e**: Vertex draws the server's layouts and the filter's fade; A3 Met |
| `83fd189` | **A4**: both grant forms say they do not govern data access (`oms/test_grants_do_not_govern_reads.py`); A4 Met |
| `d9fe84a` | This note, updated |
| `7cb56ad` | **A9**: `frontend/src/apps.json` is the one app registry; the server's `WORKSPACE_VIEWS` is held to it (`oms/test_workspace_registry.py`); A9 Met |
| `15e664c` | **A8, 1**: `components/layout/Tabs.tsx` (`Tabs`, `SegmentedControl`); Decision and Ontology Health adopt; `Tabs` rides in `dragdrop-vendor` |
| `fcc6104`, `4d8697a`, `088f3e0`, `4e01505`, `59ec98e`, `129dea3` | **A8, 2–7**: Ops, ModelOps, Security and Control Panel, the drawer (tint), the artifact review (tablist), Delivery and the breakpoint; A8 Met |
| `f09a564` | The collaboration WebSocket and both event streams read their logs off the event loop (`oms/test_collaboration_socket_off_loop.py`) |
| `0a6613d` | This note, updated |
| `752572e` | **A7, 1**: `components/layout/Dialog.tsx`; the command palette and Object Explorer's action dialog adopt it (`frontend/tests/overlays.spec.ts`) |
| `108e8bc` | The owner's decisions: N (a), menus stay buttons; A5's existing media sets stay unassigned |
| `2d3bba0` | **A5**: search scopes incidents; media sets gain `project_id` (migration `0048`); the gate reads its checks once; four baselines re-recorded at `0048`; A5 Met |
| `715086b` | This note, updated |
| `294b5c5`, `09fabbe` | Another session's work: Security's grants picker named, every Security and Control Panel tab under axe; Data & Media's upload routes wrap at 375px |
| `f951fda` | **A7, 2**: `components/layout/Menu.tsx` and `placement.ts`, a disclosure that floats; the pipeline strip's unsaved-changes list adopts it; route payload re-baselined in the open |
| `67427c8` | **A7, 3**: `components/layout/Tooltip.tsx`; the canvas's zoom buttons and edge inserts and Workshop's Layout, Duplicate and Delete node adopt it; `Tooltip` and `placement` ride in `dragdrop-vendor` |
| `7b83488` | This note; `audit_ratchet_motion` locked at 0 (all 20 ratchets have fallen at least once) |
| `bee53c5` | Decisions U–X recorded as assumed (the plan's table) |
| `b0ffc66` | **A6, 1**: `routes.json`, `navigate`/`useRouteParams`/`navigateHref`, `workspace_routes.py`, Ops' `?tab=`, `UnknownResource`, ScreenBoundary cleared by a history step (`frontend/tests/routes.spec.ts`, `oms/test_workspace_routes.py`) |
| `8f243a7` | The shell-widths strip tests unroute with `ignoreErrors`, so a late canvas answer cannot fail them |
| `2dc19ba` | **A6, 2**: Data & Media's `?dataset=`; answers carry their id; quarantine and imports links from the table |
| `ccd7afb` | Another session: the evaluator's sweep covers every registered workspace and measures `main.workspace`'s scroll; it lands with 14 known failures |
| `fa8b6c7` | **A6, 3**: Pipeline Builder's `?graph=`; outputs, contracts and failures carry their pipeline; late creates never open over a move; the Command Center's newest pipeline scoped to the viewer |
| `82385c0` | This note, updated |
| `bf50b82`, `f634ead` | **A6, 4**: the builders' `?artifact=`; the list asked again before an id is called unknown; undo history cleared per artifact |
| `c2c0d2f` | **A6, 5**: Object Explorer's `?type=&object=`; latest-only queries tied to the type; the profile tied to its object and refreshable |
| `64738d4` | Another session: a long pipeline name wraps in the header |
| `ac32af8` | **A6, 6**: Ontology Manager's `?type=&section=&page=`; no hand-built workspace link left; route payload re-baselined |
| `98d896d` | **A6, 7**: Object Explorer's `?q=`, the first filter, replaced and never pushed |
| `e567069` | **A6 Met**: the final spec fails 22 of 24 at `38b096a`; default tier 27 of 27 |
| `27cc953` | This note, updated |
| `1270d0c`, `7c4c25d` | Another session: [`GOAL_HOME_2026-10-01.md`](GOAL_HOME_2026-10-01.md) stated at the owner's request, and GitHub's readiness fix merged in |
| `43ebe22` | **H1 Met**: the workflow strip gone; the pipeline page 106px, the builders' empty track gone, their canvas 279px, the notices 37px from 1101 up; `home.spec.ts` begins; raw colours 563 → 551 |
| `7c8b2a7` | **H16 Met**: each view's tab is "*App* · Ontology AIP"; no "React evaluator shell" |
| `46c5e99` | **H11a**: the sidebar's empty legacy block gone; the account keeps its place at the foot |
| `6d38a67` | **H6a**: `apps.json` categories (decision AA, assumed) and icons; `lib/apps.ts`; the palette shows both |
| `9728846` | `.top-actions` locked out of the shared classes |
| `743a293` | **H5**, the sidebar half: `lib/recents.ts`, resources recorded when resolved, links, "5 of 12, in this browser"; route payload re-baselined |
| `6452aa2` | This note, updated |
| `1893593` | **H7**, the rows: `components/shell/Sidebar.tsx`, `.shell-*` on tokens, the Applications dialog, `default_apps`, the narrow menu by category; raw colours 551 → 546; specs and critiques in `look-census/specs/h7_*` |
| `ff42622` | This note, updated |
| `7af8cc3` | **H9 Met**: `components/shell/Status.tsx` (a Status row, its popover asking on open) and the offline banner (`lib/backendReach.ts`); the header at the workspace's top; pipeline 100vh, canvas 173px; notices at the foot, all dismissible; two requests fewer per route; raw colours 546 → 534; route payload re-baselined |
| `955d0c2` | This note, updated |
| `dbcd351` | **H10 and H11 Met**: `components/shell/Account.tsx`, the Account menu (sign-outs disabled with a reason in local mode, Keyboard shortcuts from `lib/hotkeys.ts`, Open legacy shell, Documentation); `Menu` takes links and focus; `POST /auth/logout` returns `ended`; the header Legacy links gone; route payload re-baselined; spec and review in `look-census/specs/h10_*` |
| `0c889fb` | This note, updated |
| `49c5cfa` | **H2a**, search's server half: `GET /search` counts every match before the cut (a window count in the page's statement), `counts` per kind, a repeatable `kind`, `app_url` and `project_id` per row, Pipeline Builder graphs and builder artifacts searchable; `oms/test_search_totals.py`; request-cost baseline re-recorded for `/search`; spec, critique and review in `look-census/specs/h2a_*` |
| `7db5e9f` | This note, updated |
| `0933ef9` | **H2**, Quicksearch: `components/shell/Quicksearch.tsx` on Ctrl+J and the Search row (a lazy body in App's Dialog; chips; links; "Showing 25 of 30"); Ctrl+K stays the palette; Dialog locks the page, is React Flow's no-key zone, leaves a composing Escape alone and falls back to a menu's button; route payload re-baselined; spec, critique and review in `look-census/specs/h2_*` |
| `3827baa` | This note, updated |
| `77abe23` | **H3**, the search page: `workspaces/Search.tsx` at `/workspace/search?q=&kind=`, a lazy shell view (`apps.json` `views`, decision CM); kinds counted by one request, a kind asking for itself, "Showing 250 of 1,234 ... there is no next page" (no offset, CP); Quicksearch's All results; navigation's `isOpen`; route payload re-baselined; spec, critique and review in `look-census/specs/h3_*` |
| `965eb55` | This note, updated |
| `5e11784` | **H4**, Home: `workspaces/Home.tsx` at `/workspace` and `/workspace/home`, a lazy shell view (decision CV); "Welcome back, *name*", the search pill, Get started, Recently opened (Files and Projects), Apps "8 of 23" with View all; the sidebar's Home row; sign-in lands on `/workspace`; Command Center last in the registry; **H5 Met**; route payload re-baselined, home and search route-cost ceilings added by hand; spec, critique and review in `look-census/specs/h4_*` |
| `11c542d` | This note, updated |
| `0c33642` | **H6 Met**, the Applications launcher: `components/shell/Launcher.tsx`, a lazy body in App's Dialog opened by the sidebar's Applications row (decision DG); "All apps 23" and the nine categories counting the matches; rows that select, Open, and Create new only under a `create` its route can carry; H7's Applications dialog retired, the narrow menu keeps its directory; the IME's committing Enter refused in Quicksearch too; route payload re-baselined; spec, critique and review in `look-census/specs/h6_*` |
| `6f395bc` | This note, updated |
| `4d832fd` | **H8a**, the inbox bounded and counting: `GET /ops/inbox` takes `limit`, counts `total` and `unacknowledged` before the cut, lists `unacknowledged=true`, and says per row `app_url` and `can_acknowledge`; `tenancy` reads memberships once for every permission; Ops' inbox states its cut and disables a refused Acknowledge; `oms/test_ops_inbox_window.py`; suite cost raised by hand for two rows, named; spec and review in `look-census/specs/h8*` |
| `341bfd4` | This note, updated |
| `fb30eef` | **H8**, the Notifications popover: the row after Home, "Notifications, 3 unacknowledged", with the unread dot, one count per page load (decision DX: nothing polls); `lib/inbox.ts`, one store every inbox answer feeds in turn; the popover, Status's mechanics lifted into `components/shell/popover.ts`, a lazy list of the newest 20 unacknowledged, "Showing 20 of 57", subject links, Acknowledge (disabled with its reason where refused), View all to Ops' inbox; Ops' inbox and the popover ask again after either acknowledges; the OIDC tier's viewer step written, not run (ED); spec and review in `look-census/specs/h8_*` |
| `5bab667` | This note, updated |
| `b7482bf` | **A10a**, the approvals list bounded and totalling: `GET /approvals` takes `limit`, counts `total` before the cut, and says per row `can_decide` by the decision route's two gates (approve, not edit); `/ops/summary` counts pending approvals in SQL; Command Center's newest breaks ties by id; `/api/v1/approvals` changed with it (named); `oms/test_approvals_window.py`; suite cost raised by hand for one row, named; spec and review in `look-census/specs/a10*` |
| `07c3a1f` | This note, updated |
| `513e7bd` | **A10**, the approvals inbox: Ops' `?tab=approvals`, asked when it opens, on Refresh and after each decision; the newest 500 open approvals with "N of M", Approve and Reject in place with an optional reason, disabled with a reason naming both gates where refused; the decision held by the page, so a tab reopened mid-decision asks again; the row in its place takes focus a render took away; Ops' notice and error line there before they speak; "Pending approvals" and Command Center's "Open approvals" and note link to the tab (`navigation.follow`); `frontend/tests/approvals.spec.ts`; the OIDC tier's viewer step written, not run (EQ); spec and review in `look-census/specs/a10*` |
| `21438b0`, `11b5308` | This note, updated, and the stop recorded |
| `f0561cd` | **H12a**, the walkthrough's steps from one builder (`_workflow_steps`) for Command Center, workflow-state and the new `GET /ui-state/walkthrough`; true statuses; each step's `run`, `href` and `reason` by the route's own gates; the risk findings read rules once per project; tenancy 343; `oms/test_walkthrough_state.py`; spec, errata and review in `look-census/specs/h12*` |
| `701c201` | This note, updated |
| `8141988` | **H12**, the walkthrough panel: `components/shell/Walkthrough.tsx`, a dark 450px panel opened from the sidebar's Walkthrough row and Home's Get started, closed on every load; its steps a lazy chunk asking `GET /ui-state/walkthrough` on open, on Refresh and after any change on the page (`lib/workflow.ts`, one generation; the run in flight the page's); Run behind a confirm, Open moving this page, a refusal's reason; docked from 1680px, measured, over the app with the app inert from 1101 and a sheet below; Command Center follows a change made elsewhere; route payload and the transfer ceilings re-baselined in the open; `frontend/tests/walkthrough.spec.ts`; spec, errata and review in `look-census/specs/h12*` |
| `0878d2c` | This note, updated |
| `e1b19db` | **H13a**, favorites kept for the principal: migration `0049_principal_favorites` (`platform_favorites`, unique on principal, kind and target, in the order starred); `GET` and an idempotent `PUT /ui-state/favorites` answering the list; apps only, bounded by the registry (`workspace_routes.APPS`, which `WORKSPACE_VIEWS` is built from); a viewer may star (`VIEW_WRITES`); the browser-evidence writer records every test that executed as `ran`; the four baselines re-recorded at 0049; `oms/test_favorites.py`; spec, errata and review in `look-census/specs/h13*` |
| `e8a0cd3` | This note, updated |
| `420d94b` | **H13**, the stars, the section and Home: `components/shell/Favorites.tsx`, one store asked once per page load by the sidebar and replaced by each star's answer; Favorite in the launcher's details, confirmed, one write page-wide, keyed by its app; the APPLICATIONS section the current app first, then the starred apps, else the defaults; Home's Favorites after Apps; a late answer never takes the focused row; one request more on every route (FG, the gate sentence amended in the open); `frontend/tests/favorites.spec.ts`; the OIDC tier's viewer step written, not run (FW); review in `look-census/specs/h13_review.txt` |
| `2d569d6` | This note, updated |
| `be6d7ca` | **H14**, the rail: from 1101 a header toggle collapses the sidebar to a 51px rail by a class (`sidebar-collapsed`), this browser's choice read before the first paint; every item named, its tooltip its name (Tooltip's new `off`, Menu's `tip`); Recent expands the sidebar with its list open; `--shell-sidebar-column` read by the grid, the walkthrough and the notices; the map follows its container; `frontend/tests/rail.spec.ts` and twelve collapsed copies in `shell-widths.spec.ts`; route payload re-baselined; review in `look-census/specs/h14_review.txt` |
| `b4d4d7d` | This note, updated |
| `0221e0a` | **H15**, AIP Assist: the sidebar foot's first row opens `components/shell/Assist.tsx`, a lazy body in App's Dialog that says where its answers come from (keyword matching over local metadata, no language model) before anything is asked; Find sends the keywords once to `GET /search`, kind words narrowing the kinds and words inside a kind's name left out and named; each match a link to its `app_url`; `Dialog` gives focus to the trigger when a width has hidden the opener; `frontend/tests/assist.spec.ts`; the OIDC tier's viewer step written, not run (GN is the owner's call); spec, errata and review in `look-census/specs/h15*` |
| `9e98c9d` | This note, updated |
| `7e9b5b6` | The header-tabs fix ported by hand from `claude/ecstatic-aryabhata-bf9a64` (never merged), with the tab bar's ring, the page's gutter at 1100 and below (not under a dialog) and the room above Security's tabs that the review added; the header describe in `shell-widths.spec.ts` and `shell-scrollbars.spec.ts` |
| `dc689d9` | The evaluator sweep green, on the port: Data & Media's and Analytics' pickers named, Analytics' note muted by the token, Automate's tables named regions that take focus, a metric's value broken where it has no break; four tests in `evaluator.spec.ts`; the browser-evidence baseline re-recorded from the green run; `fullcheck.py` excuses nothing; spec, critiques, reviews and 29 mutations in `look-census/specs/sweep_green*` |

GOAL_LOOK: **Met, U1–U11.** Never push tags; this session has pushed nothing (`7c4c25d` reached
GitHub from another session). [`GOAL_FOUNDATIONS_2026-09-25.md`](GOAL_FOUNDATIONS_2026-09-25.md):
A1–A6, A8 and A9 are Met; A7 is Open only as an owner of `raw_colour_ceiling`, which GOAL_HOME H7
now also owns, so A7 can be marked Met on the owner's word. The work is in
[`GOAL_HOME_2026-10-01.md`](GOAL_HOME_2026-10-01.md): H1 and H16 are Met; H11 (sidebar half), H6
(registry half), H7 (the rows), H2a (search's server half), H2 (Quicksearch, Met on the owner's BV), H3 (the search page, Met on BV and CP), H4 (Home, Met on CX, DA and DE), H8a (the inbox's server half), H8 (Notifications, Met on ED, the OIDC tier run), A10a (the approvals list's server half), A10 (the approvals inbox, Met on EQ), H12a (the walkthrough's server half), H12 (the walkthrough panel, Met on FE, the OIDC tier run, with EW and FA the owner's calls) H13a and H13 (favorites, Met on FW, the OIDC tier run, with FG and FI the owner's calls), H14 (the rail, Met on FY, its width) and H15 (AIP Assist, Met on GN, where it opens) are in, and H5, H6, H9, H10 and H11 are Met; the rest is Open. H7 cannot be Met
until the owner settles decision H: the goal assumed (b), 230px, where the owner decided (a), 286px.

**Decided 2026-09-26:** N (a), tabs and menus stay buttons; and for A5, existing media sets stay
unassigned until someone assigns them.

**Decided 2026-09-25**, recorded in the plan with the options offered:
- J (a): `tokens.css` imported whole.
- G (a) and L (a): Source Sans 3 (400, 400 italic, 600), vendored as woff2 with its licence and
  a checksum header.
- K (a): body text 14px on an 18px line.
- H (a): the sidebar takes the original's colours and keeps 286px.

I, M and N are still undecided, and the goal assumes their option (a).

## First ten minutes back

1. Run `git status`. Only this file may show as changed; anything else is new since this was
   written.
2. Re-run the checks:

   | Command | Expected |
   | --- | --- |
   | `python oms/verify.py --fast` | 25 of 25 |
   | `python oms/test_style_tokens_audit.py` | 51 assertions (0 undefined names, 0 references, 534 raw colours, no alias used or defined) |
   | `python oms/test_route_payload_audit.py` | 41 assertions, shared closure 574 KB (the record's) |
   | `python oms/audit_route_payload.py` | 19 routes, shared 574 KB against a 588,243 B record (re-baselined at `8141988`, H12) |
   | `python oms/audit_route_cost.py` | passes; no route issues more requests than it did |
   | `python oms/audit_frontier.py` | every gap owned; the largest is `raw_colour_ceiling` 534, held by GOAL_FOUNDATIONS A7 and GOAL_HOME H7 |
   | `python oms/audit_ratchet_motion.py` | 0 ≤ 0 |
   | `python oms/test_workspace_registry.py` | 124 assertions (23 apps, 2 legacy-only views, the search and Home views, the launcher) |
   | `python oms/test_search_totals.py` | 178 assertions (search's totals, counts, kinds, scope and ranking) |
   | `python oms/test_ops_inbox_window.py` | 57 assertions (the inbox's bound, counts, order, scope, who may acknowledge, links) |
   | `python oms/test_approvals_window.py` | 68 assertions (the approvals list's bound, total, order, scope, who may decide, the three counts agreeing) |
   | `python oms/test_walkthrough_state.py` | 312 assertions (one builder, true statuses, runs as given, refused by the route's gates, lean) |
   | `python oms/test_favorites.py` | 105 assertions (principal-scoped, in the order starred, bounded by the registry, idempotent, refused by name) |
   | `cd frontend && PYTHON_BIN=python npx playwright test look.spec.ts home.spec.ts --project=desktop-1280` | all pass (needs a current build); `home.spec.ts` holds H1, H16, H11, H6a, H5, H7, H9, H10, H2, H3, H4, H6 and H8; `approvals.spec.ts` holds A10; `walkthrough.spec.ts` holds H12 (16 tests); `favorites.spec.ts` holds H13 (8 tests); `rail.spec.ts` holds H14 (11 tests); `assist.spec.ts` holds H15 (11 tests) |

3. If `frontend/dist` is stale, rebuild it with `python oms/measure_browser_evidence.py --build`.
   Check first that port 8010 is free, since another session may be serving it.

## Next: every GOAL_HOME stage is in; the owner's decisions

1. **Every GOAL_HOME stage is in.** H15 is in at `0221e0a` (Met on GN, where AIP Assist opens, the owner's
   look call; its OIDC viewer step written, not run). Its review is in `look-census/specs/h15_review.txt`.
   What is left is the owner's: the decisions in 2, the OIDC tier's runs (they need Keycloak), H7b
   (decision H) and `raw_colour_ceiling` (534, held by GOAL_FOUNDATIONS A7 and H7). Do not start new
   stages unasked.

   H14 is in at `be6d7ca` (Met on FY, the rail's width, the owner's look call). Its review is in
   `look-census/specs/h14_review.txt`; the collapsed covered band is the Workshop at 1101 alone.

   H13 is in: H13a at `e1b19db` (migration 0049, the four baselines re-recorded) and the client at
   `420d94b` (Met on FW: run the OIDC tier's new viewer step, which needs Keycloak; FG and FI are the
   owner's calls). Reviews in `look-census/specs/h13a_review.txt` and `h13_review.txt`.

   Stage 7 is in so far as H12: H12a at `f0561cd` and the panel at `8141988` (Met on FE: run the OIDC
   tier's new viewer step, which needs Keycloak; EW, where it docks and covers, and FA, steps only,
   are the owner's look calls; FB leaves Command Center's own stepper as it was). The review's
   seventeen findings and their fixes are in `look-census/specs/h12_review.txt`.

   Stage 6 is in: H8 at `fb30eef` (Met on ED) and A10 at `513e7bd` (Met on EQ: run the OIDC tier's
   new viewer steps, which need Keycloak). Stage 5 is in: H4 (Met on CX, DA and DE) and H6, Met.
   Stage 3 is done but for H7b (decision H).
2. **Decisions assumed, not decided:** U–X (the plan's table), and GOAL_HOME's H (b) as H7b, T,
   X (b), Z (Home is the default route), AA (the nine categories, our own; reading the
   original's needs the owner's Chrome), AB–AR (how the sidebar's rows read, at H7) and AS–BA
   (Status and the banner, at H9), BB–BL (the Account menu, at H10), BN–BU (search, at H2a) and
   BW–CL (Quicksearch, at H2), CM–CU (the search page, at H3), CV–DF (Home, at H4), DG–DQ (the
   launcher, at H6, where DO and DP are the owner's but do not gate it), DR–DV (the inbox, at
   H8a), DW–ED (Notifications, at H8), EE–ER (approvals, at A10a and A10), ES–FE (the walkthrough,
   at H12a and H12), FF–FW (favorites, at H13a and H13), FX–GG (the rail, at H14) and GH–GS (AIP Assist, at H15). BA, BM, BN, CP, DX (no polling), ED, EQ, FE
   and FW (the OIDC tier's runs), FG (a request on every route for favorites), ET (the next step past the optional import), FA (steps only), FB (Command
   Center's own stepper), FI (a viewer may star), FV (browser evidence re-recorded at 0049), EF (self-approval), EG (500, newest first, no offset), EH
   (the optional reason) and ER (decision Q's bulk decision) are the owner's outright, and CX, DA, DE
   and EC, EW (where the walkthrough docks and covers), FY (the rail's width) and GN (where AIP Assist opens) are the owner's look and wording calls;
   H2 waited on BV alone, H3 on BV and CP, H4 on CX, DA and DE, H8 on ED, A10 on EQ, H12 on FE, H13 on FW, H14 on FY, H15 on GN. CP: no offset, so matches past the best 250
   of one kind for one text are reachable only by narrowing; H3b would add one to `_search`. BN: automations, workbooks and Vertex graphs are
   held out of search until each has a project and a screen, though the goal named them. BV is
   closed: on 2026-11-12, R16 step 4 of `GOAL_REPAIR_2026-08-23.md` stopped object rows matching
   on, being titled by or showing a masked property for a caller without `view_sensitive`, so H2
   waits on nothing and H3 on CP alone. BM: a sign-out goes on to `/auth/login`, and with no RP-initiated logout a live
   identity-provider session signs straight back in. BA: a notice still covers a control
   from 1101 to about 1150 and at 768 on Ontology's health page, until dismissed. Decision H
   itself was decided (a) by the owner, so H7b reopens it. Ask the owner.
3. **The evaluator sweep is green** since `dc689d9`. Its sixteen failures (another session's
   `ccd7afb`) each have a test that fails on `9e98c9d` and makes or answers its own data, the
   two that needed a used database included, and the header-tabs fix they needed
   (`claude/ecstatic-aryabhata-bf9a64`) is ported. The two sessions that left them, "Fix Control
   Panel's sideways scroll at 375px" and "Make evaluator's overflow check read the workspace",
   are archived and their worktrees removed. `known_failing` stays empty (FV: the browser-
   evidence writer records every test that executed as `ran`, failures included), so a failure
   in the sweep is a regression.
4. The default tier suggests re-measuring `tier-a-baseline.json` (46.4 days old at H15).
5. **The Platform Graph retry is fixed.** The test at 1366 timed out because
   `/project/readiness` built the whole project snapshot on every page load. That was 1.0 s of
   Python per call late in a run, and calls queued two dozen deep. Readiness now reads only the
   snapshot's collection names, and the test takes 0.6 s with no retry. The details are in
   `GOAL_FOUNDATIONS_2026-09-25.md` under A8. It was not the WebSocket (`f09a564`), the SQLite
   lock wait or the thread limit.
6. **A migration re-records four baselines.** Adding one stamps query-bounds, request-cost,
   suite-cost and browser-evidence as past their life. Re-record them:
   `audit_query_bounds.py --set-baseline`, `audit_request_cost.py --write-baseline`,
   `measure_suite_cost.py` (about 20 minutes) and then `audit_suite_cost.py --write-baseline`,
   and a full run. The suite-cost census is also the only check that sees repeated query
   shapes: run it after any backend change.

## How each step is measured

- **The census** is [`look-census-before-u1.json`](look-census-before-u1.json). Its screenshots
  and reports are in `look-census/` at the repo root, which is local and excluded in
  `.git/info/exclude`: `before-u1/`, `after-u3/`, and `noise-u3/` (two runs of one build).
  `look-census/record_census.py` writes a record from a step's folder.
- **The full six-project run:**
  `PYTHON_BIN=python python oms/measure_browser_evidence.py --run --out <abs path>`, then
  `python oms/audit_browser_evidence.py <path>`. It takes about 8 minutes, and Playwright wipes
  `frontend/test-results/` each run, so copy the screenshots out straight away.
- **Route cost:** `PYTHON_BIN=python python oms/measure_route_cost.py`, then
  `python oms/audit_route_cost.py`.
- **Screenshots are noisy.** Two runs of one build differ on 15 of 55: map, models, object
  explorer, ontology, pipeline, workshop and the industrial report. Decision and Ops are stable.
  The census's tablet-768 pipeline image was taken mid-load. Before any screenshot comparison
  (U5), take the before set twice just before the change and mask what moves between the two.
- **Negative runs rebuild dist:** fix, see green, break, build, see red, restore, build, see
  green. Check that the restored files are byte-identical and that the source hash matches.
- **The step loop and its tools.** The harness scripts are kept in the local, git-excluded
  `look-census/tools/` (copied there from the session scratchpad at the stop, since a new session
  gets a new scratchpad):
  - `negrun2.py <mutations.py>`: each mutation applied, the frontend built, the named tests run,
    every file restored byte for byte, and the tree's hash checked at the end. A mutations file
    defines `MUTATIONS = [(label, [(relpath, old, new), ...], spec, grep)]`; see
    `example_browser_mutations.py` (A10's 47). Run it in the background with `NEG_BATCH=-1`, and
    never edit `frontend/src`, `frontend/tests` or `oms` while it runs.
  - `neg_repair.py <mutations.py> [--fix]`: after a harness was stopped, finds a mutation left in
    the tree.
  - `example_python_mutations.py` (A10a's 23): the same for a pytest, restoring each file itself.
  - `fullrun.py <step>` then `fullcheck.py <step>`: the six-project run on port 8021 into
    `look-census/<step>/`; it names every failure and flake, and exits 1 on any failure or a
    sweep short of every route in every project.
  - `example_docs_note.py` and `example_resume_update.py`: how a step's GOAL_HOME note, decisions
    row and this note were written, by anchored edits that keep each file's line endings.
  - `spec_workflow_h12.js` and `review_workflow_example.js`: the spec and review workflows, to
    adapt for each step.

  One step, as H8, A10a and A10 were done:
  1. A spec workflow (three readers, a spec, three critiques), its output saved to
     `look-census/specs/<step>_*`; take most critiques.
  2. Implement, `npm run build`, then the targeted tests: `cd frontend && PYTHON_BIN=python
     PW_PORT=8021 npx playwright test -c pw.local.config.ts <spec> --project=desktop-1280
     --reporter=line --retries=0 -g "..."`.
  3. Every claim run once failing with its part removed (`negrun2.py`, or a Python harness).
  4. An adversarial review workflow (lenses, each finding put to two refuters) on a snapshot of
     the changed files taken when no harness is running; fix what it confirms, with a mutation
     for each fix.
  5. Gates: `measure_browser_evidence.py --build`; truncation, inert controls and style tokens with
     `--write`; style scope `--set-baseline`; primitives, UI states, pane layout, tenancy; payload
     (re-baselined when it moves past the tolerance, by name); route cost measured and audited;
     suite cost after a backend change; the fast tier.
  6. The six-project run and the default tier (`python oms/verify.py`, about 27 minutes; they can
     run together). Docs (the GOAL_HOME note and decisions row, the plan's row), the commit, this
     note in its own commit, and memory.

## House rules this work follows

- **Condition bullets:** `- **U4 — Title.** **Open|Met** — …`. `audit_frontier` reads only the
  title and the first 120 characters of the body when deciding who owns a ceiling.
- **Negative runs:** every test is shown to fail with the thing it defends removed, with its own
  message, and the goal quotes the messages.
- **K8:** a lowered ceiling is re-recorded in the same change. `audit_ratchet_motion` allows one
  ceiling recorded twice without falling, and that allowance is used (1 ≤ 1). It reads only
  top-level `*_ceiling` keys.
- **A new audit** touches seven places; the template is commit `27d4045`, and U1 follows it.
- **Commits:** one per step, each measured, on `master`, only when the user asks, never pushed,
  with the `Co-Authored-By` trailer.
- **Test hooks stay:** panels keep `section.panel > header.panel-header > h2`; the classes tests
  use stay on the root element; control heights are `min-height`.

## Gotchas met so far

- **Python:** `oms/venv` is broken; it points at a Python 3.13 under another user. Use the
  system Python 3.12 with `PYTHON_BIN=python`, because the Playwright config otherwise falls to
  the Windows Store `python3` stub.
- **Port 8010** may be another session's; don't kill it. The memory note has the port-8011
  override recipe.
- **Line endings:** files are CRLF in the working tree (`core.autocrlf=true`). A scripted edit
  that matches `\n` silently misses. This happened once in a U3 negative run, which had to be
  redone.
- **Throwaway worktrees for measuring builds:** link `node_modules` with `cmd //c mklink //J`,
  and remove the link with `cmd //c rmdir` *before* `git worktree remove --force`.
- **The fast tier runs no `oms/test_*.py`.** A baseline change can break one unseen, as U8's
  payload re-baseline broke `test_route_payload_audit`. After re-baselining anything, run that
  baseline's own test, and run the default tier (about 25 minutes) before believing a step.
  Don't rebuild `dist` while it runs.
- **Gate commits on the fast tier's exit code**, not on `| tail`. Piping swallowed a failure
  once (`db24fe8`). Use `python oms/verify.py --fast > log; rc=$?`.
- **The route-cost measurement clears `frontend/test-results`.** Copy a run's failure
  artifacts (traces, error context) before measuring route cost.
- **Scratch specs** in `frontend/tests/` get picked up by full runs. Delete them, and their
  `.git/info/exclude` line, before measuring.
- **Git Bash** rewrites `/route` arguments (`MSYS_NO_PATHCONV=1`). Heredocs can mangle
  backslashes; write regex scripts with the Write tool.
- **A negative run that fails in setup proves nothing.** Four Menu mutations first failed at
  "typing into a node's form did not count as unsaved": editing a second node raced the form
  switching over. Read where each failure lands, fix the setup, and run the mutation again.
- **The pipeline page at 1280×900:** the strip sits in no scroll box; the pane host scrolls, and
  typing into the node form scrolls it away from the canvas (call the canvas back before a
  lasso). The zoom buttons sit at the canvas's foot, below the pane host's fold, so
  `scrollIntoViewIfNeeded` before any `mouse.move` onto them. The selected node's context menu
  opens to its right, tall enough at 1.35 zoom to cover both edge inserts; select d.
- **A lasso covers what it crosses.** Its rectangle lies over the canvas, so a test that ends
  a lasso on a button proves nothing about that button's pointer handling; hold a button down
  from bare page instead.
- **Late-run backend stalls** can fail a test whose route handler fetches after the test ends
  (the shell-widths strip test once, teardown past 45 s). It passed alone and in the next run;
  the stall was readiness's queue, fixed with the retry (item 5).
- **The evaluator sweep has no known failures** since `dc689d9`; a failure in a full run is a
  regression until shown otherwise.
- **Playwright can orphan its web server on Windows.** A later run then fails with "port 8021
  is already used". Find the uvicorn on the port (`Get-NetTCPConnection -LocalPort 8021`), check
  its command line is this session's, and stop it. Never touch 8010.
- **A test that relies on data it did not make passes in a full run and fails alone.** Negative
  runs start from a fresh database, so they find it: create what the test reads.
- **The original** is signed in only in the user's Chrome. Use Claude in Chrome read-only and
  never type credentials, and ask before using it. The JS tool returns about 1,000 characters;
  write results into an `<article>` and read them with `get_page_text`.
- **Never `git stash` to compare an audit with HEAD.** An audit rewrote
  `docs/enforcement-runs.json` while the work was stashed and the pop refused; untracked files are
  not stashed at all. `git checkout -- docs/enforcement-runs.json` then `git stash pop` recovered it.
- **A new control named like a test's target breaks that test.** `getByRole("button", { name })`
  matches by substring, so the first sidebar recent named after a dataset failed seven Data &
  Media tests. A place belongs in a link, which is also right; scope a test's own locators to
  `main.workspace` where a name can repeat.
- **Lucide's `Map` shadows the built-in `Map`** when imported by name; `lib/apps.ts` imports it as
  `MapIcon`.
- **Start long runs with the tool's background option**, not `&`: a backgrounded `&` gives no
  completion notice.
- **A negative-run batch longer than ten minutes** moves to the background, and a background task
  is stopped at thirty: split a long batch, and after any stop run
  `look-census/tools/neg_repair.py <mutations>` to find a mutation left in the tree.
- **Stopping a negative-run harness mid-mutation leaves the mutation in the tree.** An inserted
  line keeps its anchor, so a check for the old text misses it; `neg_repair.py` now looks for the
  new text when the old is inside it. Run it after any stop, and before trusting a later batch.
- **A spec imports frontend source** (`truncation-sites.spec.ts` imports `src/api/opsApi`): a
  module on that import chain that touches `window` at load stops every test from running, and a
  full run then "records no tests". Guard such code with `typeof window`.
- **SQLite stores JSON with its non-ASCII escaped** (`\uXXXX`, the default `json.dumps`), so a
  `LIKE` over a JSON column cannot find a Hangul or accented value; search matches an object's
  name through `->>`, which decodes it. SQLite's `lower()` folds ASCII alone, so search registers
  `search_fold` (Python's `lower()`) on each SQLite connection in `database.py`.
- **`test_worker_daemon.py` can fail under load**: its waits are 3 and 5 seconds. It failed once
  in a default tier while other sessions ran, and passed alone three times and in the next tier.
- **A review that reads the tree must not overlap a negative-run harness**, which mutates it.
  Snapshot the clean files (and `git diff HEAD`) to the scratchpad and point the reviewers there,
  as at H10; and never mutate a file by hand while a harness is running. A snapshot taken while a
  harness runs can hold its mutation: A10's held one, an inserted line whose anchor stayed, and three
  reviewers duly reported it. Take the snapshot before the harness starts or after it ends.
- **Workflow script files must be LF.** Python's `write_text` on Windows writes CRLF, and the
  Workflow tool refuses the CRs as hidden control characters.
- **An Escape from a control that unmounts does not bubble on.** React unmounts it in the
  microtask after the first listener, and the rest of the dispatch finds no fiber: so a test that
  presses Escape from such a control cannot prove a `stopPropagation`. Press it from the trigger.
- **Two modals each take Escape and Tab** (`Dialog` has no stack); App's Ctrl+K opens no palette
  over another dialog since H7.
- **The truncation gate declares deliberate cuts** in `DELIBERATE_CUTS` in
  `oms/audit_table_truncation.py`, and the baseline's `na` must hold the same name; a retention cap
  goes there, through one helper.

## Numbers to hold on to

| Measure | Value after U11 |
| --- | --- |
| Route payload | held at `0221e0a`: shared 600,442 B, 2,944 B over the record and inside the tolerance (H15's row, the lazy stub, `Dialog`'s fallback and the styles; AIP Assist is a 4,840 B lazy chunk); re-baselined at `be6d7ca`: shared 597,498 B (H13's 4,682 B, its store, star and section, and H14's 4,573, the rail's toggle, tooltips and styles; the map's route 188 B more for its resize); at `8141988`: shared 588,243 B (A10's 1,249 B and H12's 8,122: the walkthrough's styles about 5.6 KB, its frame, the generation and run stores, the media hook and App's wiring about 2.5 KB; the steps are a 5,027 B lazy chunk, outside every closure; Ops' route 681,949 B); at `fb30eef`: shared 578,872 B (H8's row, its icon, the inbox store, the lifted popover hook and the styles, about 4.6 KB; the Notifications list is a 3,209 B lazy chunk, outside every closure); at `0c33642`: shared 574,188 B (H6's styles, the lazy stub and overlay arm, less H7's dialog, about 5 KB; the launcher is a 4,072 B lazy chunk, outside every closure); at `5e11784` 569,179 B (H4's styles, the Home row and its icon, the lazy stub, the views row and navigation's drawn views about 3.2 KB; Home is a 4,569 B lazy chunk); at `77abe23` 565,997 B (H3's styles, All results, the lazy stub, the views row and `isOpen` about 3.2 KB; the page is a 4,234 B lazy chunk that imports Quicksearch's 4,785 B); at `0933ef9` 562,751 B (H2's styles, overlay and Dialog about 4.9 KB; Quicksearch's body is a 4,368 B lazy chunk); at `dbcd351` 557,821 B (H10's `Menu`, hotkey tables and Account about 7.4 KB); at `7af8cc3` 550,382 B (H7's sidebar about 6.4 KB, H9's status 3.8 KB); at `743a293` 540,188 B; earlier at `ac32af8` and `f951fda` |
| Route cost | 292 requests on open across 18 routes after H13, every route at its ceiling and none above: H13's favorites read took the one request of room each had (FG, the goal's gate sentence amended in the open); no request ceiling moved. Before H13, 274 across 18 routes after H12, each one under its ceiling: H9 freed two and H8's count takes one (decision AY). The transfer ceilings were re-recorded for all eighteen at H12 from one measurement, since command-center and object-explorer had passed September's record plus 15%; each route carries about 75 KB more than then. One reading taken straight after a full run once gave Automate 8, and it read 13 when measured again |
| Six-project run | 692 passed at `dc689d9`, 0 failed, none flaky, the evaluator sweep 150 of 150; 651 at `0221e0a`, 3 flaky (concurrent-drags, graph-editor, home); 642 at `be6d7ca`; 619 at `420d94b`; 611 at `8141988`; 591 at `513e7bd`; 582 at `fb30eef`; 573 at `4d832fd`; 572 at `0c33642`; 564 at `5e11784`; 551 at `77abe23`; 538 at `0933ef9`; 528 at `dbcd351`; 520 at `7af8cc3`; 512 at `1893593`; 504 at `743a293`, each with the evaluator sweep's 16 known failures (another session's), fixed at `dc689d9`. 483 passed at `98d896d`. 432 passed at `67427c8`, 0 failed, none flaky. Earlier: 399 passed, 1,239 skipped, 0 failed; baseline re-recorded at A5, migration head `0048` (1,638 entries). The Platform Graph test at 1366 usually retries once | Known single retries under full-run load: movement-contract, the evaluator's Ctrl+K, the map's feature count, and `net::ERR_NO_BUFFER_SPACE` on a reload. Each was clean when repeated |
| Style tokens | 0 undefined names and references; 0 legacy alias uses (the block is gone) |
| Raw colours outside `tokens.css` | 534 after H9, 546 after H7, 551 after H1 (661 at U1's census); held by GOAL_FOUNDATIONS A7 and GOAL_HOME H7 |
| Raw empty states | 7 (`audit_ui_states`), from 32 |
| Look tests | 29 in `look.spec.ts`, 12 in `trust.spec.ts`, 22 in `overlays.spec.ts` (Dialog 2, Menu 7, Tooltip 13), 24 in `routes.spec.ts`, each shown to fail with what it defends removed |
| Tenancy | `unscoped_reads_ceiling` 344, `tenant_orphan_ceiling` 50 (from 52 at A5) |

## Other open threads

Three security findings noticed along the way were filed as separate tasks in the desktop app:
Object Explorer masking; Object Explorer action binding and the search cut; and search
incidents and media-set scoping.
