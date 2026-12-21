import { MarketCard, MarketBar, useMarketFilters } from "./MarketWidgets";
import { WorkshopGrid, type Editing } from "./WorkshopGrid";
import { widgetSource as sourceOf } from "./workshopFields";
import { lazy, Suspense, useState } from "react";
import { useQueries, useQuery } from "@tanstack/react-query";
import { api, postJson } from "../api";
import type { ArtifactNodeData, PlatformArtifact } from "../api/artifactApi";
import type { DashboardResult } from "../api/dataMediaApi";
import { Dialog } from "../components/layout/Dialog";
import { DataGrid } from "../components/data/DataGrid";
import { sectionsFor } from "./DashboardEditor";
import { WorkshopChart } from "./WorkshopChart";

const WorkshopMap = lazy(() => import("./WorkshopMap"));
type Dashboard = Pick<PlatformArtifact, "id" | "display_name" | "current_revision" | "state">;
type Filter = { source: string; column: string; value: string };

export function PublishedWorkshop({ id }: { id: string }) {
  const published = useQuery({
    queryKey: ["published-workshop", id], retry: false, refetchOnMount: "always",
    queryFn: () => api<Dashboard>("/artifacts/" + encodeURIComponent(id) + "/published")
  });
  if (published.isError) return <p role="alert">{published.error.message}</p>;
  if (!published.data || published.isFetching) return <p>Opening published dashboard…</p>;
  return <main className="ws-published"><DashboardView key={published.data.current_revision} artifact={published.data} /></main>;
}

export function WorkshopPreview({ artifact, close }: { artifact: Dashboard; close: () => void }) {
  return <Dialog className="workshop-preview" label="Workshop preview" onClose={close}>
    <DashboardView artifact={artifact} close={close} />
  </Dialog>;
}

