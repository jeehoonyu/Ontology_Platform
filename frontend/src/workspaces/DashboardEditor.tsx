import { Ticker } from "./MarketWidgets";
import { useRef, useState, type ReactNode } from "react";
import { DndContext, DragOverlay, pointerWithin, useDraggable, useDroppable } from "@dnd-kit/core";
import { useWorkspaceSensors } from "../components/dnd/DragKit";
import { Dialog } from "../components/layout/Dialog";
import type { ArtifactNodeData, ArtifactState, DashboardSection } from "../api/artifactApi";
import type { DatasetInfo } from "../api/dataMediaApi";

type Widgets = ArtifactState["nodes"];
type Settings = Record<string, Partial<ArtifactNodeData>>;

export function sectionsFor(nodes: Widgets, saved?: DashboardSection[]) {
  const free = new Set([...nodes].sort((a,b) => a.position.y - b.position.y || a.position.x - b.position.x).map(n => n.id));
  const sections = saved?.length ? saved.map(s => ({ ...s, items: s.items.filter(id => free.delete(id)) })) :
    [{ id: "main", name: "Overview", width: 12, height: 180, items: [] as string[] }];
  sections[0].items.push(...free);
  return sections;
}

function Target({ id, children }: { id: string; children: ReactNode }) {
  const { setNodeRef, isOver } = useDroppable({ id });
  return <div ref={setNodeRef} className={"ws-target" + (isOver ? " over" : "")}>{children}</div>;
}

function ResizeGrip({ section }: { section: DashboardSection }) {
  const drag = useDraggable({ id: "resize:" + section.id });
  return <button ref={drag.setNodeRef} {...drag.attributes} {...drag.listeners}
    className="ws-resize" aria-label={"Resize " + section.name} title="Drag to change width and minimum height"
    style={drag.transform ? { transform: `translate(${drag.transform.x}px, ${drag.transform.y}px)`, zIndex: 2 } : undefined}>↘</button>;
}

function Grip({ id, label }: { id: string; label: string }) {
  const drag = useDraggable({ id });
  return <button ref={drag.setNodeRef} {...drag.attributes} {...drag.listeners} className="ws-grip"
    aria-label={"Move " + label} style={{ opacity: drag.isDragging ? 0.4 : 1 }}>⠿ {label}</button>;
}

