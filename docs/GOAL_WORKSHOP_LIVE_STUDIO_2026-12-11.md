# Goal · Arrange a live Workshop dashboard

11 December 2026 · Starting point 718c28f · Branch codex/workshop-live-studio

An author should see actual values while placing widgets and know which changes affect readers. Today the Dashboard dialog arranges configuration forms. Preview is a separate step. Build Live Studio as an optional workspace alongside the existing graph and section editor.

## Design research

- [Dockview core concepts](https://dockview.dev/docs/core/overview/) describe split groups, tabs and layout serialization. Let authors dock the inspector beside their canvas, remember the pane layout locally and reset it independently of dashboard edits.
- [React Grid Layout](https://github.com/react-grid-layout/react-grid-layout) supports draggable, resizable items and responsive grids. Give each section a 12-column grid with stable widget IDs, collision handling and explicit drag handles.
- [Foundry Workshop layouts](https://www.palantir.com/docs/foundry/workshop/concepts-layouts) organize widgets into sections. Preserve section ownership and existing dataset bindings as widgets move.

## Acceptance criteria

1. Open Live Studio from Workshop. A chart, metric, filter, table or map uses the same server queries as Preview. Editing the layout must leave widget controls usable.
2. Drag and resize live cards within a section. Provide keyboard-accessible controls for position and size. Let authors select a widget, inspect its binding and move it to another section.
3. Separate personal pane preferences from revisioned widget geometry. Restore panes after reopening and offer Reset panes. Cancel discards layout edits. Apply creates one undoable edit.
4. Preview and published pages respect saved geometry. Existing dashboards retain their current layout until edited. Stack cards on small screens. Draft changes must leave the published revision intact.
5. Build the frontend and verify pointer movement, resize, live filtering, reload, cancellation, undo and publication in the browser. Record results and limitations in this file.

## Follow-up ideas

Explore saved workspace presets, chart selections that filter sibling widgets and query timing reports. Defer changes to other builders until the Workshop interactions are verified.

## Implementation and verification

Open Workshop → Live Studio. Use the dotted title to drag, the corner to resize, or Widget settings to choose a section and adjust dimensions. Apply changes returns to the editor and uses its existing save, preview and publish workflow. Configure new widgets and bindings in the graph and Dashboard editors.

The production build passed. The [Studio scenario](../frontend/tests/studio.spec.ts) passed at 375, 768, 1024, 1280, 1366 and 1600 pixels in local Chrome. The 1280 test exercises pointer resize and drag, pane persistence and reset, and filtering. All sizes cover cancel, changing sections, undo and redo, reload and publication. Four desktop regression scenarios passed for routing, section editing, live preview and the 50,000-row dataset.

Dockview pane layout is local to the browser and artifact. Under 800 pixels, settings collapse above a horizontally scrollable editing grid. Reader grids under 460 pixels stack cards. Cross-section transfers use the selector in Studio or drag and drop in Dashboard. Tests used isolated local data. Production permissions and concurrent editing remain unverified.
