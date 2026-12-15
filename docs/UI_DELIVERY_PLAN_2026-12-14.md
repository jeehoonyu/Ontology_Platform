# UI delivery plan — correctness revision

14 December 2026 · Source revision `2952e57` · Execution revision of the [11 December plan](UI_DELIVERY_PLAN_2026-12-11.md)

The 11 December plan is kept for its findings and release history. This page is the execution order. It changes three things: it starts from the current tree instead of the 11 December snapshot, it separates shipped work from remaining work, and it replaces "remove the control" advice with fix-in-place changes.

## Direction

Do not remove previous code. Improve the UI so a person can see what is true, review before writing, recover from failure, and reach every action by keyboard and touch.

Additive changes only: keep existing routes, components, handlers, styles, test ids, and tests. Fix in place. When a control cannot be truthful yet, disable or hide it with a visible reason and keep the code path. A replacement may ship in the same change only when the old path stays reachable or covered by a compatibility test.

## Rules

1. **No removals.** No route, component, handler, style, or test is deleted for this plan.
2. **Truth before polish.** No count, save, run, permission, publish, or restore is claimed unless it happened.
3. **Selection is not consent.** Selecting, opening, or hovering never writes, applies, publishes, restores, or deletes.
4. **One action, one consequence.** An irreversible action names the object and revision and confirms. A reversible action offers undo.
5. **Keep the person's work.** A failed save, preview, denial, or conflict keeps the draft and offers recovery.
6. **Keyboard and touch parity.** Drag is an enhancement, never the only route to an action.
7. **Scope is visible.** Project, dataset, revision, and role are shown where the action occurs.
8. **Existing tests are contracts.** Update a locator when a label changes. Do not weaken or delete the coverage behind it.

## Verified current state

Checked against source, not against the 11 December prose.

| Area | Current state | Do not re-plan |
|---|---|---|
| Pipeline modes | Pan is the default; Select draws a marquee; Snap exists | Already shipped |
| Pipeline Fit | `fitCanvas()` measures card bounds (`PipelineBuilder.tsx:494-513`); `0.86` is only the empty-graph default | The old "resets to 0.86" finding is stale |
| Workshop Preview | Header Preview saves pending edits first (`VisualBuilder.tsx:882-889`); Validate graph is disabled while dirty (`:891`) | Save-before-preview exists |
| Dashboard release | `DashboardEditor`, `WorkshopStudio`, `WorkshopPreview`, `WorkshopGrid`, `workshop_data.py` | Covered by `dashboard.spec.ts`, `workshop-live.spec.ts`, `workshop-scale.spec.ts` |
| App registry | 23 apps in 9 categories (`frontend/src/apps.json`) | Count is current |
| Trust fixes | Explicit badge intents, guarded storage, no PlatformFlow strip | A1, A2, H1 are done |
| Preview sample | `sample_limit` defaults to 20 (`artifactApi.ts:337`, `platform_runtime.py:425-426`) | The old "six results" claim is wrong |
| Restore | One click rolls back production or an artifact revision | Fixed in Gate 1: both ask and name the revisions; handlers kept |
| Edge insert | Every edge "+" calls one callback that inserts after the selected node | Fixed in Gate 1: the clicked edge is targeted; selected-node insert unchanged |

## Release 1 — P0: make review safe

Everything here is a correctness gate. Complete the slice before adding new surface area.

### R1-1 · A draft is reviewed before it is applied

**Problem.** Clicking a draft row posts `/ontology-generator/drafts/{id}/apply` immediately (`OntologyManager.tsx:217-234, 324`). One click can create an object type, actions, and a pipeline.

**Change.**
- A row click opens a read-only review with the draft id, status, asset, object type, property count, and pipeline node count.
- The review names what applying will create, and states that it writes to the ontology.
- Only **Apply draft** posts. Double activation is guarded while the request is in flight.
- Click, Enter, deep link, and Back write nothing.
- A failed apply keeps the review open, shows the server's reason, and offers retry.
- After a successful apply, the existing "do not pull the user back" check is retained.

**Keep.** `createDraft`, the apply endpoint, the six-draft truncation note, "Show all", and the existing route behavior.