export function DashboardEditor({ nodes, sections, assets, close, apply }: {
  nodes: Widgets; sections?: DashboardSection[]; assets: DatasetInfo[]; close: () => void;
  apply: (layout: DashboardSection[], settings: Settings) => void;
}) {
  const [layout, setLayout] = useState(() => sectionsFor(nodes, sections));
  const [changes, setChanges] = useState<Settings>({});
  const grid = useRef<HTMLDivElement>(null);
  const [active, setActive] = useState("");
  const sensors = useWorkspaceSensors();
  const byId = new Map(nodes.map(n => [n.id, n.data]));
  const update = (id: string, patch: Partial<DashboardSection>) =>
    setLayout(old => old.map(s => s.id === id ? { ...s, ...patch } : s));
  function move(id: string, section: string, before?: string) {
    if (id === before) return;
    setLayout(old => old.map(s => {
      const items = s.items.filter(item => item !== id);
      if (s.id === section) items.splice(before ? items.indexOf(before) : items.length, 0, id);
      if (!s.boxes || (s.id !== section && !s.items.includes(id))) return { ...s, items };
      if (s.id !== section) return { ...s, items, boxes: s.boxes.filter(b => b.i !== id) };
      // The section editor orders widgets as a list. Repack the destination
      // in that order while retaining the sizes chosen in Live Studio.
      const sizes = new Map(old.flatMap(group => group.boxes || []).map(b => [b.i, b]));
      let x = 0, y = 0, row = 0;
      const boxes = items.map(i => {
        const { w, h } = sizes.get(i) || { w: 12, h: 10 };
        if (x + w > 12) { x = 0; y += row; row = 0; }
        const box = { i, x, y, w, h };
        x += w;
        row = Math.max(row, h);
        return box;
      });
      return { ...s, items, boxes };
    }));
  }
  return <Dialog label="Dashboard layout" escapeHandledByChild={!!active} className="workshop-preview" onClose={close}>
    <header><h2>Dashboard layout</h2><div className="ws-row">
      <button onClick={() => setLayout([...layout, { id: crypto.randomUUID(), name: "Section " + (layout.length + 1), width: 6, height: 180, items: [] }])}>Add section</button>
      <button onClick={close}>Cancel</button><button className="primary-action" onClick={() => apply(layout, changes)}>Apply layout</button>
    </div></header>
    <p>Drag a widget onto another to insert it before that widget, or drop at the end of a section. Widths use a 12-column grid.</p>
    <DndContext sensors={sensors} collisionDetection={pointerWithin} onDragStart={e => setActive(String(e.active.id))}
      onDragCancel={() => setActive("")} onDragEnd={event => {
        const resize = layout.find(s => "resize:" + s.id === event.active.id);
        if (resize && grid.current) {
          const step = (grid.current.clientWidth + 14) / 12;
          update(resize.id, {
            width: Math.max(3, Math.min(12, resize.width + Math.round(event.delta.x / step))),
            height: Math.max(140, Math.min(800, resize.height + Math.round(event.delta.y / 20) * 20))
          });
          setActive("");
          return;
        }
        setActive("");
        if (!event.over) return;
        const [section, before] = JSON.parse(String(event.over.id));
        move(String(event.active.id), section, before);
      }}>
      <div className="ws-grid" ref={grid}>
        {layout.map((s, index) => <section key={s.id} className="ws-section" style={{ gridColumn: "span " + s.width, minHeight: s.height }}>
          <div className="ws-row">
            <input aria-label={"Section " + (index + 1) + " name"} value={s.name} onChange={e => update(s.id, { name: e.target.value })} />
            {layout.length > 1 && <button disabled={!!s.items.length} title="Move all widgets out before removing" onClick={() => setLayout(layout.filter(item => item.id !== s.id))}>Remove</button>}
          </div>
          <div className="ws-row">
            <label>Width · {s.width}/12<input type="range" aria-label={s.name + " width"} min="3" max="12" value={s.width} onChange={e => update(s.id, { width: +e.target.value })} /></label>
            <label>Min height · {s.height}px<input type="range" aria-label={s.name + " height"} min="140" max="800" step="20" value={s.height} onChange={e => update(s.id, { height: +e.target.value })} /></label>
          </div>
          {s.items.map((id, i) => {
            const data = { ...byId.get(id)!, ...changes[id] };
            const change = (patch: Partial<ArtifactNodeData>) => setChanges(old => ({ ...old, [id]: { ...old[id], ...patch } }));
            const asset = assets.find(a => a.id === (data.datasetOverride || data.workshopDataset));
            const columns = asset?.columns || [];
            const column = (key: "groupColumn" | "measureColumn" | "latitudeColumn" | "longitudeColumn", label: string) =>
              <label>{label}<select value={data[key] || ""} aria-label={data.label + " " + label} onChange={e => change({ [key]: e.target.value })}>
                <option value="">{key === "measureColumn" ? "Choose field" : "Automatic"}</option>{columns.map(c => <option key={c}>{c}</option>)}
              </select></label>;
            return <Target key={id} id={JSON.stringify([s.id, id])}>
              <div className="ws-row"><Grip id={id} label={data.label} />
                <button aria-label={"Move " + data.label + " up"} disabled={!i} onClick={() => move(id, s.id, s.items[i - 1])}>↑</button>
                <button aria-label={"Move " + data.label + " down"} disabled={i === s.items.length - 1} onClick={() => move(id, s.id, s.items[i + 2])}>↓</button>
              </div>
              <div className="ws-row">
                <label>Move to<select aria-label={data.label + " section"} value={s.id} onChange={e => move(id, e.target.value)}>
                  {layout.map(target => <option key={target.id} value={target.id}>{target.name}</option>)}
                </select></label>
                {data.marketKind?<Ticker label={data.label+" company"} linked value={String(data.marketSymbol||"")}
                  change={marketSymbol=>change({marketSymbol})}/>:<label>Dataset<select aria-label={data.label + " dataset"} value={data.datasetOverride || ""}
                  onChange={e => change({ datasetOverride: e.target.value, groupColumn: "", measureColumn: "", latitudeColumn: "", longitudeColumn: "" })}>
                  <option value="">Dashboard default</option>{assets.map(a => <option key={a.id} value={a.id}>{a.display_name}</option>)}
                </select></label>}
              </div>
              <div className="ws-row">
                {data.nodeType === "chart" && <>
                  <label>Chart type<select aria-label={data.label + " type"} value={data.chartType || "bar"}
                    onChange={e => change({ chartType: e.target.value as ArtifactNodeData["chartType"] })}>
                    <option value="bar">Bar</option><option value="line">Line</option>
                    <option value="area">Area</option><option value="donut">Donut</option>
                  </select></label>
                  {column("groupColumn", "Group by")}
                  <label>Aggregation<select aria-label={data.label + " aggregation"} value={data.operation || "count"}
                    onChange={e => change({ operation: e.target.value as ArtifactNodeData["operation"] })}>
                    <option value="count">Count</option><option value="sum">Sum</option><option value="average">Average</option>
                  </select></label>
                  {data.operation && data.operation !== "count" && column("measureColumn", "Measure")}
                </>}
                {data.nodeType === "map" && <>{column("latitudeColumn", "Latitude")}{column("longitudeColumn", "Longitude")}</>}
              </div>
            </Target>;
          })}
          <Target id={JSON.stringify([s.id])}><div className="ws-end">Drop here · {s.name}</div></Target>
          <ResizeGrip section={s} />
        </section>)}
      </div>
      <DragOverlay>{active && !active.startsWith("resize:") && <div className="ws-drag">{byId.get(active)?.label}</div>}</DragOverlay>
    </DndContext>
  </Dialog>;
}
