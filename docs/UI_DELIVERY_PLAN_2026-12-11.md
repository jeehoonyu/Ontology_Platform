# Ontology Platform UI and functionality plan

11 December 2026 · Source revision `5961f12` · Follow-up to the [September roadmap](FOUNDRY_UI_PLAN_2026-09-24.md) and [illustrated interaction research](FOUNDRY_UI_RESEARCH_2026-09-12.md)

> Execution continues in the [14 December correctness revision](UI_DELIVERY_PLAN_2026-12-14.md), which reconciles this page against the current tree. This page is kept for its findings and release history.

## Chart, map and aggregation release

**Charts** · Choose Bar, Donut, Line or Area under Dashboard. Group by a category or date and select Count, Sum or Average. Sum and Average use the selected measure and skip missing or nonnumeric entries. Bars and donuts show the top 20 groups. Line and area charts show the first 100 groups in numeric then lexical order. Use ISO dates for chronological order.

**Maps** · The default map uses bundled Natural Earth boundaries. Turning on Street layer requests visible tiles from OpenStreetMap and reveals the viewed area to that provider. Failed tiles fall back to the offline layer. Above 400 visible records, the server groups points into cells. Click a cluster, zoom and use Search this area to query the visible extent. Fit all clears the map extent. Location search matches displayed labels. Dashboard filters still apply to the entire dataset.

**Data** · Workshop requests column metadata for the selected project. The read-only query endpoint checks dataset access and computes counts, grouped measures, filters and map cells. Table pages return up to 100 records. Table tools work on the loaded page. Filter menus show the first 500 distinct values. Both previews and published dashboards use this path.

**Scale check** · The [50,000-row browser test](../frontend/tests/workshop-scale.spec.ts) checks line sums, area averages, donut counts, pagination, the 25,000-row filtered subset, map bounds, clustering, tile failure and response size. The existing JSON store still requires server scans and aggregation memory grows with distinct group count. Benchmark production data and concurrent users before setting latency targets.

## Workshop dashboard release

1. Add Metric, Filter, Chart, Map and Object table widgets in Workshop. **Bind data** sets the default dataset. **Dashboard** opens the layout editor.
2. Add and name sections. Drag the corner or adjust width and minimum height. Width uses 3–12 columns and narrow screens stack sections. Drag a widget onto another to insert before it, or onto the end target to append. Move to and the arrow buttons provide keyboard alternatives. Escape cancels a drag. Apply layout records the changes as one undoable edit.
3. Select a dataset per widget or inherit the default. Set a chart grouping field and two map coordinate fields. Filters affect widgets using the same dataset. The map uses a bundled Natural Earth country layer and reports skipped coordinates. The Locations list exposes marker details without a pointer.
4. Preview saves first. Publish records the current revision using the existing permission and lock checks. Open published opens a read-only page. Its layout and bindings stay on the last published revision until republished. Records are live and use the viewer’s access. Publishing grants no permissions.

**Verification** used local drafts and two datasets. The browser checks cover layout, cross-section movement, undo and redo, invalid coordinates, filter isolation, publish failure, draft isolation and republishing. Denied responses were simulated. See [dashboard tests](../frontend/tests/dashboard.spec.ts) and [data tests](../frontend/tests/workshop-live.spec.ts).

**Remaining work** includes production permission checks, concurrent editing tests and indexed storage for high-cardinality datasets. Other workspaces remain on the roadmap.

## Implementation update · First editor release

- **Pipeline** now opens in Pan mode. Use Select to draw a rectangle and drag a selected card to move the group. Fit frames the visible cards. Palette drags show an outline. In the browser, a blank drag moved the view without enabling Undo. One Undo restored both connected nodes after a group move.
- **Workshop** now has Pan, Select and Snap controls. Drop Metric, Filter and Object table, choose a project dataset in Bind data, then open Preview. The preview saves pending edits and identifies the revision. Validate graph remains available separately. In the test dataset, selecting status = open changed the count from 3 to 2 and returned IDs A and C. Clearing the filter restored A, B and C. The binding survived reload. Empty and access-denied responses were simulated separately.
- **Scope** is a responsive preview ordered by graph position, with a shared dataset, a count metric and session filters. It reads dataset records into the browser. The dashboard release above extends this initial version.

