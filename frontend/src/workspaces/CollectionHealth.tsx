import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";

type Run = {
  stage?:string; heartbeat?:number; stalled?:boolean;
  id:number; kind:string; state:string; started:number; finished:number|null; symbols:number;
  news:number; prices:number; duplicates:number; retries:number; backup:string|null; error:string|null;
};
type Health = {
  runs:Run[]; failures:{symbol:string; issues:string; saved?:number; latest:number|null; checked:number}[];
  lagging?:string[]; stale?:number; last:number|null; missed:boolean; expected:number; forecasts:number; settled:number;
};
const timestamp = (n:number) => new Date(n*1000).toLocaleString();
const session = (day:number) => new Date(day*86400000).toLocaleDateString("en-CA",{timeZone:"UTC"});

export function CollectionHealth() {
  const client = useQueryClient();
  const [busy,setBusy] = useState("");
  const [message,setMessage] = useState("");
  const query = useQuery({
    queryKey:["market-health"],queryFn:()=>api<{health:Health|null}>("/financial/health"),
    retry:false,refetchInterval:30000
  });
  const data = query.data?.health;
  if (query.isError) return <p role="alert">Collection monitoring unavailable. Saved data may be out of date.</p>;
  if (!data) return query.isLoading ? null : <p>Collection monitoring has no run history.</p>;
  const latest = data.runs[0];
  async function retry(symbol:string) {
    setBusy(symbol);
    setMessage("");
    try {
      const result = await api<{complete:boolean}>("/financial/retry?symbol="+encodeURIComponent(symbol),{method:"POST"});
      setMessage(symbol+(result.complete?" recovered.":" still needs attention."));
      await Promise.all(["financial-archive","market-coverage"].map(key=>client.invalidateQueries({queryKey:[key]})));
    } catch(error) {
      setMessage(String(error).includes("403")?"Operator permission required.":"Retry unavailable. Check for an active run.");
    } finally {
      await query.refetch();
      setBusy("");
    }
  }
  return <section aria-label="Collection monitoring">
    {data.missed && <p role="alert">Scheduled collection overdue. Check the collector on the scheduled host.</p>}
    {latest?.stalled && <p role="alert">No collection progress for 15 minutes. Check the scheduled worker before retrying.</p>}
    {latest?.error && <p role="alert">{latest.error}</p>}
    <details>
      <summary>Collection health · {latest?.state ?? "No runs"} · {data.failures.length} pending or failed</summary>
      <p>Last full success {data.last ? timestamp(data.last) : "not recorded"} · Expected close {session(data.expected)}</p>
      {data.stale != null && <p>{data.stale} companies missing the expected close in saved history</p>}
      {!!data.lagging?.length && <details><summary>Price feed behind expected session ({data.lagging.length})</summary>
        <p>{data.lagging.join(", ")}</p>
      </details>}
      <p>{data.forecasts} forecasts recorded · {data.settled} outcomes settled</p>
      {message && <p role="status">{message}</p>}
      {data.failures.map(item=><p key={item.symbol}>
        <strong>{item.symbol}</strong> · {item.issues} · Checked {timestamp(item.checked)}
        {item.latest ? " · Last feed close "+session(item.latest) : " · No feed close"}{" "}
        {item.saved && <span> · Saved close {session(item.saved)} </span>}
        <button type="button" disabled={!!busy || latest?.state==="running"} onClick={()=>void retry(item.symbol)}>
          {busy===item.symbol?"Retrying…":"Retry "+item.symbol}
        </button>
      </p>)}
      <h3>Recent runs</h3>
      {data.runs.map(run=><p key={run.id}>
        #{run.id} · {run.kind} · {run.state} · {timestamp(run.started)} {run.finished && "→ "+timestamp(run.finished)}
        {run.stage && <> · {run.stage} {run.heartbeat && <>· Last progress {timestamp(run.heartbeat)}</>}</>}
        <br/>{run.symbols} symbols · {run.prices} new closes · {run.news} new stories · {run.duplicates} duplicates · {run.retries} retries
        <br/>{run.backup?"Backup verified":run.error ?? (run.kind==="retry"?"Covered by next scheduled backup":"No backup recorded")}
      </p>)}
    </details>
  </section>;
}