**Acceptance.** A selected row sends zero writes. Apply sends one. A second activation while pending sends none. Failure keeps the review and the typed state. `routes.spec.ts` still proves an apply that finishes after navigation does not reopen the type.

### R1-2 · The generated draft response is read as what it is

**Problem.** `imports_ops.py:1392-1396` returns `{status, job, dataset, draft}`. `App.tsx:912-920` types and stores the whole response as `ImportJob`, so the job id disappears and later actions can target the wrong object.

**Change.**
- Type the response as `{status, job, dataset, draft}`.
- Store the job, dataset, and draft separately.
- Show the exact job, dataset, draft, and object-type ids.
- State that generating a draft does not apply it; review and apply happen in Ontology Manager.
- Link to Ontology Manager's Drafts panel.
- On failure, re-read the job from the server and say that draft generation did not complete. Point to the Drafts panel, because promotion may have committed even though the response failed.

**Keep.** CSV creation, mapping suggestions, transforms, promotion, and the sample workflow.

**Acceptance.** After generation the job, dataset, and draft ids stay visible. A new import cannot inherit the previous import's draft or suggestions, and neither can a transform that runs after a draft was generated. A failed generation leaves the previous job visible and reports the failure.

### R1-3 · Transform counts come from the transform summary

**Problem.** The server stores `transform_summary` under the job schema (`imports_ops.py:1196-1207`). `ImportJobSummary` reads `transformed_records` (`App.tsx:1151-1160`), which no import route returns, so the count reads zero.

**Change.**
- Read input rows, output rows, duplicates removed, and warnings from `job.schema.transform_summary`.
- Read the validation table from `job.validation_errors`, which the job route returns, instead of a `validation.errors` field it does not.
- Label the output count "Rows out".
- Before any transform, say "Not transformed" rather than zero.
- Keep the validation error table.

**Keep.** The transform endpoint, preview-only mode, and all current job fields.

**Acceptance.** A duplicate fixture reports 2 in, 1 out, 1 duplicate. Fahrenheit conversion reports the converted value. A job with no transform reports "Not transformed". No unknown value renders as zero.

### R1-4 · A structural check does not claim execution

**Problem.** `/artifacts/{id}/preview` marks every sampled node `READY` and every trace `SUCCEEDED` without running anything (`platform_runtime.py:1616-1634`). The Workshop drawer presents that as a completed run.

**Change.**
- For Workshop, label the action **Validate graph** and the result **Structure check**.
- Say "N nodes, M edges, W warnings. Nothing ran."
- Use neutral intents for the structural result and for each declared node.
- Do not display `SUCCEEDED` or `READY` as an execution outcome in this drawer.
- Keep the real Workshop **Preview**, which saves and renders live data.
- Keep the backend response shape for compatibility; the user-facing claim changes.

**Keep.** Both buttons, both endpoints, and the existing AIP execution semantics.

**Acceptance.** An unbound Metric graph never shows `SUCCEEDED` in the Workshop structure-check drawer. The real Preview still shows 3 rows, then 2 after a filter. The table shows the same ids. Pipeline preview coverage continues to pass.

### R1-5 · Restore asks first and names the revisions

**Problem.** Production restore (`OntologyReleasePanel.tsx:207-210`) and artifact revision restore (`VisualBuilder.tsx:1056-1060`) run on one click.

**Change.**
- Open a confirmation dialog before either restore.
- Name the current revision and the revision being restored.
- Say what the action replaces.
- Disable the confirm button while the request is in flight.
- Close only on success. A failure keeps the dialog and shows the error.
- Escape and Cancel leave state untouched.

**Keep.** Both restore handlers and both buttons. Add the dialog; do not replace the history list.

**Acceptance.** One click alone restores nothing. Escape cancels. A failed restore keeps the dialog and changes no revision. A successful restore closes the dialog and refreshes history.

### R1-6 · The edge "+" inserts into that edge

**Problem.** Every edge "+" calls the same callback with no edge identity (`PipelineCanvas.tsx:319-334`). `PipelineBuilder.tsx:1008` inserts after the selected node, so with C selected, "+" on A→B inserts after C.

