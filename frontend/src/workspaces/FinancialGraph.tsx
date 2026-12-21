import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Background, Controls, Position, ReactFlow, type Node, type Edge } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { api } from "../api";

type Revision = {revision:number; status:string; changed:number; reviewer:string; reason?:string; url:string};
type Fact = Revision & {
  id:string; kind:string; source:string; target:string; label:string; seen:number; effective:number;
  history?:Revision[]; check?:string; stale?:boolean;
  details:{suggestion?:string;excerpt?:string;reason?:string;model?:string;cutoff?:number;inputs?:number[];predictions?:number[];observed?:number; score?:number; method?:string; published?:string; accepted?:string; sales?:number; document?:string};
};
type Graph = {
  root:string; edges:Fact[]; names:Record<string,{name:string;symbol:string}>;
  verified:number; conflicts:number; pending:number; canReview:boolean;
};
const stamp=(n:number)=>new Date(n*1000).toISOString();
const kinds:Record<string,string>={forecast:"Forecast run",disclosure:"Earnings disclosure",mentions:"News",peer:"Industry peer",competitor:"Competitor",filing:"SEC filing",earnings:"Earnings",sector:"Sector",security:"Security",listing:"Listing"};

function Explorer({symbol,readOnly,through}:{symbol:string;readOnly?:boolean;through?:string}) {
  type Layout = Record<string,{x:number;y:number}>;
  const [layout,setLayout]=useState<Layout>({});
  const [undo,setUndo]=useState<{before:Layout;id:string}[]>([]);
  const drag=useRef<{before:Layout; id:string; cancelled:boolean}|null>(null);
  useEffect(()=>{
    function cancel(event:KeyboardEvent){
      if(event.key==="Escape" && drag.current){
        drag.current.cancelled=true;
        setLayout(drag.current.before);
      }
    }
    window.addEventListener("keydown",cancel);
    return ()=>window.removeEventListener("keydown",cancel);
  },[]);
  const [trail,setTrail]=useState([symbol]);
  const focus=trail.at(-1)!;
  const [day,setDay]=useState(through?through+"T23:59:59":"");
  const [reason,setReason]=useState("");
  const [checked,setChecked]=useState(false);
  const [selected,setSelected]=useState("");
  const [filter,setFilter]=useState("Evidence");
  const [source,setSource]=useState("");
  const [message,setMessage]=useState("");
  const [limit,setLimit]=useState(2);
  const [busy,setBusy]=useState(false);
  const query=useQuery({queryKey:["financial-graph",focus,day],retry:false,
    queryFn:()=>api<Graph>("/financial/graph?symbol="+encodeURIComponent(focus)+(day?"&at="+Date.parse(day+"Z")/1000:""))});
  const positionKey="financial-layout-v1/"+focus+"/"+day;
  useEffect(()=>{
    try{setLayout(JSON.parse(localStorage.getItem(positionKey)??"{}"))}catch{setLayout({})}
    setUndo([]);
  },[positionKey]);
  const data=query.data;
  const edges=data?.edges ?? [];
  const approved=(f:Fact)=>["verified","classified","approved"].includes(f.status);
  const list=edges.filter(f=>filter==="Evidence"?approved(f):filter==="Review queue"?f.status==="pending":
    filter==="Suggestions"?!!f.details.suggestion&&f.status==="pending":
    filter==="Exceptions"?f.stale||f.status==="conflict"||["blocked","mismatch","unconfirmed"].includes(f.check??""):
    filter==="Forecasts"?f.kind==="forecast":filter==="News"?f.kind==="mentions":filter==="Companies"?["peer","competitor"].includes(f.kind):true);
  const fact=selected?list.find(f=>f.id===selected):list[0];
  useEffect(()=>{setReason("");setChecked(false)},[fact?.id,fact?.revision]);
  const other=(f:Fact)=>f.source===data?.root?f.target:f.source;
  const related=(f:Fact)=>data?.names[other(f)];
  const title=(f:Fact)=>kinds[f.kind]+" · "+(related(f)?.symbol ?? f.label);
  function reset(){setReason("");setChecked(false);setSelected("");setSource("");setMessage("");}
  async function decide(f:Fact,status:string){
    setBusy(true);
    try {
      const saved=await api<Fact>("/financial/graph/review",{method:"POST",body:JSON.stringify({
        id:f.id,revision:f.revision,status,checked,reason,evidence:f.kind==="peer"?source:null
      })});
      await query.refetch();setReason("");setChecked(false);
      setFilter("All links");setSelected(saved.id);setSource("");
      setMessage("Saved revision "+saved.revision+" · "+saved.status);
    } catch(error){
      setMessage(String(error).includes("409")?"Revision changed. Reload evidence before reviewing.":"Unable to save. Check permission and filing URL.");
    } finally {setBusy(false);}
  }
  const nodes:Node[]=[];
  const links:Edge[]=[];
  if(data){
    nodes.push({sourcePosition:Position.Right,targetPosition:Position.Left,id:data.root,position:{x:0,y:175},data:{label:focus+" · "+data.names[data.root].name},
      style:{border:"2px solid var(--palette-blue-2)"}});
    const visible=edges.filter(f=>approved(f)&&!["mentions","peer","competitor"].includes(f.kind));
    for(const kind of ["competitor","peer","mentions"]){
      const category=edges.filter(f=>f.kind===kind && approved(f));
      for(const [index,edge] of category.entries()){
        if(index>=limit) break;
        visible.push(edge);
      }
    }
    if(fact&&!visible.includes(fact)) visible.push(fact);
    if(fact?.kind==="competitor"){
      const duplicate=visible.findIndex(f=>f.kind==="peer" && other(f)===other(fact));
      if(duplicate>=0) visible.splice(duplicate,1);
    }
    let left=0,right=0;
    for(const f of visible){
      const incoming=["peer","competitor","mentions"].includes(f.kind);
      const node=incoming?other(f):f.target;
      const parent=incoming?data.root:f.source;
      if(!nodes.some(n=>n.id===node)){
        const position=incoming?{x:-235,y:left++*90}:parent===data.root?{x:235,y:right++*130}:
          {x:465,y:nodes.find(n=>n.id===parent)?.position.y ?? 0};
        nodes.push({sourcePosition:Position.Right,targetPosition:Position.Left,id:node,position,data:{label:f.kind==="mentions"?"News · "+f.status:title(f)},ariaLabel:title(f),className:"market-node",
          style:{border:f.id===fact?.id?"2px solid var(--palette-blue-2)":undefined}});
      }
      links.push({id:f.id,source:incoming?node:parent,target:incoming?parent:node,
        style:{strokeDasharray:approved(f)?undefined:"5 4"},selected:f.id===fact?.id});
    }
  }
  const placed=nodes.map(n=>({...n,position:layout[n.id]??n.position}));
  function keyboardMove(event:React.KeyboardEvent){
      const target=event.target;
      if(!(target instanceof HTMLElement)||!target.classList.contains("react-flow__node"))return;
      const n=placed.find(item=>item.id===target.dataset.id);
      if(!n)return;
      const delta:Record<string,number[]>={ArrowLeft:[-16,0],ArrowRight:[16,0],ArrowUp:[0,-16],ArrowDown:[0,16]};
      const step=delta[event.key];
      if(!step||drag.current)return;
      event.preventDefault();
      event.stopPropagation();
      const {x,y}=layout[n.id]??n.position;
      setUndo(history=>[...history,{before:layout,id:n.id}]);
      setLayout({...layout,[n.id]:{x:x+step[0],y:y+step[1]}});
  }
  return <section className="financial-explorer" aria-label="Financial ontology">
    <div className="financial-tools">
      {trail.length>1 && <button type="button" onClick={()=>{const previous=[...trail];previous.pop();setTrail(previous);reset();}}>Back to {trail.at(-2)}</button>}
      <strong>{focus}</strong>
      {!readOnly && <label>As of (UTC) <input type="datetime-local" step="0.001" value={day} onChange={e=>{setDay(e.target.value);reset();}}/></label>}
      {!readOnly && day && <button type="button" onClick={()=>{setDay("");setMessage("");setChecked(false);setReason("");}}>Return to current</button>}
      <label>Show links <select value={filter} onChange={e=>{setFilter(e.target.value);reset();}}>
        {["Evidence","Companies","News","Forecasts","Suggestions","Exceptions","Review queue","All links"].map(t=><option key={t}>{t}</option>)}
      </select></label>
      <label>Preview per category <select value={limit} onChange={e=>setLimit(Number(e.target.value))}>
        <option value={2}>2</option><option value={5}>5</option><option value={Infinity}>All</option>
      </select></label>
      <button type="button" onClick={()=>{try{localStorage.setItem(positionKey,JSON.stringify(layout));setMessage("Layout saved in this browser.")}catch{setMessage("Browser storage unavailable.")}}}>Save layout</button>
      <button type="button" disabled={!undo.length} onClick={event=>{
        const history=[...undo];
        const move=history.pop();
        if(!move)return;
        const root=event.currentTarget.closest(".financial-explorer");
        setLayout(move.before);
        // React Flow may hide or replace the node while measuring its new position.
        const button=event.currentTarget;
        function restoreFocus(remaining:number){
          if(!root?.isConnected)return;
          const node=root.querySelector<HTMLElement>('.react-flow__node[data-id="'+CSS.escape(move!.id)+'"]');
          const active=document.activeElement;
          if(active!==document.body&&active!==button&&active!==node)return;
          if(node&&node!==active&&getComputedStyle(node).visibility==="visible"){
            node.focus({preventScroll:true});
          }
          if(remaining>0&&(!node||active!==node))requestAnimationFrame(()=>restoreFocus(remaining-1));
        }
        requestAnimationFrame(()=>restoreFocus(12));
        setUndo(history);
      }}>Undo move</button>
      <button type="button" onClick={()=>void query.refetch()}>Reload evidence</button>
    </div>
    {query.isError && <p role="alert">Evidence unavailable. Check the tracked symbol and archive import.</p>}
    {query.isFetching && <p>Loading evidence…</p>}
    {data && <>
      <p>Listings · {data.verified} verified · {data.pending} pending · {data.conflicts} conflicting. {edges.filter(f=>f.status==="pending").length} links awaiting review for {focus}.</p>
      {!edges.length ? <p>No evidence recorded by this date.</p> : <div className="financial-split">
        <div className="financial-canvas" onKeyDownCapture={keyboardMove}>
          <ReactFlow key={focus+day+filter+limit+fact?.id} nodes={placed} edges={links} fitView autoPanOnNodeDrag={false}
            onNodeDragStart={(_,node)=>{drag.current={before:layout,id:node.id,cancelled:false};}}
            onNodeDragStop={()=>{
              const move=drag.current;
              if(move&&!move.cancelled)setUndo(history=>[...history,{before:move.before,id:move.id}]);
              drag.current=null;
            }}
            onNodesChange={changes=>{
              if(drag.current?.cancelled)return;
              const next={...layout};
              for(const c of changes)if(c.type==="position"&&c.position)next[c.id]=c.position;
              if(changes.some(c=>c.type==="position"&&c.position)){
                const change=changes.find(c=>c.type==="position"&&c.position);
                if(!drag.current&&change?.type==="position")setUndo(history=>[...history,{before:layout,id:change.id}]);
                setLayout(next);
              }
            }}
            nodesConnectable={false} deleteKeyCode={null} minZoom={0.15}
            onNodeClick={(_,node)=>{
              if(node.id===data.root)return;
              const link=links.find(l=>l.source===data.root?l.target===node.id:l.target===data.root?l.source===node.id:l.target===node.id);
              if(link){reset();setFilter("All links");setSelected(link.id);}
            }} onEdgeClick={(_,edge)=>{reset();setFilter("All links");setSelected(edge.id);}}>
            <Background/><Controls showInteractive={false}/>
          </ReactFlow>
        </div>
        <div className="financial-inspector">
          <label>Relationship ({list.length})
            <select disabled={!list.length} value={fact?.id??""} onChange={e=>{reset();setSelected(e.target.value);}}>
              {list.map(f=><option key={f.id} value={f.id}>{title(f)} · {f.status}</option>)}
            </select>
          </label>
          {!fact ? <p>No matching relationships.</p> : <>
            <h3>{title(fact)}</h3>
            <p>{fact.status} · Revision {fact.revision} · {fact.reviewer}</p>
            <small>{fact.source} → {fact.target}</small>
            {related(fact) && <p><button type="button" onClick={()=>{setTrail([...trail,related(fact)!.symbol]);setFilter("Evidence");reset();}}>Explore {related(fact)!.symbol}</button></p>}
            {fact.details.sales && <p>Reported quarterly revenue or sales in USD billions</p>}
            {fact.details.accepted && <p>SEC accepted {fact.details.accepted} ET</p>}
            {fact.details.published && <p>Publication date {fact.details.published}</p>}
            {fact.details.observed && <p>News first seen {stamp(fact.details.observed)}</p>}
            {fact.details.score!=null && <p>{fact.details.method} · {fact.details.score.toFixed(3)}</p>}
            {fact.details.suggestion&&<p>Suggested by {fact.details.suggestion}</p>}
            {fact.details.excerpt&&<blockquote>{fact.details.excerpt}</blockquote>}
            {fact.check&&<p>Source check · {fact.check}</p>}
            {fact.stale&&<p>Evidence over 90 days old. Recheck before approval.</p>}
            {fact.details.reason&&<p>Decision · {fact.details.reason}</p>}
            {fact.details.model&&<><p>Model {fact.details.model.slice(0,12)} · Cutoff {stamp(fact.details.cutoff!)}</p>
              <p>Inputs · {fact.details.inputs?.map(v=>v.toFixed(4)).join(", ")}</p>
              <p>Forecasts · {fact.details.predictions?.map((v,i)=>["Majority","Momentum","FinBERT","Combined","Logistic","LightGBM"][i]+" "+v.toFixed(3)).join(", ")}</p>
              <small>This model used momentum, volatility and news. No EPS or filing input.</small></>}
            {fact.url.startsWith("https://")&&<p><a href={fact.url} target="_blank" rel="noopener noreferrer">Open source evidence</a></p>}
            {fact.details.document && <a href={fact.details.document} target="_blank" rel="noopener noreferrer">Read Form 8-K</a>}
            <p>Effective {stamp(fact.effective)}<br/>Imported {stamp(fact.seen)}<br/>Revised {stamp(fact.changed)}</p>
            {fact.history?.map(h=><p key={h.revision}>v{h.revision} · {h.status} · {h.reviewer} · {stamp(h.changed)} {h.reason}
              {!readOnly&&<button type="button" onClick={()=>{setSelected(fact.id);setDay(new Date(Math.ceil(h.changed*1000)).toISOString().slice(0,-1));setReason("");setChecked(false)}}>Replay v{h.revision}</button>}</p>)}
            {!readOnly && !day && data.canReview && fact.kind==="peer" && <>
              <label>Competition evidence <input type="url" placeholder="SEC filing URL" value={source} onChange={e=>setSource(e.target.value)}/></label>
              <button type="button" disabled={busy||!source} onClick={()=>void decide(fact,"propose")}>Propose competitor</button>
            </>}
            {!readOnly && !day && data.canReview && ["mentions","competitor","disclosure"].includes(fact.kind) && fact.status!=="verified" &&
              <div className="financial-tools">
                <label>Decision reason <input value={reason} maxLength={500} onChange={e=>setReason(e.target.value)}/></label>
                <label><input type="checkbox" checked={checked} onChange={e=>setChecked(e.target.checked)}/> I checked the source and relationship</label>
                <button type="button" disabled={busy||!reason.trim()||!checked||["blocked","mismatch","unconfirmed"].includes(fact.check??"")||fact.status==="approved"} onClick={()=>void decide(fact,"approved")}>Approve link</button>
                <button type="button" disabled={busy||!reason.trim()||fact.status==="rejected"} onClick={()=>void decide(fact,"rejected")}>Reject link</button>
              </div>}
          </>}
          {message && <p role="status">{message}</p>}
        </div>
      </div>}
      <small>Drag to arrange or focus a node and use arrow keys. Escape cancels a drag. Dashed links are unverified. The preview limit applies to peers, competitors and reviewed news. Use the relationship list to inspect more.</small>
    </>}
  </section>;
}

export function FinancialGraph({symbol,readOnly,through}:{symbol:string;readOnly?:boolean;through?:string}){
  const [open,setOpen]=useState(false);
  return <details onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>Financial ontology · Companies, news and earnings</summary>
    {open && <Explorer key={symbol+through} symbol={symbol} through={through} readOnly={readOnly}/>}
  </details>;
}
