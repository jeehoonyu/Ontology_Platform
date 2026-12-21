import {useRef,useState} from "react";
import {api,postJson} from "../api";
import "./DocumentStudio.css";
import {PlatformQuestions} from "./PlatformQuestions";

type Entity={name:string;kind:string};
type Link={source:string;target:string;predicate:string;evidence:string};
type Result={entities:Entity[];links:Link[];model:string;excluded:number};
type Answer={plan:{operation:string;subject:string;filter_field:string;value:string;relation?:string;group_by:string};
  count:number;groups:Record<string,number>;rows:(Entity|Link)[]};
type Saved={drafts:{id:string;title:string;rows:number}[]};
const base="/ontology-generator/documents/";
const sample="Northstar supplies Meridian. Meridian acquired Harbor Labs. Harbor Labs operates in Boston.";

export function DocumentStudio({review,open}:{review:(id:string)=>void;open:(id:string)=>void}){
  const dialog=useRef<HTMLDialogElement>(null);
  const [doc,setDoc]=useState<{name:string;text:string;ocrPages?:number[]}>({name:"Pasted text",text:""});
  const [result,setResult]=useState<Result>();
  const [question,setQuestion]=useState("");
  const [answer,setAnswer]=useState<Answer>();
  const [busy,setBusy]=useState("");
  const [error,setError]=useState("");
  const [checked,setChecked]=useState(false);
  const [applied,setApplied]=useState<{entities:number;links:number;object_type:string}>();
  const [confirm,setConfirm]=useState(false);
  const [saved,setSaved]=useState<Saved>();
  function update(next?:Result){
    setResult(next);setApplied(undefined);setConfirm(false);setChecked(false);setSaved(undefined);setAnswer(undefined);setError("");
  }
  function replace(next:typeof doc){
    setDoc(next);update();setQuestion("");
  }
  async function run(label:string,task:()=>Promise<void>){
    setBusy(label);setError("");
    try{await task()}catch(e){setError(e instanceof Error?e.message:"Unable to process document.")}
    finally{setBusy("")}
  }
  const graph={document:doc,entities:result?.entities,links:result?.links};
  function ask(q:string){
    setQuestion(q);setAnswer(undefined);
    void run("Analyzing question…",async()=>setAnswer(await postJson<Answer>(base+"ask",{...graph,question:q})));
  }
  return <>
    <button type="button" onClick={()=>dialog.current?.showModal()}>Document AI</button>
    <dialog ref={dialog} className="document-studio" aria-label="Document AI">
      <header><h2>Document AI</h2><button type="button" onClick={()=>dialog.current?.close()}>Close</button></header>
      <PlatformQuestions/>
      <fieldset disabled={!!busy}>
        <p>Extract evidence with local Ollama. Review the records before saving them to the default project.</p>
        <div className="button-row">
          <input aria-label="Choose document" type="file" accept=".txt,.md,.csv,.pdf,.docx,.png,.jpg,.jpeg,.webp" onChange={e=>{
            const file=e.target.files?.[0];e.target.value="";
            if(!file)return;
            const data=new FormData();data.append("file",file);
            void run("Reading document…",async()=>replace(await api<typeof doc>(base+"read",{method:"POST",body:data})));
          }}/>
          <button onClick={()=>replace({name:"Example.txt",text:sample})}>Use example</button>
          <button onClick={()=>replace({name:"Pasted text",text:""})}>Clear document</button>
        </div>
        {!!doc.ocrPages?.length&&<p>OCR used on pages {doc.ocrPages.join(", ")}. Correct errors below before extracting.</p>}
        <label>Source text · {doc.name}
          <textarea rows={5} maxLength={16000} value={doc.text} placeholder="Paste a report or choose a file" onChange={e=>replace({...doc,text:e.target.value})}/>
        </label>
        <div className="button-row">
          <button disabled={!doc.text.trim()} onClick={()=>void run("Extracting with local AI…",async()=>update(await postJson<Result>(base+"extract",doc)))}>Extract entities and links</button>
          <small>{doc.text.length.toLocaleString()} / 16,000 characters · 4 MB file limit</small>
        </div>
        {result&&<>
          <p>{result.model} · {result.excluded} unsupported or duplicate suggestions removed. Verify direction, meaning and exact source wording.</p>
          <h3>Entities ({result.entities.length})</h3>
          {result.entities.map((entity,i)=><div className="doc-entity" key={i}>
            <input aria-label={"Entity name "+(i+1)} value={entity.name} onChange={e=>{
              const name=e.target.value;
              update({...result,entities:result.entities.map((v,j)=>i===j?{...v,name}:v),
                links:result.links.map(l=>({...l,source:l.source===entity.name?name:l.source,target:l.target===entity.name?name:l.target}))});
            }}/>
            <input aria-label={"Entity type "+(i+1)} value={entity.kind} onChange={e=>update({...result,entities:result.entities.map((v,j)=>i===j?{...v,kind:e.target.value}:v)})}/>
            <button onClick={()=>update({...result,entities:result.entities.filter((_,j)=>i!==j),
              links:result.links.filter(l=>l.source!==entity.name&&l.target!==entity.name)})}>Remove {entity.name}</button>
          </div>)}
          <button onClick={()=>update({...result,entities:[...result.entities,{name:"",kind:"Company"}]})}>Add entity</button>
          <small> Removing an entity also removes its links.</small>
          <h3>Relationships ({result.links.length})</h3>
          {result.links.map((link,i)=>{
            function patch(part:Partial<Link>){update({...result!,links:result!.links.map((v,j)=>i===j?{...v,...part}:v)})}
            return <div className="doc-link" key={i}>
              <div className="doc-entity">
                {(["source","predicate","target"] as const).map(k=>k==="predicate"?
                  <input key={k} aria-label={"Relationship "+(i+1)} value={link.predicate} onChange={e=>patch({predicate:e.target.value})}/>:
                  <select key={k} aria-label={k+" "+(i+1)} value={link[k]} onChange={e=>patch({[k]:e.target.value})}>
                    {result.entities.map((v,j)=><option key={j}>{v.name}</option>)}
                  </select>)}
              </div>
              <label>Exact excerpt {i+1}<textarea rows={2} value={link.evidence} onChange={e=>patch({evidence:e.target.value})}/></label>
              <button onClick={()=>update({...result,links:result.links.filter((_,j)=>i!==j)})}>Remove link {i+1}</button>
            </div>;
          })}
          <button disabled={result.entities.length<2} onClick={()=>update({...result,links:[...result.links,{source:result.entities[0].name,target:result.entities[1].name,predicate:"",evidence:""}]})}>Add relationship</button>
          <h3>Ask about these records</h3>
          <div className="button-row">
            {["Count entities by type","List relationships"].map(q=><button key={q} onClick={()=>ask(q)}>{q}</button>)}
          </div>
          <label>Question<input value={question} maxLength={400} placeholder="Which companies supply Meridian?" onChange={e=>{setQuestion(e.target.value);setAnswer(undefined)}}/></label>
          <button disabled={!question.trim()||!result.entities.length} onClick={()=>ask(question)}>Ask document</button>
          {answer&&<div className="doc-link">
            <strong>{answer.count} matching {answer.plan.subject}</strong>
            <p>{answer.plan.operation} · {answer.plan.filter_field} {answer.plan.value} {answer.plan.relation} {answer.plan.operation==="group"&&" grouped by "+answer.plan.group_by}</p>
            {Object.entries(answer.groups).map(([k,n])=><p key={k}>{k} · {n}</p>)}
            {answer.rows.map((r,i)=><p key={i}>{"name" in r?r.name+" · "+r.kind:<>{r.source} → {r.predicate} → {r.target}<br/><small>{r.evidence}</small></>}</p>)}
          </div>}
          <h3>Save reviewed records</h3>
          <p>Creates project datasets and drafts for entities and relationships. Only excerpts and reviewed fields are saved. Apply the reviewed graph here to create connected objects, or inspect the individual drafts without applying them.</p>
          <label><input type="checkbox" checked={checked} onChange={e=>setChecked(e.target.checked)}/> I reviewed the entities and supporting excerpts</label>
          <button disabled={!!saved||!checked||!result.entities.length} onClick={()=>void run("Saving drafts…",async()=>setSaved(await postJson<Saved>(base+"drafts",{...graph,confirmed:true})))}>Create ontology drafts</button>
          {saved&&!applied&&<>
            <label><input type="checkbox" checked={confirm} onChange={e=>setConfirm(e.target.checked)}/> Create these object types, records and directed links in the default project</label>
            <button disabled={!confirm||!checked} onClick={()=>void run("Creating graph…",async()=>setApplied(await postJson<{entities:number;links:number;object_type:string}>(base+"apply",{confirmed:true,drafts:saved.drafts.map(d=>d.id)})))}>Apply reviewed graph</button>
          </>}
          {applied&&<p role="status">Created {applied.entities} entities and {applied.links} links. <button onClick={()=>{dialog.current?.close();open(applied.object_type)}}>Open entity type</button></p>}
          {saved?.drafts.map(d=><button key={d.id} onClick={()=>{review(d.id);dialog.current?.close()}}>Review {d.title} ({d.rows})</button>)}
        </>}
      </fieldset>
      {busy&&<p role="status">{busy}</p>}
      {error&&<p role="alert">{error}</p>}
    </dialog>
  </>;
}
