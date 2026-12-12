import type { ReactNode } from "react";
import { GridLayout, useContainerWidth, noCompactor, type Layout } from "react-grid-layout";
import type { ArtifactState, DashboardSection, WidgetBox } from "../api/artifactApi";
import "react-grid-layout/css/styles.css";
import "react-resizable/css/styles.css";

export type Editing = {
  selected: string;
  select: (id: string) => void;
  change: (section: string, boxes: WidgetBox[]) => void;
};

export function layoutOf(section: DashboardSection, nodes: ArtifactState["nodes"]) {
  const boxes: WidgetBox[] = [];
  const bottom = () => Math.max(0, ...boxes.map(b => b.y + b.h));
  for (const i of section.items) {
    const saved = section.boxes?.find(box => box.i === i);
    if (saved) boxes.push({ ...saved });
  }
  for (const i of section.items) {
    if (boxes.some(box => box.i === i)) continue;
    const kind = nodes.find(n => n.id === i)?.data.nodeType;
    const small = kind === "metric" || kind === "filter";
    const w = small && section.width > 6 ? 6 : 12;
    const last = boxes.at(-1);
    const pair = !section.boxes && last && last.x === 0 && last.w === 6 && w === 6;
    boxes.push({ i, x: pair ? 6 : 0, y: pair && last ? last.y : bottom(), w,
      h: small ? 4 : kind === "map" ? 13 : 10 });
  }
  return boxes;
}

export const cleanBoxes = (layout: Layout) => layout.map(({ i, x, y, w, h }) => ({ i, x, y, w, h }));

export function adjustBox(boxes: WidgetBox[], id: string, patch: Partial<WidgetBox>) {
  const changed = boxes.map(b => {
    if (b.i !== id) return b;
    const next = { ...b, ...patch };
    next.x = Math.min(next.x, 12 - next.w);
    return next;
  });
  // Keep the edited card anchored. Push intersecting neighbors below it.
  const ordered = [changed.find(b => b.i === id)!, ...changed.filter(b => b.i !== id).sort((a,b) => a.y - b.y)];
  const result: WidgetBox[] = [];
  for (const box of ordered) {
    const card = { ...box };
    for (;;) {
      const hit = result.find(b => b.x < card.x + card.w && card.x < b.x + b.w && b.y < card.y + card.h && card.y < b.y + b.h);
      if (!hit) break;
      card.y = hit.y + hit.h;
    }
    result.push(card);
  }
  return result;
}

export function WorkshopGrid({ section, nodes, editing, card }: {
  section: DashboardSection; nodes: ArtifactState["nodes"]; editing?: Editing;
  card: (id: string) => ReactNode;
}) {
  const { width, containerRef, mounted } = useContainerWidth();
  const layout = layoutOf(section, nodes).map(box => ({ ...box, minW: 3, minH: 3 }));
  const commit = (next: Layout, _old: unknown, moved: { i: string } | null) => {
    if (editing && moved) editing.change(section.id, adjustBox(cleanBoxes(next), moved.i, {}));
  };
  return <div ref={containerRef} className="ws-live-grid">
    {mounted && width > 0 && (width < 460 && !editing ?
      [...layout].sort((a,b) => a.y - b.y || a.x - b.x).map(box =>
        <div className="ws-live-card stacked" key={box.i}>{card(box.i)}</div>) :
      <GridLayout width={width} layout={layout} compactor={noCompactor}
        gridConfig={{ cols: 12, rowHeight: 32, margin: [10,10], containerPadding: [0,0] }}
        dragConfig={{ enabled: !!editing, handle: ".ws-live-handle" }} resizeConfig={{ enabled: !!editing }}
        onDragStop={commit} onResizeStop={commit}>
        {layout.map(box => <div key={box.i} data-widget={box.i} className={"ws-live-card" + (editing?.selected === box.i ? " chosen" : "")}>
          {editing && <button className="ws-live-handle" onMouseDown={() => editing.select(box.i)}
            onClick={() => editing.select(box.i)}>⠿ {nodes.find(n => n.id === box.i)?.data.label}</button>}
          <div className="ws-card-content">{card(box.i)}</div>
        </div>)}
      </GridLayout>)}
  </div>;
}
