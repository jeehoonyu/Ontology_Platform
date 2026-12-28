import { useEffect, useRef, useState, type MutableRefObject } from "react";
import { dropPointOf } from "../dnd/DragKit";
import { Tabs } from "../layout/Tabs";
import { Tooltip } from "../layout/Tooltip";
import { useDndMonitor, useDraggable, useDroppable } from "@dnd-kit/core";
import { DataTable, KeyValueGrid, StatusBadge } from "../data/DataDisplay";
import { asString, classNames, formatValue } from "../../utils/format";
import type {
  NodePreview,
  NodeSuggestions,
  PipelineCanvasState,
  PipelineEdge,
  PipelineNode,
  PipelineNodeDetails,
  TableRow
} from "../../types";

export const ZOOM_MIN = 0.55;
export const ZOOM_MAX = 1.35;

export const ZOOM_STEP = 0.08;

/** The drag id of the selection rectangle. The builder stops at it before a drop
 * onto the canvas can be read as a palette entry and create a node. */
export const LASSO_ID = "lasso:canvas";

/** A node's box in stage pixels: `.pipeline-node` is 172 wide and at least 58 tall. */
const NODE_WIDTH = 172;
const NODE_HEIGHT = 58;

interface Region { x: number; y: number; width: number; height: number }

function regionFrom(start: { x: number; y: number }, delta: { x: number; y: number }, zoom: number): Region {
  const end = { x: start.x + delta.x / zoom, y: start.y + delta.y / zoom };
  return {
    x: Math.min(start.x, end.x),
    y: Math.min(start.y, end.y),
    width: Math.abs(end.x - start.x),
    height: Math.abs(end.y - start.y),
  };
}

/** Where a node's ports sit, in stage pixels: out on its right edge, in on its left. */
const PORT_Y = 29;

/** A node is inside a region when its centre is. */
function inRegion(node: PipelineNode, region: Region): boolean {
  const cx = node.position.x + NODE_WIDTH / 2;
  const cy = node.position.y + NODE_HEIGHT / 2;
  return cx >= region.x && cx <= region.x + region.width && cy >= region.y && cy <= region.y + region.height;
}