**Change.**
- Pass the clicked edge to `onInsertEdge`.
- Insert into that connection: add the selected node type at the edge midpoint, remove only A→B, add A→new and new→B in one atomic command batch.
- Select the new node.
- Record one undo entry whose batch deletes the inserted node and adds A→B back (node deletion drops incident edges without reconnecting).
- Keep the selected-node menu action as "Insert after selected node".
- A rejected command leaves the graph unchanged and reports why.

**Keep.** Click-to-add, palette drag, the selected-node insert path, and all existing edge controls.

**Acceptance.** With C selected, "+" on A→B puts the new node between A and B, not after C. Other edges from A are untouched. One Undo restores the original edge. The selected-node path still inserts after the selected node.

### R1-7 · "Propose" is named for what it does

**Problem.** `PipelineBuilder.tsx:869` labels a validation call **Propose**. There is no proposal endpoint, so the label promises a write that does not happen.

**Change.** Relabel the button **Validate** and keep the handler. When a proposal endpoint lands, add Propose beside it; do not reuse the validation handler under that name.

**Keep.** The validation action, its disabled states, and its test coverage.

**Acceptance.** The button still works after graph creation. The locator in `evaluator.spec.ts` is updated. No test loses its assertion.

## Release 2 — P1: make the working surface usable

1. **Toolbar consolidation without deletion.** Group existing controls; move rare actions into menus; keep every accessible name and locator; no inert menu item.
2. **Fit and stage bounds.** Grow the stage and SVG to the maximum node and edge extent; Fit uses it. Add Fit selection and a visible state when the zoom limit prevents a full fit. Keep `0.86` as the empty default.
3. **Bottom pane.** Add a height splitter with keyboard steps, size presets, Focus canvas, and Restore layout; clamp on resize. Keep the left/right splitters and their tests.
4. **Phone and tablet.** Library, Inspector, and Results become temporary sheets; preserve selection; one pinned side pane on tablet. Keep the desktop layout.
5. **History.** One entry per gesture; a rejected command leaves state intact; after a remote change, verify the revision before applying an inverse. Keep the existing undo/redo limits.
6. **Mode clarity.** Pan, Select, and Space show pressed state and the hand cursor; viewport moves never dirty the document. Keep the mode buttons.
7. **Performance.** On a 250-node graph, p95 drag frame under 32 ms on the agreed machine; no persistence request per pointer move.

## Release 3 — P1/P2: Workshop authoring

1. **One authoring story.** Dashboard (sections and bindings) and Live Studio (grid placement) are two editors. Label the relationship, cross-link them, and keep both. Keep the graph editor for AIP Logic, Investigations, and Entity Resolution; keep Workshop's graph reachable while the page view grows.
2. **Preview and publish revision.** Show Saving, Saved revision, and Save failed; await the save; guard stale responses; publish names the revision and scope. Keep the Publish button and its checks.
3. **Page tree.** Versioned sections with stable ids, ordering, and sizes; a compatibility renderer for old drafts; conversion on a copy with comparison and rollback; preserve bindings, comments, revisions, and permissions.
4. **Runtime proof.** A filter tick changes metric, table, and map in one request; table paging counts honestly; the map keeps its camera after the first fit; denied access is an error, not zero; phone prioritizes metrics and rows; the published copy stays stable.
5. **Widget validation.** Invalid group, measure, or map fields are caught before publish with inline reasons; nonnumeric sums and averages skip and say so. Extend `checkDashboard`; do not replace it.
6. **Filter values.** Show "First 500 of N"; add the total to the response additively.
7. **Per-widget states.** Loading, empty, denied, and failed states have a retry and do not blank the page.

## Backlog corrections

Keep the existing 19-row backlog table in the 11 December plan. Add these corrections:

- **Object Explorer:** keep the 500-row request, add continuation or say "first 500"; replace `window.prompt` with a saved-view dialog.
- **Operational Map:** keep `fitBounds` for the first load only; add a Fit layer action; replace the layer prompt with a Dialog.
- **Data & Media:** remove API paths from user-facing copy; keep the upload controls.
- **Every workspace:** do not delete legacy routes or controls. Redirect, relabel, or link them with a visible reason.