export function DashboardView({ artifact, close, editing }: { artifact: Dashboard; close?: () => void; editing?: Editing }) {
  const { nodes = [], dashboard } = artifact.state;
  const market=useMarketFilters();
  const sections = sectionsFor(nodes, dashboard);
  const byId = new Map(nodes.map(n => [n.id, n.data]));
  const sources = [...new Set(nodes.map(n => sourceOf(n.data)).filter(Boolean))];
  const [filters, setFilters] = useState<Record<string, Filter>>({});
  const [pages, setPages] = useState<Record<string, number>>({});
  const [bounds, setBounds] = useState<Record<string, number[] | undefined>>({});
  const [areas, setAreas] = useState<Record<string, boolean>>({});
  function mapArea(id: string, source: string, area?: number[], linked = false) {
    setBounds(old => ({ ...old, [id]: area }));
    setAreas(old => ({ ...old, [id]: linked }));
    if (linked || areas[id]) setPages(old => ({ ...old, [source]: 0 }));
  }
  function chartFilter(id: string, source: string, column: string, value: string) {
    setPages(old => ({ ...old, [source]: 0 }));
    setFilters(old => ({ ...old, [id]: {source, column, value} }));
  }
  const requests = sources.map(source => {
    const widgets = nodes.filter(n => sourceOf(n.data) === source);
    return {
      source, page: pages[source] || 0,
      filters: Object.values(filters).filter(f => f.source === source),
      table: widgets.some(n => n.data.nodeType === "object_table"),
      widgets: widgets.filter(n => ["map","chart"].includes(n.data.nodeType)).map(({ id, data }) => ({
        id, kind: data.nodeType, group: data.groupColumn, measure: data.measureColumn, operation: data.operation,
        series: data.chartType === "line" || data.chartType === "area",
        lat: data.latitudeColumn, lng: data.longitudeColumn, bounds: bounds[id], filter_dashboard: !!areas[id]
      }))
    };
  });
  const queries = useQueries({ queries: requests.map(body => ({
    queryKey: ["workshop-query", artifact.id, artifact.current_revision, body],
    queryFn: () => postJson<DashboardResult>("/workshop-data/query", body),
    retry: false, gcTime: 0, refetchOnMount: "always" as const
  })) });
  const datasets = sources.map((source,i) => ({ source, query: queries[i] }));

  function render(id: string, data: ArtifactNodeData) {
    if(data.marketKind)return <MarketCard key={JSON.stringify([id,data.marketSymbol,market.filters])} data={data} {...market}/>;
    const source = sourceOf(data);
    const dataset = datasets.find(d => d.source === source);
    if (!dataset) return <p>Bind data in the editor to preview this widget.</p>;
    const { query } = dataset;
    if (query.isError) return <div>
      {/^(401|403) /.test(query.error.message) ? "Access denied." : "Could not load " + data.label + "."}
      <button disabled={query.isFetching} onClick={() => void query.refetch()}>Retry {data.label}</button>
    </div>;
    if (!query.data) return <p role="status">Loading {data.label}…</p>;
    const { columns, rows, matched, choices, charts, maps } = query.data;
    const page = pages[source] || 0;
    if (data.nodeType === "metric") return <><small>Record count</small><output>{matched}</output></>;
    if (data.nodeType === "object_table") return <>
      <DataGrid key={page} rows={rows} label={data.label} empty="No matching records." />
      {(matched > 100 || page > 0) && <div className="ws-row">
        <button disabled={!page} onClick={() => setPages({ ...pages, [source]: page - 1 })}>Previous page</button>
        Page {page + 1} of {Math.ceil(matched/100)} · Table tools apply to this page
        <button disabled={(page+1)*100 >= matched} onClick={() => setPages({ ...pages, [source]: page + 1 })}>Next page</button>
      </div>}
    </>;
    if (data.nodeType === "filter") {
      const filter = filters[id];
      const column = filter?.column || "";
      const values = Array.isArray(choices[column]) ? choices[column] : [];
      return <div className="workshop-filter">
        <select aria-label={data.label + " column"} value={column}
          onChange={event => { setPages({ ...pages, [source]: 0 }); setFilters({ ...filters, [id]: { source, column: event.target.value, value: "" } }); }}>
          <option value="">Choose column</option>
          {columns.map(name => <option key={name}>{name}</option>)}
        </select>
        <select aria-label={data.label + " value"} disabled={!column} value={filter?.value || ""}
          onChange={event => { setPages({ ...pages, [source]: 0 }); setFilters({ ...filters, [id]: { source, column, value: event.target.value } }); }}>
          <option value="">All values</option>
          {values.map(value => <option key={value} value={value}>{String(JSON.parse(value)) || "(empty)"}</option>)}
        </select>
        {values.length > 500 && <small>Showing the first {values.length} distinct values</small>}
      </div>;
    }
    if (!matched) return <p>No matching records.</p>;
    if (data.nodeType === "chart" && data.groupColumn && !columns.includes(data.groupColumn)) return <p>Choose a valid grouping field in Dashboard.</p>;
    if (data.nodeType === "chart") return <WorkshopChart result={charts[id]} data={data}
      select={value => chartFilter(id, source, charts[id].column, value)} />;
    if (data.nodeType === "map") return <Suspense fallback={<p>Loading map…</p>}>
      <WorkshopMap result={maps[id]} matched={matched} limited={!!bounds[id]}
        search={area => mapArea(id, source, area)} filter={area => mapArea(id, source, area, true)} />
    </Suspense>;
    return <p>Live preview is unavailable for this widget.</p>;
  }

  return <>
    {!editing && <header><div><span className="eyebrow">{close ? "Workshop" : "Published"} / Revision {artifact.current_revision}</span>
      <h2>{artifact.display_name}</h2></div>{close && <button onClick={close}>Back to editor</button>}</header>}
    {nodes.some(n=>n.data.marketKind) && <MarketBar {...market}/>}
    {!nodes.length && <p>Add a widget to start.</p>}
    {nodes.map(({ id, data }) => {
      const source = sourceOf(data);
      if (data.nodeType === "map" && areas[id]) return <button key={id} onClick={() => mapArea(id, source)}>
        Clear {data.label} area</button>;
      const filter = filters[id];
      if (data.nodeType !== "chart" || !filter?.value) return null;
      return <button key={id} onClick={() => chartFilter(id, source, filter.column, "")}>
        Clear {data.label} · {filter.column} = {filter.value}</button>;
    })}
    {datasets.map(({ source, query }) => query.isError ?
      <p key={source} role="alert">Unable to read dataset. {query.error.message}</p> :
      !query.data || query.isFetching ? <p key={source} role="status">Loading records…</p> :
      <p key={source} aria-live="polite">{query.data.display_name} · {query.data.matched} of {query.data.total} records</p>)}
    <div className="ws-grid">
      {sections.map(s => <section key={s.id} className="ws-section" style={{ gridColumn: "span " + s.width, minHeight: s.height }}>
        <h3>{s.name}</h3>
        {editing || s.boxes ? <WorkshopGrid section={s} nodes={nodes} editing={editing} card={id => {
          const data = byId.get(id)!;
          return <>{!editing && <h4>{data.label}</h4>}{render(id, data)}</>;
        }} /> : <div className="workshop-widgets">
          {s.items.map(id => {
            const data = byId.get(id)!;
            const source = datasets.find(d => d.source === sourceOf(data));
            return <section key={id} className={s.width <= 6 || ["object_table","map","chart"].includes(data.nodeType) ? "wide" : ""}>
              <h4>{data.label}</h4>
              {sources.length > 1 && <small className="ws-source">{source?.query.data?.display_name}</small>}
              {render(id, data)}
            </section>;
          })}
        </div>}
      </section>)}
    </div>
  </>;
}