export function PipelineCanvas({
  canvas,
  zoom,
  selectedNodeId,
  selection = [],
  details,
  onSelect,
  containerRef,
  onInsertEdge,
  onAddFirst,
  quickAddType,
  onContextInsert,
  onDeleteNode,
  onZoom,
  onFit,
  offset,
  onOffset,
  onLasso,
  hiddenNodes = new Set<string>(),
  onShowAll
}: {
  canvas: PipelineCanvasState | null;
  zoom: number;
  selectedNodeId: string;
  /** Nodes selected together; a drag of any one of them carries all of them. */
  selection?: string[];
  details?: PipelineNodeDetails | null;
  onSelect: (nodeId: string, extend?: boolean) => void;
  containerRef: MutableRefObject<HTMLDivElement | null>;
  /** The edge whose "+" was clicked. The builder inserts into that connection. */
  onInsertEdge: (edge: PipelineEdge) => void;
  onAddFirst?: () => void;
  quickAddType?: string;
  onContextInsert: (nodeType: string) => void;
  onDeleteNode: (nodeId: string) => void;
  /** Absolute, already clamped by the caller that owns the zoom state. */
  onFit: () => void;
  offset: { x: number; y: number };
  onOffset: (point: { x: number; y: number }) => void;
  onZoom: (next: number) => void;
  /** The nodes a selection rectangle closed over, and whether Shift was held when it began. */
  onLasso: (nodeIds: string[], additive: boolean) => void;
  /** Nodes a person hid from this view. X6 of GOAL_GRAPH: not an edit, nothing saved. */
  hiddenNodes?: Set<string>;
  onShowAll?: () => void;
}) {
  const [ghost, setGhost] = useState<{ x: number; y: number; label: string } | null>(null);
  const [selectMode, setSelectMode] = useState(false);
  const [space, setSpace] = useState(false);
  const pan = useRef<typeof offset | null>(null);
  const selecting = selectMode && !space;
  useEffect(() => {
    function key(event: KeyboardEvent) {
      if (event.code !== "Space") return;
      if (event.type === "keyup") return setSpace(false);
      if ((event.target as Element)?.closest("input,textarea,select,button,[contenteditable=true],[role=dialog]")) return;
      if (!containerRef.current?.matches(":hover")) return;
      event.preventDefault();
      setSpace(true);
    }
    const reset = () => setSpace(false);
    window.addEventListener("keydown", key);
    window.addEventListener("keyup", key);
    window.addEventListener("blur", reset);
    return () => {
      window.removeEventListener("keydown", key);
      window.removeEventListener("keyup", key);
      window.removeEventListener("blur", reset);
    };
  }, [containerRef, onOffset]);
  const droppable = useDroppable({ id: "pipeline-canvas" });
  // The live delta of a node drag, so the other selected nodes move with the one
  // being dragged instead of jumping when it drops. dnd-kit transforms only the
  // active draggable; the rest of a selection follows it from here. M5.
  const [carry, setCarry] = useState<{ id: string; x: number; y: number } | null>(null);
  // The selection rectangle, in stage pixels. X2 of GOAL_GRAPH_2026-09-23: a drag
  // that starts on empty canvas selects the nodes it closes over. It begins where
  // the pointer went down, measured against the stage at that moment, and grows by
  // the delta dnd-kit reports -- which already counts any scroll of the canvas since.
  const stageRef = useRef<HTMLDivElement | null>(null);
  const lassoStart = useRef<{ x: number; y: number; additive: boolean } | null>(null);
  const [lasso, setLasso] = useState<Region | null>(null);
  // The edge a port drag is drawing, from the output port to the pointer, in stage px.
  const [wire, setWire] = useState<{ x1: number; y1: number; x2: number; y2: number } | null>(null);
  const endLasso = () => {
    lassoStart.current = null;
    setLasso(null);
  };
  useDndMonitor({
    onDragStart(event) {
      const started = String(event.active.id);
      if (started.startsWith("port-out:")) {
        const from = allNodes.find((node) => node.id === started.slice(9));
        if (from) {
          const x = from.position.x + NODE_WIDTH;
          const y = from.position.y + PORT_Y;
          setWire({ x1: x, y1: y, x2: x, y2: y });
        }
        return;
      }
      if (started !== LASSO_ID) return;
      if (!selecting) {
        pan.current = offset;
        return;
      }
      const pointer = event.activatorEvent as PointerEvent;
      const stage = stageRef.current?.getBoundingClientRect();
      if (!stage) return;
      lassoStart.current = {
        x: (pointer.clientX - stage.left) / zoom,
        y: (pointer.clientY - stage.top) / zoom,
        additive: pointer.shiftKey,
      };
      setLasso({ x: lassoStart.current.x, y: lassoStart.current.y, width: 0, height: 0 });
    },
    onDragMove(event) {
      if (pan.current) {
        onOffset({ x: pan.current.x + event.delta.x, y: pan.current.y + event.delta.y });
        return;
      }
      const id = String(event.active.id);
      if (id.startsWith("palette:")) {
        const point = dropPointOf(event);
        const stage = stageRef.current?.getBoundingClientRect();
        setGhost(point && stage && event.over?.id === "pipeline-canvas" ? {
          x: Math.max(0, (point.x - stage.left) / zoom - NODE_WIDTH / 2),
          y: Math.max(0, (point.y - stage.top) / zoom - 28),
          label: id.slice(8).replaceAll("_", " ")
        } : null);
      }
      if (id.startsWith("node:")) setCarry({ id: id.slice(5), x: event.delta.x, y: event.delta.y });
      else if (id === LASSO_ID && lassoStart.current) setLasso(regionFrom(lassoStart.current, event.delta, zoom));
      else if (id.startsWith("port-out:")) {
        setWire((current) => current && {
          ...current, x2: current.x1 + event.delta.x / zoom, y2: current.y1 + event.delta.y / zoom,
        });
      }
    },
    onDragEnd(event) {
      pan.current = null;
      setGhost(null);
      setCarry(null);
      setWire(null);
      const start = lassoStart.current;
      if (String(event.active.id) === LASSO_ID && start) {
        const region = regionFrom(start, event.delta, zoom);
        onLasso(nodes.filter((node) => inRegion(node, region)).map((node) => node.id), start.additive);
      }
      endLasso();
    },
    // Escape, or a pointer the system takes back: nothing is selected by it.
    onDragCancel() {
      if (pan.current) onOffset(pan.current);
      pan.current = null;
      setGhost(null);
      setCarry(null);
      setWire(null);
      endLasso();
    }
  });
  const carried = carry && selection.length > 1 && selection.includes(carry.id) ? new Set(selection) : null;
  // Hidden nodes are a view of the graph, not an edit to it: they are left out here
  // and nowhere else. An edge to one draws to a badge on the node that remains, and
  // the canvas says how many are hidden, beside the one control that shows them all.
  const allNodes = canvas?.nodes || [];
  const nodes = allNodes.filter((node) => !hiddenNodes.has(node.id));
  const hiddenCount = allNodes.length - nodes.length;
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const stageWidth = nodes.reduce((w, n) => Math.max(w, n.position.x + NODE_WIDTH + 64), 1500);
  const stageHeight = nodes.reduce((h, n) => Math.max(h, n.position.y + NODE_HEIGHT + 64), 700);
  const selectedNode = byId.get(selectedNodeId);
  const hiddenNeighbours = new Map<string, number>();
  for (const edge of canvas?.edges || []) {
    const sourceShown = byId.has(edge.source);
    const targetShown = byId.has(edge.target);
    if (sourceShown === targetShown) continue;
    const shown = sourceShown ? edge.source : edge.target;
    if (!hiddenNodes.has(sourceShown ? edge.target : edge.source)) continue;
    hiddenNeighbours.set(shown, (hiddenNeighbours.get(shown) || 0) + 1);
  }

  return (
    <div
      tabIndex={0}
      aria-label="Pan canvas with arrow keys"
      onKeyDown={(event) => {
        if (event.target !== event.currentTarget || !["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key)) return;
        event.preventDefault();
        event.stopPropagation();
        onOffset({
          x: offset.x + (event.key === "ArrowLeft" ? -32 : event.key === "ArrowRight" ? 32 : 0),
          y: offset.y + (event.key === "ArrowUp" ? -32 : event.key === "ArrowDown" ? 32 : 0)
        });
      }}
      ref={(element) => {
        containerRef.current = element;
      }}
      // The drop outline is for something that can land here. A lasso lands nothing,
      // and a port lands on another node's input, never on bare canvas.
      className={classNames("pipeline-canvas", droppable.isOver && String(droppable.active?.id ?? "") !== LASSO_ID
        && !String(droppable.active?.id ?? "").startsWith("port-out:") && "drag-active")}
    >
      {/* The drop target sits inside the scrolling canvas rather than being it.
          dnd-kit sums scroll offsets over the scrollable ancestors of whatever a
          drag is over, and an element is not its own ancestor, so with the canvas
          as the droppable its scroll left the sum the moment a node was over it:
          a node picked up on a canvas scrolled 100px at zoom 0.86 jumped -116.3
          stage px and was saved there. Sized to the zoomed stage and stretched to
          the canvas, so it still covers everything a drop can land on. V10 of
          GOAL_MOVEMENT_2026-09-12. */}
      <div
        ref={droppable.setNodeRef}
        className="pipeline-canvas-drop"
        style={{ minWidth: stageWidth * zoom, minHeight: stageHeight * zoom }}
      >
      {/* These three rendered and did nothing, while a working copy of the same
          three sat in the document action row beside Deploy and Delete node --
          so the obvious place to zoom was the dead one. Zoom is a viewport
          control; it belongs on the viewport. */}
      <div className="canvas-controls">
        <button aria-label="Pan canvas" aria-pressed={!selecting} onClick={() => setSelectMode(false)}>Pan</button>
        <button aria-label="Select region" aria-pressed={selecting} onClick={() => setSelectMode(true)}>Select</button>
        {/* Right of a vertical stack at the canvas's left edge, where above or below would
            cover the next button. */}
        <Tooltip content="Zoom in" placement="right"><button aria-label="Zoom in" onClick={() => onZoom(zoom + ZOOM_STEP)}>+</button></Tooltip>
        <Tooltip content="Zoom out" placement="right"><button aria-label="Zoom out" onClick={() => onZoom(zoom - ZOOM_STEP)}>-</button></Tooltip>
        <Tooltip content="Fit to view" placement="right"><button aria-label="Fit to view" onClick={onFit}>Fit</button></Tooltip>
      </div>
      <div className="canvas-legend">
        {(canvas?.legend || []).map((item) => (
          <span key={item.category}>
            <i style={{ background: item.color }} />
            {item.label}
          </span>
        ))}
      </div>
      {hiddenCount ? (
        <p className="canvas-hidden-note" role="note">
          {hiddenCount} of {allNodes.length} nodes hidden in this browser
          <button type="button" onClick={onShowAll}>Show all</button>
        </p>
      ) : null}
      {!allNodes.length && <div className="empty canvas-empty">Generate an ontology draft or create a pipeline graph to start.</div>}
      <div className="canvas-stage" ref={stageRef} style={{ width: stageWidth, height: stageHeight, transform: `translate(${offset.x}px, ${offset.y}px) scale(${zoom})` }}>
        <LassoSurface selecting={selecting} />
        {ghost && <div aria-hidden="true" className="canvas-drop-ghost"
          style={{ left: ghost.x, top: ghost.y, width: NODE_WIDTH, height: NODE_HEIGHT }}>{ghost.label}</div>}
        {lasso ? (
          <div className="canvas-lasso" style={{ left: lasso.x, top: lasso.y, width: lasso.width, height: lasso.height }} />
        ) : null}
        <svg viewBox={`0 0 ${stageWidth} ${stageHeight}`} className="edge-layer">
          {(canvas?.edges || []).map((edge) => {
            const source = byId.get(edge.source);
            const target = byId.get(edge.target);
            if (!source || !target) return null;
            const sx = source.position.x + 172;
            const sy = source.position.y + 28;
            const tx = target.position.x;
            const ty = target.position.y + 28;
            const mx = (sx + tx) / 2;
            return (
              <g key={edge.id || `${edge.source}-${edge.target}`}>
                <path d={`M ${sx} ${sy} C ${mx} ${sy}, ${mx} ${ty}, ${tx} ${ty}`} />
                <circle cx={mx} cy={(sy + ty) / 2} r="7" />
              </g>
            );
          })}
          {wire ? <line className="edge-wire" x1={wire.x1} y1={wire.y1} x2={wire.x2} y2={wire.y2} /> : null}
        </svg>
        {nodes.map((node) => <NodePorts key={`ports-${node.id}`} node={node} />)}
        {(canvas?.edges || []).map((edge) => {
          const source = byId.get(edge.source);
          const target = byId.get(edge.target);
          if (!source || !target) return null;
          return (
            <Tooltip key={`insert-${edge.source}-${edge.target}`} content="Insert selected node type">
              <button
                className="edge-insert"
                style={{ left: (source.position.x + target.position.x) / 2 + 78, top: (source.position.y + target.position.y) / 2 + 22 }}
                onClick={() => onInsertEdge(edge)}
                aria-label={`Insert selected node type into ${edge.source} to ${edge.target}`}
                title={`Insert selected node type into ${edge.source} → ${edge.target}`}
              >
                +
              </button>
            </Tooltip>
          );
        })}
        {Array.from(hiddenNeighbours, ([id, count]) => {
          const node = byId.get(id);
          if (!node) return null;
          return (
            <span
              key={`hidden-${id}`}
              className="hidden-link"
              style={{ left: node.position.x + 176, top: node.position.y + 40 }}
              title={`${count} connected ${count === 1 ? "node is" : "nodes are"} hidden`}
            >
              {count} hidden
            </span>
          );
        })}
        {!allNodes.length && onAddFirst ? (
          <div className="pipeline-canvas-first">
            <strong>Empty canvas</strong>
            <span>Drag a node from the palette, or add the selected type here.</span>
            <button className="primary" onClick={onAddFirst}>
              Add {quickAddType || "node"}
            </button>
          </div>
        ) : null}
        {nodes.map((node) => (
          <PipelineNodeCard
            key={node.id}
            node={node}
            zoom={zoom}
            // What every tool acts on: the set, or the node last clicked when the set
            // is empty. It was both at once, so a node outside a multi-node selection
            // still looked selected because it had been clicked last.
            selected={selection.length ? selection.includes(node.id) : selectedNodeId === node.id}
            follow={carried && carry && carry.id !== node.id && carried.has(node.id) ? carry : null}
            onSelect={onSelect}
          />
        ))}
        {selectedNode ? (
          <div className="node-context-menu" style={{ left: selectedNode.position.x + 190, top: selectedNode.position.y - 2 }}>
            {(details?.context_actions || []).map((action) => (
              <button key={action.id} className={`context-action-${action.id}`} onClick={() => onContextInsert(action.node_type)}>
                <span>{action.label.slice(0, 1)}</span>
                {action.label}
              </button>
            ))}
            <button className="context-action-delete" onClick={() => onDeleteNode(selectedNode.id)}>
              <span>D</span>
              Delete node
            </button>
          </div>
        ) : null}
      </div>
      </div>
    </div>
  );
}

/**
 * The empty canvas, which a drag turns into a selection rectangle.
 *
 * On `DragKit`'s sensors like every other drag here, so the drag census counts it
 * and Escape cancels it the way it cancels a node drag. It sits under every node,
 * edge control and menu on the stage, so a press on any of them is theirs, and only
 * a press on bare canvas reaches it; a click stays a click below 8px of travel.
 * The listeners are spread and the attributes are not: it is not a control, so it
 * takes no role and no tab stop, and a key pressed on a button never starts it.
 * The canvas owns touch movement so a gesture does not also scroll the page.
 */
function LassoSurface({ selecting }: { selecting: boolean }) {
  // Written out rather than `LASSO_ID`: the drag census reads the id literal, and
  // a constant here left the lasso missing from what this file registers.
  const draggable = useDraggable({ id: "lasso:canvas" });
  return <div ref={draggable.setNodeRef} className="canvas-lasso-surface" style={{ cursor: selecting ? "crosshair" : "grab", touchAction: "none" }} {...draggable.listeners} />;
}

/**
 * A node's two ports. X7 of GOAL_GRAPH_2026-09-23: drag from a node's output port
 * onto another node's input port to connect them, by the one command that adds an
 * edge, which one Undo takes back.
 *
 * Both are on `DragKit`'s shared sensors, so the drag census counts them and Escape
 * cancels a port drag the way it cancels a node drag. They are pointer affordances,
 * not tab stops: two per node would bury the canvas in them. The way to connect
 * without a pointer drag is `Connect`, beside the selection tools, which joins two
 * selected nodes in the order they were selected.
 */
function NodePorts({ node }: { node: PipelineNode }) {
  const output = useDraggable({ id: `port-out:${node.id}` });
  const input = useDroppable({ id: `port-in:${node.id}` });
  const armed = String(input.active?.id ?? "").startsWith("port-out:");
  return (
    <>
      <span
        ref={input.setNodeRef}
        className={classNames("node-port node-port-in", armed && input.isOver && "port-over")}
        style={{ left: node.position.x - 8, top: node.position.y + PORT_Y - 8 }}
        data-port-in={node.id}
        aria-hidden="true"
        title={`${node.label}: input`}
      />
      <span
        ref={output.setNodeRef}
        className={classNames("node-port node-port-out", output.isDragging && "dragging")}
        style={{ left: node.position.x + NODE_WIDTH - 8, top: node.position.y + PORT_Y - 8 }}
        data-port-out={node.id}
        aria-hidden="true"
        title={`${node.label}: drag onto another node's input to connect`}
        {...output.listeners}
      />
    </>
  );
}

/**
 * A node on the canvas, moved by dragging it.
 *
 * This was the fourth drag mechanism in the product and the census missed it:
 * `onPointerDown` with `setPointerCapture`, hand-rolled, counted by nothing
 * because it is neither `draggable` nor a sensor library. It worked from touch,
 * because pointer events fire for touch and `.pipeline-node` already carried
 * `touch-action: none`. It could not be reached from a keyboard at all, and a
 * node's position had no other control, so its layout was mouse-and-finger only.
 *
 * `useDraggable` moves it live through a transform and commits once at the end,
 * which also removes the uncommitted position updates the old version pushed on
 * every pointer move.
 */
function PipelineNodeCard({ node, zoom, selected, follow, onSelect }: {
  node: PipelineNode;
  zoom: number;
  selected: boolean;
  /** Another selected node's live drag, which this one moves with. */
  follow?: { x: number; y: number } | null;
  onSelect: (nodeId: string, extend?: boolean) => void;
}) {
  const draggable = useDraggable({ id: `node:${node.id}` });
  // dnd-kit reports the drag in screen pixels, and this card sits inside a stage
  // scaled by `zoom`, so the transform is divided by it -- the same division the
  // drop already makes. Without it the preview moved 48.4 screen pixels of an
  // 88-pixel landing at the zoom floor, and 35% past it at the ceiling: the node
  // jumped on release. V7 of GOAL_MOVEMENT_2026-09-12.
  const moved = draggable.transform || follow;
  const scaled = moved ? { x: moved.x / zoom, y: moved.y / zoom } : null;
  return (
    <button
      ref={draggable.setNodeRef}
      className={classNames("pipeline-node", node.category, node.type, selected && "selected", draggable.isDragging && "dragging", node.status === "ERROR" && "error")}
      data-node-id={node.id}
      data-in-selection={selected ? "true" : "false"}
      style={{
        left: node.position.x,
        top: node.position.y,
        transform: scaled ? `translate3d(${scaled.x}px, ${scaled.y}px, 0)` : undefined,
        zIndex: draggable.isDragging ? 3 : undefined
      }}
      onClick={(event) => onSelect(node.id, event.shiftKey)}
      {...draggable.attributes}
      {...draggable.listeners}
    >
      <strong>{node.label}</strong>
      <small>{node.row_count ?? 0} rows</small>
      <span>{node.type}</span>
      {node.errors?.length ? <StatusBadge value="error" intent="danger" /> : null}
    </button>
  );
}

const DRAWER_VIEWS = ["selection_preview", "preview", "transformations", "suggestions", "pipeline_warnings"];

export function BottomDrawer({
  preview,
  selectedNode,
  suggestions,
  validation,
  details
}: {
  preview: NodePreview | null;
  selectedNode: PipelineNode | null;
  suggestions: NodeSuggestions | null;
  validation?: PipelineCanvasState["validation"];
  details?: PipelineNodeDetails | null;
}) {
  const [tab, setTab] = useState("preview");
  const rows = drawerRows(tab, preview, selectedNode, suggestions, validation, details);
  const llmSummary = describeLlmStep(preview);
  // How many rows the node holds, from the same source as the rows shown: a preview of the
  // first 50 of 60 rows read as the node's whole output.
  const heldRows = tab !== "preview" ? null
    : preview?.rows ? preview.row_count
    : details?.preview.rows ? details.preview.row_count
    : selectedNode?.row_count ?? null;
  return (
    <section className="bottom-drawer">
      <Tabs variant="tint" label="Drawer views" value={tab} onChange={setTab}
            items={DRAWER_VIEWS.map((item) => ({ id: item, label: item.replace(/_/g, " ") }))} />
      {tab === "selection_preview" && selectedNode ? (
        <div className="drawer-split">
          <KeyValueGrid data={{
            id: selectedNode.id,
            type: selectedNode.type,
            category: selectedNode.category,
            status: selectedNode.status,
            rows: selectedNode.row_count ?? details?.preview.row_count ?? 0
          }} />
          <DataTable rows={details?.preview.columns || selectedNode.schema?.fields || []} empty="No columns found for this node." />
        </div>
      ) : null}
      {tab === "preview" && llmSummary ? <p className="panel-description" role="note" aria-label="LLM Assist summary">{llmSummary}</p> : null}
      {tab === "preview" && typeof heldRows === "number" && heldRows > rows.length ? <p className="table-truncated" role="note">Previewing the first {rows.length.toLocaleString()} of {heldRows.toLocaleString()} rows</p> : null}
      {tab !== "selection_preview" ? <DataTable rows={rows} empty="No preview rows, suggestions, or warnings for this node." /> : null}
    </section>
  );
}

const count = (value: unknown) => (typeof value === "number" && Number.isFinite(value) ? value : 0);
const plural = (n: number, one: string, many: string) => `${n.toLocaleString()} ${n === 1 ? one : many}`;

/**
 * The `llm` summary the server adds to an LLM Assist node's step in a preview, as one plain
 * sentence: which provider and model, how many calls and how they went, how many rows were not
 * sent (past `max_rows`, or a preview the node does not feed), or that the stand-in answered.
 */
export function describeLlmStep(preview: NodePreview | null): string {
  const step = preview?.lineage?.steps?.find((item) => item.node_id === preview.node_id);
  const llm = step?.llm;
  if (!llm || typeof llm !== "object") return "";
  if (llm.mode !== "provider") return `LLM Assist: ${asString(llm.note) || "deterministic stand-in, no model called"}.`;
  const model = asString(llm.model_name);
  const parts = [
    `LLM Assist asked ${asString(llm.provider_id)}${model ? ` (${model})` : ""}: ${plural(count(llm.calls), "call", "calls")}`,
    `${count(llm.succeeded).toLocaleString()} succeeded`,
    `${count(llm.failed).toLocaleString()} failed`,
  ];
  const notSent = count(llm.not_sent);
  if (notSent) parts.push(`${plural(notSent, "row", "rows")} not sent${llm.skipped ? "" : ` (past max_rows ${count(llm.max_rows)})`}`);
  const sentence = `${parts.join(", ")}.`;
  return llm.skipped ? `${sentence} ${asString(llm.skipped)}.` : sentence;
}

function drawerRows(
  tab: string,
  preview: NodePreview | null,
  selectedNode: PipelineNode | null,
  suggestions: NodeSuggestions | null,
  validation: PipelineCanvasState["validation"] | undefined,
  details: PipelineNodeDetails | null | undefined
): TableRow[] {
  if (tab === "preview") return preview?.rows || details?.preview.rows || selectedNode?.sample || [];
  if (tab === "suggestions") return suggestions?.suggestions || details?.suggestions.suggestions || [];
  if (tab === "pipeline_warnings") return validation?.warnings || validation?.errors || [];
  if (tab === "transformations" && selectedNode) {
    return Object.entries(selectedNode.config || {}).map(([key, value]) => ({ key, value: formatValue(value) }));
  }
  return [];
}

// Nodes that carry positions (Vertex's server layouts) are drawn at them, scaled
// to fit the canvas; nodes without sit on an ellipse. A faded node (Vertex's filter)
// is drawn faded (GOAL_FOUNDATIONS A3e: before, both were ignored).
function fitToCanvas(nodes: TableRow[], width: number, height: number, margin = 40): Array<TableRow & { x: number; y: number }> {
  const xs = nodes.map((node) => node.x as number);
  const ys = nodes.map((node) => node.y as number);
  const [minX, minY] = [Math.min(...xs), Math.min(...ys)];
  const [spanX, spanY] = [Math.max(...xs) - minX, Math.max(...ys) - minY];
  const scale = Math.min(spanX ? (width - 2 * margin) / spanX : Infinity, spanY ? (height - 2 * margin) / spanY : Infinity);
  const k = Number.isFinite(scale) ? scale : 1;
  const [offsetX, offsetY] = [(width - spanX * k) / 2, (height - spanY * k) / 2];
  return nodes.map((node) => ({ ...node, x: offsetX + ((node.x as number) - minX) * k, y: offsetY + ((node.y as number) - minY) * k }));
}

export function MiniGraph({ nodes, edges }: { nodes: TableRow[]; edges: TableRow[] }) {
  const width = 940;
  const height = 380;
  const shown = nodes.slice(0, 40);
  const placed = shown.length > 0 && shown.every((node) => typeof node.x === "number" && typeof node.y === "number");
  const positioned: Array<TableRow & { x: number; y: number }> = placed ? fitToCanvas(shown, width, height) : shown.map((node, index) => {
    const angle = (Math.PI * 2 * index) / Math.max(nodes.length, 1);
    return { ...node, x: width / 2 + Math.cos(angle) * 320, y: height / 2 + Math.sin(angle) * 135 };
  });
  const byId = new Map(positioned.map((node) => [asString(node.id), node]));
  return (
    <svg className="mini-graph" viewBox={`0 0 ${width} ${height}`} role="img" aria-label="Platform graph">
      {edges.slice(0, 80).map((edge, index) => {
        const source = byId.get(asString(edge.source || edge.source_id));
        const target = byId.get(asString(edge.target || edge.target_id));
        if (!source || !target) return null;
        return <line key={index} x1={Number(source.x)} y1={Number(source.y)} x2={Number(target.x)} y2={Number(target.y)} />;
      })}
      {positioned.map((node) => (
        <g key={asString(node.id)} className={classNames(node.faded === true && "faded")} transform={`translate(${Number(node.x)}, ${Number(node.y)})`}>
          <circle r="18" />
          <text y="4">{asString(node.kind || node.type || "?").slice(0, 2).toUpperCase()}</text>
          <title>{asString(node.label || node.title || node.id)}</title>
        </g>
      ))}
    </svg>
  );
}