## December browser retest and revised priorities (before implementation)

The production frontend build passed. I tested new drafts against an isolated local database. The [Foundry tenant](https://digitalglobe.usw-17.palantirfoundry.com/workspace/narrative/) redirected to Palantir login. The comparison uses the [September live review](FOUNDRY_PLATFORM_UI_REVIEW_2026-09-11.md) and current [Workshop layout documentation](https://www.palantir.com/docs/foundry/workshop/concepts-layouts). The proposed tests below are release criteria.

| Interaction | December local browser result | Foundry comparison and decision |
|---|---|---|
| Build a pipeline | Dropping Input Dataset then Filter created two nodes with a visible edge. The unconfigured graph showed INVALID and Saved together. | Keep direct insertion. Preview the proposed edge while hovering, identify the missing dataset on the node and separate save state from execution readiness. |
| Navigate and rearrange | Moving Filter enabled Undo move. Both nodes and their relative layout survived reload. Dragging empty space left the Filter stationary. | September Foundry panned on blank drag and offered selection mode. Make the mode visible and keep node movement independent of camera movement. |
| Place a widget | The first Metric appeared as a large graph card with its top about 52 CSS pixels below the release point. It moved, showed UNSAVED and reopened after reload. | Foundry arranges widgets in sections. Test initial auto-fit separately from pointer conversion. Keep the graph for wiring and give page authors a layout view with real widget dimensions. |
| Use the result | With no binding configured, Preview showed PASS, SUCCEEDED and Metric READY in 2 ms. Run results contained no KPI value. | September Foundry showed metrics alongside filters and a table. Separate structural validation from a working page preview. |

### Editor delivery order

1. **P0 · Make preview trustworthy.** Label the existing check Validate graph. Show Bind data on an unconfigured Metric. Preview must await the latest save or explicitly use the current draft. Display the revision and prevent stale responses from overwriting newer results. With three test rows, two open and one closed, Count must show 3, then 2 after filtering to open. The table must show the same two IDs. Move the Metric, reload and repeat. Denied access must never render as zero.
2. **P0 · Stabilize movement.** Reserve toolbar height when selection changes. Freeze automatic camera fitting during a drop. Convert pointer coordinates using the current canvas origin, pan and zoom once. Show a ghost at the final position. At 50%, 100% and 150% zoom, repeat after resizing the inspector. The committed anchor must match the ghost within 2 CSS pixels. Escape cancels without saving. One Undo restores the complete previous layout and edges.
3. **P1 · Navigate large graphs.** Default blank drag to Pan. Select mode draws a marquee and Space temporarily pans. Drag two selected nodes together past the viewport edge with automatic scrolling. Preserve their spacing and connections. Fit must derive scale and translation from visible node bounds and usable pane area, replacing the fixed 0.86 zoom. Verify a wide graph with results expanded. Panning alone must leave the draft clean.
4. **P1 · Make Workshop drops meaningful.** In Edit, show insertion bars between sections, resize handles and a Move to menu usable by keyboard. Reparenting retains bindings. In Run, only configured sections accept records, following Palantir’s documented drop zones. Drop a compatible record to update the selection variable and detail table once. Reject incompatible types with a reason and preserve the previous selection. Keep data changes behind an explicit action.

The table records the baseline before implementation. Pane resizing during a drop, populated pipeline execution and an authenticated comparison with the current Foundry tenant still need verification.

## Evidence and scope

In September we opened all 23 local workspace entries on a fresh build with an isolated test database. We ran sample setup and triage through pending approval, imported CSV, requested mappings, transformed rows, generated and applied a draft, opened the resulting pipeline, selected all three nodes, moved Evidence using its menu and verified persistence after reload. We also created a Workshop draft, configured an object table, observed autosave, previewed it and reopened it. Other entries received a lighter inspection. Several opened empty or setup screens. We did not approve the operational action, publish an application or exercise production connectors.

The earlier screenshots and platform-wide walkthrough date from September. December verification covered source, test definitions, the frontend build and the two editor workflows above. Production permissions, large datasets and concurrent editing remain unverified.

Preserve the current Home, launcher, Quicksearch, notifications, pane controls, shared grid, graph selection and collaboration. The old sidebar and readiness screenshots are historical. Use [Home tests](../frontend/tests/home.spec.ts) and [shell width tests](../frontend/tests/shell-widths.spec.ts) as regression coverage.

## Release 1 · Make import and review predictable

| Priority | Evidence and failure | Proposed change | Acceptance test |
|---|---|---|---|
| P0 | [Draft rows](../frontend/src/workspaces/OntologyManager.tsx) call applyDraft on selection, requesting actions and a pipeline. | Open a read-only review showing source, keys, fields, actions, graph and conflicts. Label the commit button **Apply draft**. Show the intended project, disable during submission and retain the review on failure. | Mouse click, Enter, deep link and Back produce zero writes. Explicit Apply sends one request even on double click. A conflict retains edits and offers refresh. |
| P0 | [Onboarding](../frontend/src/App.tsx) treats the [draft response](../oms/app/imports_ops.py) as an ImportJob. The API returns job, dataset and draft together. Generation can promote the data. | Type and validate the response. Store each resource separately. Explain promotion before it happens. Show **Review draft** with its exact ID. Keep promoted jobs read-only and offer a new import. | After generation the job and dataset names remain visible. Reload opens the same draft. A failed generation shows whether promotion succeeded and offers a safe recovery. |
| P0 | The UI counts transformed_records while the job exposes record_count and transformation metadata. Two duplicate sample rows produced one pipeline row and a zero in the import panel. | Display input, output, duplicates and warnings from the transform response. Use an unavailable state for missing counts. Clear suggestions when changing jobs. | Two identical records yield one output and one duplicate. Verify the 194°F to 90°C conversion. A second job cannot inherit the first job’s suggestions. |
| P1 | CSV creation, mapping template, cleanup, destination and ontology name use asset-specific defaults. | Keep a named sample preset. For user data choose project, dataset, key and template. Preview proposed conversions, skipped fields and sample output before applying. | Import a non-asset file without renaming columns. Detect missing keys and conflicting destinations before committing. |

Run this sequence with two drafts in the same project. The single-graph walkthrough could conceal a wrong default selection. Carry job, dataset, draft and graph identifiers through typed links. Verify Back restores the originating row and scroll position. Reuse this review step for the [Auto Ontology proposal](GOAL_AUTO_ONTOLOGY_2026-11-27.md) so generated suggestions share the same review and apply behavior.

## Release 2 · Give the working surface priority

At 1366×768 the September pipeline drawing area started around y=530. At 1024×768 it started near y=580. At 390×844 the library began near the bottom of the first screen. These are screenshot estimates. Measure the visible intersection of the actual node stage with the viewport after loading a populated graph, including clipping by scroll containers.

**Proposed desktop layout**

~~~text
Project / Pipeline name       Saved · revision      Preview   Deploy
Search tools     | Pan  Select  Fit  Layout  Find | Selected node
Inputs           |                                | Configuration
Transforms       |     Input ── Transform ── Out  | Data / Lineage
Outputs          |                                | Validation
                 |════════ resize ════════════════|
                 | Rows · Schema · Warnings       |
~~~

1. **Pipeline Builder** — Consolidate duplicated labels and actions. Keep search, mode, Fit and zoom visible. Place selection actions beside the selection without covering neighboring nodes. Move execution policy to a dedicated inspector tab. Put graph switching in the title area. Target at least half the first viewport height for the drawing area at laptop and tablet widths.
2. **Fit and pan** — [PipelineCanvas](../frontend/src/components/canvas/PipelineCanvas.tsx) resets zoom to 0.86 and [PipelineBuilder](../frontend/src/workspaces/PipelineBuilder.tsx) uses the same constant for the shortcut. Measure visible node bounds and available space, apply padding, center both axes and account for open panes. Provide Fit selection and indicate a zoom limit when the full graph cannot fit. Verify empty, single, widely separated and hidden nodes after panning.
3. **Flexible panels** — Extend [Pane](../frontend/src/components/layout/Pane.tsx) with a bottom height splitter, keyboard steps and size presets. Add Focus canvas and Restore layout. Keep personal sizes separate from artifact history. Clamp restored widths when the window narrows, retaining the wider preference for later.
4. **Phone and tablet** — Open on the working surface with Library, Inspector and Results in temporary sheets. Preserve selection when switching sheets. Keep a tap path to Add, Move, Connect and Resize. On tablet allow one pinned side pane when both would squeeze the canvas.
5. **History** — Give moves, inserts, connections and deletes a shared undo/redo sequence per graph. A rejected command leaves the previous state intact. After a remote change, verify the affected revision before applying an inverse.

### Drag behavior across the product

| Gesture | Feedback before release | Equivalent click or tap | Result |
|---|---|---|---|
| Drag pane grip | Outline the destination slot and show the pane title | Move to → Bottom | Personal preference only |
| Move nodes | Ghost all selected nodes and update attached edges | Select nodes → Move → choose point | One graph edit |
| Connect ports | Mark compatible inputs and explain incompatible ones | Select source → Connect → target | One validated edge |
| Move widget | Highlight the destination section and show a line or split preview | Move → section → before, after or beside | Preserve widget ID and bindings |
| Drop selected objects | Show count, type and effect such as “Filter table to 2 assets” | Use selection in → table | Update runtime filter only |
| Reorder grid columns | Draw insertion marker and pinned boundary | Earlier, Later or Pin | Change current view |

Start moves from grips so text, map panning and chart selection remain usable. Scroll only the active destination near its edge. Escape, pointer cancellation and invalid drops restore the starting state. A completed edit creates one history entry. Announce the result and restore focus. Test drag, keyboard and tap separately.

## Release 3 · Build a usable Workshop application

The current [VisualBuilder](../frontend/src/workspaces/VisualBuilder.tsx) uses React Flow for Workshop and three other editors. Preview requests the saved artifact by ID and lists up to six node results. Autosave waits 1.2 seconds. An immediate preview could show an earlier revision. Reproduce this with delayed saves before treating it as a confirmed race.

1. **Preview the intended revision.** Show Saving, Saved revision and Save failed. Await the pending save or render an explicitly identified local draft. Keep execution evidence under Diagnostics. Test an edit followed immediately by Preview and a failed save.
2. **Render a small working page first.** Bind a filter, count, table and map to the same permitted Asset set. Use field pickers with types and sample values. Selecting a row highlights its map feature. Clearing the filter restores the count. Explain objects without geometry. Separate editing controls from runtime actions.
3. **Add structured authoring.** Store a versioned page tree with stable section IDs, ordered children, rows, columns, tabs, minimum sizes and content, fixed or proportional sizing. Distinguish layout from data dependencies. Show the selected parent in an outline. Reject cycles, preview sibling reflow and support moving an entire section.
4. **Preserve existing work.** Open older drafts through a compatibility renderer. Offer conversion on a copy with a visual comparison and rollback. Preserve bindings, comments, revision history and review permissions. Keep graph editing for AIP Logic, Investigations and Entity Resolution.
5. **Prove the runtime.** Compare desktop, tablet and phone output with the same saved revision. On phones prioritize metrics and rows with Map available as a tab. Publish a test copy, edit its draft and verify the published version stays stable until the next release.

## Remaining workspace backlog

These are proposed outcomes. Validate each against the populated current route before estimating it. The first three releases above cover Data Onboarding, Ontology Manager, Pipeline Builder and Workshop. The following 19 entries complete the local workspace inventory.

| Workspace | Priority | Deliverable and observable result |
|---|---|---|
| Command Center | P1 | Place the pending decision and supporting evidence above optional setup. Check that the displayed recommendation identifies the exact proposed action. Approval and report links focus the right section. |
| Object Explorer | P1 | Replace the native naming prompt with a saved-view dialog. Restore columns, sort, charts and filters together. Test 501 results against the current 500-row request and provide continuation or an explicit limit. |
| Operational Map | P1 | Separate initial fit from refresh. Preserve camera on filtering, offer Fit layer and keep selection synchronized with Explorer. Reorder overlays independently of visibility and selection lock. |
| Data & Media | P1 | Link each dataset to its import, schema and consumers. Distinguish an unavailable schema from zero fields. Open mapping with the selected dataset. |
| Analytics | P1 | Make filters and sort steps editable cards with an advanced JSON view. Selecting a chart bucket updates the matching rows and count. |
| Operational Control | P1 | Open notifications on the exact incident or approval. Preserve inbox filters and verify acknowledgment across tabs. |
| Decision Intelligence | P1 | Accept a selected object from Explorer. Show rule version, contributing values and timeline for that object without retyping its ID. |
| Validation | P1 | Group failing checks by affected resource. Open the relevant field or run and retain the failing filter on return. |
| AIP Logic | P1 | Show input, output, failure and approval state per step. Label the tested revision and distinguish preview from execution. |
| Investigations | P2 | Pin evidence from an object profile. Preserve source links and timestamps through rearrangement and report generation. |
| Entity Resolution | P1 | Compare candidates side by side, show field-level differences and preview the surviving record before applying a decision. |
| Platform Graph | P2 | Keep the selected resource centered during expansion. Label which positions are device-local and restore them after reload. |
| Vertex | P2 | Seed from Explorer selections and preview expansion size. Return to the previous neighborhood after an expansion. |
| Fusion | P2 | Extend the current A–H grid with dynamic columns, range selection and a formula bar. Verify a reference beyond H survives reopening. |
| ModelOps | P2 | Connect a failed monitor to its deployment and training submission. Compare the failing metric with its threshold and previous run. |
| Automate | P2 | Preview matching records and planned effects before enabling a rule. Link a failed run to the responsible condition. |
| Security & Governance | P1 | Provide searchable resource and principal selectors. Display the effective decision and contributing grants before changing access. |
| Control Panel | P2 | Show prerequisite relationships between enrollment, organization and space. Keep the selected organization through setup and recovery. |
| Delivery | P2 | Compare release contents, dependencies and destination before installation. Link each attempt to its outcome and recovery options. |

## Verification and rollout

- **First change set** — Pair frontend and API owners on response types and a read-only draft detail view. Add a regression test that fails if selecting a draft posts an apply request. Verify the complete duplicate-row fixture and an unrelated second import.
- **Second change set** — Have the editor team measure the current canvas, implement Fit and simplify controls. Extend the existing graph, pane and shell tests at 390, 768, 1024, 1100, 1101, 1366 and 1600 CSS pixels. Capture before and after views at identical sizes. Include a previously saved wide inspector.
- **Third change set** — Have the Workshop and data teams deliver the four-widget page on a test project. Exercise empty data, denied access, stale revisions, interrupted saves and rollback. Measure time to first usable table and requests per filter change before expanding the widget catalog.
- **Release decision** — Record build revision, fixture, role, viewport and outcome for each task. Count skipped tests separately. Compare time and errors for importing a file, locating a resource, fitting a graph and building the sample page. Establish a baseline before setting speed targets.
