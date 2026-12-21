import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { DockviewReact, themeLight, type DockviewApi } from "dockview-react";
import "dockview-react/dist/styles/dockview.css";
import { Dialog } from "../components/layout/Dialog";
import type { PlatformArtifact, DashboardSection, WidgetBox } from "../api/artifactApi";
import type { DatasetInfo } from "../api/dataMediaApi";
import { sectionsFor } from "./DashboardEditor";
import { Ticker } from "./MarketWidgets";
import { DashboardView } from "./WorkshopPreview";
import { adjustBox, layoutOf } from "./WorkshopGrid";
import { widgetSource } from "./workshopFields";

const Panels = createContext<{ canvas: ReactNode; inspector: ReactNode } | null>(null);
const components = {
  canvas: () => <div className="studio-canvas">{useContext(Panels)?.canvas}</div>,
  inspector: () => <div className="studio-inspector">{useContext(Panels)?.inspector}</div>
};

function defaults(api: DockviewApi) {
  api.clear();
  api.addPanel({ id: "canvas", component: "canvas", title: "Live dashboard" });
  api.addPanel({ id: "inspector", component: "inspector", title: "Widget settings", initialWidth: 270,
    position: { referencePanel: "canvas", direction: "right" } });
}

export default function WorkshopStudio({ artifact, assets, close, apply }: {
  artifact: PlatformArtifact; assets: DatasetInfo[]; close: () => void; apply: (sections: DashboardSection[],bindings:Record<string,string>) => void;
}) {
  const [bindings,bind]=useState<Record<string,string>>({});
  const nodes=artifact.state.nodes.map(n=>n.id in bindings?{...n,data:{...n.data,marketSymbol:bindings[n.id]}}:n);
  const [sections, setSections] = useState(() => sectionsFor(nodes, artifact.state.dashboard)
    .map(s => ({ ...s, boxes: layoutOf(s, nodes) })));
  const [selected, select] = useState(nodes[0]?.id || "");
  const current = nodes.find(n => n.id === selected);
  const section = sections.find(s => s.items.includes(selected));
  const box = section?.boxes.find(b => b.i === selected);
  const api = useRef<DockviewApi | null>(null);
  const listener = useRef<{ dispose(): void } | null>(null);
  const key = "workshop:studio:v1:" + artifact.id;
  const [narrow, setNarrow] = useState(window.innerWidth < 800);
  useEffect(() => {
    const resize = () => setNarrow(window.innerWidth < 800);
    window.addEventListener("resize", resize);
    return () => {
      listener.current?.dispose();
      window.removeEventListener("resize", resize);
    };
  }, []);
  function ready(dock: DockviewApi) {
    api.current = dock;
    listener.current?.dispose();
    try {
      const saved = localStorage.getItem(key);
      if (saved) dock.fromJSON(JSON.parse(saved));
      if (!dock.getPanel("canvas") || !dock.getPanel("inspector")) defaults(dock);
    } catch { defaults(dock); }
    listener.current = dock.onDidLayoutChange(() => {
      if (!dock.getPanel("canvas") || !dock.getPanel("inspector")) return;
      try { localStorage.setItem(key, JSON.stringify(dock.toJSON())); } catch { /* Storage can be disabled. */ }
    });
  }
  function change(id: string, boxes: WidgetBox[]) {
    setSections(old => old.map(s => s.id === id ? { ...s, boxes, items: [...boxes].sort((a,b) => a.y - b.y || a.x - b.x).map(b => b.i) } : s));
  }
  function transfer(destination: string) {
    if (!box || !section || destination === section.id) return;
    setSections(old => old.map(s => {
      if (s.id === section.id) return { ...s, items: s.items.filter(i => i !== selected), boxes: s.boxes.filter(b => b.i !== selected) };
      if (s.id !== destination) return s;
      const y = Math.max(0, ...s.boxes.map(b => b.y + b.h));
      return { ...s, items: [...s.items,selected], boxes: [...s.boxes,{ ...box, x: 0, y }] };
    }));
  }
  function slider(field: "x" | "y" | "w" | "h", label: string, min: number, max: number) {
    if (!section || !box) return null;
    return <label>{label} · {box[field]}<input aria-label={label} type="range" value={box[field]} min={min} max={max}
      onChange={e => change(section.id, adjustBox(section.boxes, selected, { [field]: +e.target.value }))} /></label>;
  }
  const canvas = <DashboardView artifact={{ ...artifact, state: { ...artifact.state, nodes, dashboard: sections } }}
    editing={{ selected, select, change }} />;
  const inspector = current && section && box ? <>
    <label>Widget<select aria-label="Selected widget" value={selected} onChange={e => select(e.target.value)}>
      {nodes.map(n => <option key={n.id} value={n.id}>{n.data.label}</option>)}
    </select></label>
    {current.data.marketKind?<Ticker label="Widget company" linked value={String(current.data.marketSymbol||"")}
      change={s=>bind({...bindings,[selected]:s})}/>:<><small>Dataset</small><strong>{assets.find(a => a.id === widgetSource(current.data))?.display_name || widgetSource(current.data) || "Unbound"}</strong></>}
    <label>Section<select aria-label="Widget section" value={section.id} onChange={e => transfer(e.target.value)}>
      {sections.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}
    </select></label>
    {slider("x","Column offset",0,12-box.w)}
    {slider("y","Row offset",0,Math.max(48,box.y+1))}
    {slider("w","Widget width",3,12)}
    {slider("h","Widget height",3,Math.max(24,box.h))}
    <p>Drag the dotted heading to move a widget. Resize from the lower right corner. Use Dashboard to edit sections and bindings.</p>
  </> : <p>Add a widget in the graph first.</p>;
  return <Dialog label="Live Studio" className="studio-dialog" onClose={close}>
    <header><div><small>WORKSHOP / LIVE STUDIO</small><h2>{artifact.display_name}</h2></div>
      <div className="ws-row">
        {!narrow && <button onClick={() => api.current && defaults(api.current)}>Reset studio panes</button>}
        <button onClick={close}>Cancel</button>
        <button className="primary-action" disabled={!nodes.length} onClick={() => apply(sections,bindings)}>Apply changes</button>
      </div></header>
    <Panels.Provider value={{ canvas, inspector }}>
      {narrow ? <div className="studio-small"><details><summary>Widget settings</summary><components.inspector /></details><components.canvas /></div> :
        <div className="studio-dock"><DockviewReact theme={themeLight} components={components} disableFloatingGroups
          onReady={e => ready(e.api)} /></div>}
    </Panels.Provider>
  </Dialog>;
}