## Sequence and gates

| Gate | Work | Stop/go |
|---|---|---|
| **1** | R1-1, R1-2, R1-3, R1-4, R1-5, R1-6, R1-7 | Zero unintended writes in the write-count tests; structure check says nothing ran; restore requires confirmation; edge insert targets the clicked edge; build and affected end-to-end tests pass |
| **2** | R2-1, R2-3, R2-6 | Counts match fixtures; viewports 375, 768, 1024, 1280, 1366, 1600; no locator lost |
| **3** | R2-2, R2-4, R2-5, R2-7, R3-1, R3-2 | Fit includes every node and edge; 250-node measurement recorded; stale-preview test passes |
| **4** | R3-3 to R3-7, backlog | Runtime proof at desktop, tablet, and phone; published revision stable |

Verification commands:

```text
cd frontend && npm run build
cd frontend && npm run test:e2e -- --project=desktop-1280 <spec>
python oms/test_workspace_routes.py
python oms/test_workspace_registry.py
```

Record the source revision, fixture, role, viewport, and result for each gate.

### Gate 1 record — 14 December 2026

Source revision `2952e57` plus the uncommitted working-tree changes for R1-1 through R1-7. Environment: Windows 11, `oms/venv312` (Python 3.12.10), local auth, fresh `playwright.db` per run, `desktop-1280` unless noted. Fixtures: `routes.spec.ts` route fixtures, `graph-editor.spec.ts` four-node graph, `evaluator.spec.ts` live builder and release fixtures, `imports.spec.ts` two-record duplicate fixture.

| Check | Command | Result |
|---|---|---|
| Typecheck and build | `cd frontend && npm run build` | Passed (`tsc --noEmit`, vite production build) |
| Routes, all cases | `npx playwright test tests/routes.spec.ts --project=desktop-1280` | 26 passed |
| Graph editor, all cases | `npx playwright test tests/graph-editor.spec.ts --project=desktop-1280` | 24 passed |
| Evaluator, all cases | `npx playwright test tests/evaluator.spec.ts --project=desktop-1280` | 70 passed, 1 skipped |
| Edge tooltip and accessible names | `npx playwright test tests/overlays.spec.ts --project=desktop-1280 -g "A tooltip that adds|A clipped insert|A drag that crosses"` | 3 passed |
| Import fixture | `npx playwright test tests/imports.spec.ts --project=desktop-1280` | 1 passed |
| Workspace routes | `python oms/test_workspace_routes.py` | 101 assertions passed |
| Workspace registry | `python oms/test_workspace_registry.py` | 128 assertions passed |

The full evaluator run needs the venv's optional `pyarrow` (26.0.1) and `duckdb` (2.0.1) packages. Without them the snapshot routes correctly answer 503 and three workflow tests fail on the missing environment, not on product code.

What the passing cases establish: selecting a draft sends no apply request and **Apply draft** sends exactly one; a generated draft keeps job, dataset, draft, and object-type ids, a later transform or new job clears it, and a failed generation re-reads the job and reports; transform counts read from `transform_summary`, the validation table shows the job's real errors, and both say "Not transformed" before a transform; the Workshop drawer says "Structure check only" and renders `NOT_EXECUTED` without `SUCCEEDED` or `READY`; a failed production restore keeps its dialog and a successful one closes it; the edge `+` names and rewires only the clicked edge and one Undo restores it; the pipeline action named **Validate** still validates.

Not yet covered at Gate 1: the six viewport projects for the changed cases and a mobile/touch pass over the new dialogs. Gate 2 owns the viewport sweep. R1-7 was completed with this slice rather than waiting for Gate 2; its Validate locator and behavior are in the evaluator run above.

## What changed from 11 December

- Added the non-removal and human-usage rules.
- Corrected the Fit, preview-sample, and preview-race claims.
- Marked shipped work as shipped instead of current defect.
- Reordered P0 around unintended writes and false state, not new features.
- Replaced "remove the control" advice with relabel, disable, or wire in place.
- Added edge targeting, draft review, transform counts, restore confirmation, and the bottom-pane and map-refit items.
- Added named gates and specs instead of prose acceptance.
