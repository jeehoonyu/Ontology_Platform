import {useState} from "react";
import {postJson} from "../api";

type Answer = {
  plan:{operation:string;resource:string;group:string;start:string;end:string};
  count:number;
  rows:{id:string;project:string;name:string}[];
  groups:{name:string;count:number}[];
  steps:{link:string;project:string;source:string;predicate:string;target:string;inferred:boolean;
    evidence?:string;document?:string;fingerprint?:string}[];
};

export function PlatformQuestions(){
  const [question,setQuestion]=useState("");
  const [project,setProject]=useState("");
  const [answer,setAnswer]=useState<Answer>();
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState("");
  function reset(){setAnswer(undefined);setError("")}
  async function ask(){
    reset();setBusy(true);
    try{
      setAnswer(await postJson<Answer>("/ontology-generator/platform-query",
        {question,project:project.trim()||null}));
    }catch(e){setError(e instanceof Error?e.message:"Unable to answer question.")}
    finally{setBusy(false)}
  }
  return <details className="doc-link">
    <summary>Ask across documents and projects</summary>
    <p>Search applied relationships or summarize objects, links, types, datasets and pipelines. Connections follow up to four links in either direction within one project.</p>
    <fieldset disabled={busy}>
      <div className="button-row">
        {["Count objects by project","List datasets","How is Northstar connected to Harbor Labs?"].map(q=>
          <button type="button" key={q} onClick={()=>{reset();setQuestion(q)}}>{q}</button>)}
      </div>
      <label>Project ID<input placeholder="All accessible projects" maxLength={120} value={project}
        onChange={e=>{reset();setProject(e.target.value)}}/></label>
      <label>Platform question<input value={question} maxLength={400} onChange={e=>{reset();setQuestion(e.target.value)}}
        onKeyDown={e=>{if(e.key==="Enter"){e.preventDefault();if(question.trim())void ask()}}}/></label>
      <button type="button" disabled={!question.trim()} onClick={ask}>{busy?"Searching...":"Ask platform"}</button>
    </fieldset>
    {error&&<p role="alert">{error}</p>}
    {answer&&<section aria-label="Platform answer" aria-live="polite">
      {answer.plan.operation==="path"?<>
        <h3>{answer.plan.start} &harr; {answer.plan.end}</h3>
        {!answer.count&&<p>No visible path within four links. Check the exact names and project.</p>}
        <ol>{answer.steps.map(s=><li key={s.link} className="doc-link">
          {s.inferred&&<p><strong>Possible match</strong> &middot; Same name and type, different records. Verify identity.</p>}
          <strong>{s.source} &rarr; {s.predicate} &rarr; {s.target}</strong>
          <p>{s.project} / {s.document||s.link}</p>
          {s.evidence&&<q>{s.evidence}</q>}
          {s.fingerprint&&<details><summary>Source text SHA-256</summary>{s.fingerprint}</details>}
        </li>)}</ol>
      </>:<>
        <h3>{answer.count} {answer.plan.resource}{answer.plan.operation==="group"&&" by "+answer.plan.group}</h3>
        {answer.groups.map(g=><p key={g.name}>{g.name} &middot; {g.count}</p>)}
        {answer.rows.length>0&&<ul>{answer.rows.map(r=><li key={r.id}>{r.project} / {r.name||r.id}</li>)}</ul>}
        {answer.rows.length>0&&answer.count>answer.rows.length&&<p role="note">Showing the first 100. Choose a project to narrow results.</p>}
      </>}
    </section>}
  </details>
}
