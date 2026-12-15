import { Markets } from "./Markets";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Activity, Check, GitCompareArrows, Play, RefreshCw, Search, ShieldAlert, Sparkles, X } from "lucide-react";
import { DataTable, EmptyState, ErrorBanner, KeyValueGrid, LoadingState, Metric, Panel, StatusBadge } from "../components/data/DataDisplay";
import { APPROVAL, intentOf, RISK_BAND, SEVERITY, type Intent } from "../components/data/intents";
import { Tabs } from "../components/layout/Tabs";
import { Page } from "../components/workbench/Workbench";
import { AgentRuntimePanel } from "./AgentRuntimePanel";
import { listObjectTypes, type ObjectTypeSummary } from "../api/objectExplorerApi";
import {
  acceptEntityCandidate, bootstrapDecision, createDecisionScenario, createEntityJob, evaluateDecision,
  explainDecisionObject, getObjectTimeline, listDecisionRules, listDecisionScorecards, rejectEntityCandidate,
  type DecisionEvaluation, type DecisionExplanation, type DecisionRule, type DecisionScenario,
  type DecisionScorecard, type EntityCandidate, type EntityJob, type ObjectSnapshot
} from "../api/decisionApi";
import type { JsonValue, TableRow } from "../types";
import { propertySpecs, type PropertySpec } from "../utils/semanticRender";

type Tab = "risk" | "explain" | "timeline" | "entity" | "scenario" | "agent" | "markets";
const TABS: Array<{ id: Tab; label: string }> = [
  { id: "risk", label: "Risk Board" }, { id: "explain", label: "Explain Object" },
  { id: "timeline", label: "Timeline" }, { id: "entity", label: "Entity Resolution" },
  { id: "scenario", label: "Scenario Simulator" }, { id: "agent", label: "Agent Plan" }, { id: "markets", label: "Markets" }
];
const splitFields = (value: string) => value.split(",").map((item) => item.trim()).filter(Boolean);
function parsedValue(value: string): JsonValue {
  const trimmed = value.trim();
  if (trimmed.toLowerCase() === "true") return true;
  if (trimmed.toLowerCase() === "false") return false;
  const number = Number(trimmed);
  return trimmed !== "" && Number.isFinite(number) ? number : trimmed;
}

export function DecisionWorkspace() {
  const [tab, setTab] = useState<Tab>("risk");
  const [objectTypes, setObjectTypes] = useState<ObjectTypeSummary[]>([]);
  const [objectTypeId, setObjectTypeId] = useState("");
  const [rules, setRules] = useState<DecisionRule[]>([]);
  const [scorecards, setScorecards] = useState<DecisionScorecard[]>([]);
  const [evaluation, setEvaluation] = useState<DecisionEvaluation | null>(null);
  const [objectId, setObjectId] = useState("");
  const [explanation, setExplanation] = useState<DecisionExplanation | null>(null);
  const [timeline, setTimeline] = useState<ObjectSnapshot[]>([]);
  const [candidates, setCandidates] = useState<EntityCandidate[]>([]);
  // The whole job, not only its candidates: how much of the type it compared is on it.
  const [entityJob, setEntityJob] = useState<EntityJob | null>(null);
  const [scenario, setScenario] = useState<DecisionScenario | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const projectId = objectTypes.find((item) => item.id === objectTypeId)?.project_id || "default";

  const loadCatalog = useCallback(async (typeId: string, typeProjectId?: string) => {
    if (!typeId) return;
    const scopedProjectId = typeProjectId || objectTypes.find((item) => item.id === typeId)?.project_id || "default";
    const [nextRules, nextScorecards] = await Promise.all([listDecisionRules(scopedProjectId, typeId), listDecisionScorecards(scopedProjectId, typeId)]);
    setRules(nextRules); setScorecards(nextScorecards);
  }, [objectTypes]);
  const refresh = useCallback(async () => {
    setLoading(true); setError("");
    try {
      const types = await listObjectTypes();
      setObjectTypes(types);
      const nextId = types.some((item) => item.id === objectTypeId) ? objectTypeId : types[0]?.id || "";
      setObjectTypeId(nextId);
      await loadCatalog(nextId, types.find((item) => item.id === nextId)?.project_id);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Decision workspace could not load"); }
    finally { setLoading(false); }
  }, [loadCatalog, objectTypeId]);
  useEffect(() => { void refresh(); }, []);
  const act = async (label: string, task: () => Promise<void>) => {
    setBusy(label); setError(""); setNotice("");
    try { await task(); setNotice(label); } catch (cause) { setError(cause instanceof Error ? cause.message : `${label} failed`); }
    finally { setBusy(""); }
  };
  const selectType = (nextId: string) => void act("Ontology context loaded", async () => {
    setObjectTypeId(nextId); setEvaluation(null); setObjectId(""); setExplanation(null); setTimeline([]); setCandidates([]); setEntityJob(null); setScenario(null);
    await loadCatalog(nextId, objectTypes.find((item) => item.id === nextId)?.project_id);
  });
  const runEvaluation = () => void act("Risk evaluation completed", async () => {
    const result = await evaluateDecision(projectId, objectTypeId);
    // The findings arrive riskiest first, so this selects the riskiest object; it
    // selected the lowest id, because the findings arrived in id order.
    setEvaluation(result); setObjectId(result.findings[0]?.object_id || ""); setTab("risk");
  });
  const updateCandidate = async (id: string, accept: boolean) => {
    const changed = accept ? await acceptEntityCandidate(id) : await rejectEntityCandidate(id);
    setCandidates((items) => items.map((item) => item.id === id ? changed : item));
  };
  // From the server, over every object it scored. These were counted from the findings,
  // which were the first 250 objects by id, so a critical object at id 251 moved no
  // number here. The findings are now only the highest-risk ones kept.
  const highCount = evaluation?.high_risk_count ?? 0;
  const averageRisk = evaluation ? Math.round(evaluation.average_score) : 0;
  // Timeline snapshots carry the object's own properties, so they render by the
  // declared base type rather than stringified -- the same treatment the
  // Explorer and the Map give the same object.
  const specs = useMemo(
    () => propertySpecs(objectTypes.find((type) => type.id === objectTypeId)?.properties as Record<string, unknown> | undefined),
    [objectTypes, objectTypeId]
  );

  if (loading) return <LoadingState label="Loading decision intelligence..." />;
  return <Page title="Decision Intelligence" subtitle="Explainable risk, temporal evidence, entity resolution, scenarios, and governed agent plans">
    <div className="decision-topbar">
      <label><span>Ontology object type</span><select aria-label="Decision object type" value={objectTypeId} onChange={(event) => selectType(event.target.value)}>{objectTypes.map((item) => <option key={item.id} value={item.id}>{item.display_name || item.id}</option>)}</select></label>
      <label><span>Selected object</span><input aria-label="Decision object ID" value={objectId} onChange={(event) => setObjectId(event.target.value)} placeholder="Select a finding or enter an ID" /></label>
      <button onClick={() => void refresh()} disabled={!!busy}><RefreshCw size={15} />Refresh</button>
      <button onClick={() => void act("Decision defaults created", async () => { await bootstrapDecision(projectId, objectTypeId); await loadCatalog(objectTypeId, projectId); })} disabled={!objectTypeId || !!busy}><Sparkles size={15} />Bootstrap rules</button>
      <button className="primary" onClick={runEvaluation} disabled={!objectTypeId || !!busy}><Play size={15} />Evaluate risk</button>
    </div>
    <ErrorBanner message={error} />
    {notice ? <div className="inline-success" role="status">{notice}</div> : null}
    {/* Only when the server's ceiling cut the scope: a condition that is the cut itself. */}
    {evaluation && evaluation.object_count < evaluation.objects_in_scope ? <p className="table-truncated" role="note">Scored the first {evaluation.object_count.toLocaleString()} of {evaluation.objects_in_scope.toLocaleString()} active objects, by id. Every figure and the board below cover only those {evaluation.object_count.toLocaleString()}.</p> : null}
    <div className="decision-metrics"><Metric label="Objects evaluated" value={evaluation?.object_count || 0} /><Metric label="High-risk findings" value={highCount} /><Metric label="Average risk" value={averageRisk} /><Metric label="Active rules" value={rules.length} /><Metric label="Scorecards" value={scorecards.length} /></div>
    <Tabs className="decision-tabs" label="Decision intelligence views" items={TABS} value={tab} onChange={setTab} />
    {tab === "markets" && <Markets />}
    {tab === "risk" ? <RiskBoard evaluation={evaluation} rules={rules} scorecards={scorecards} onSelect={(id) => { setObjectId(id); setTab("explain"); }} /> : null}
    {tab === "explain" ? <ExplainPanel objectId={objectId} explanation={explanation} busy={busy} onExplain={() => void act("Explanation loaded", async () => setExplanation(await explainDecisionObject(objectTypeId, objectId)))} /> : null}
    {tab === "timeline" ? <TimelinePanel objectId={objectId} timeline={timeline} busy={busy} specs={specs} onLoad={() => void act("Timeline loaded", async () => setTimeline((await getObjectTimeline(objectTypeId, objectId)).timeline))} /> : null}
    {tab === "entity" ? <EntityPanel job={entityJob} candidates={candidates} busy={busy} onRun={(resolutionFields, threshold) => void act("Entity review queue generated", async () => { const job = await createEntityJob(projectId, objectTypeId, resolutionFields, threshold); setEntityJob(job); setCandidates(job.candidates || []); })} onAccept={(id) => void act("Candidate accepted", () => updateCandidate(id, true))} onReject={(id) => void act("Candidate rejected", () => updateCandidate(id, false))} /> : null}
    {tab === "scenario" ? <ScenarioPanel objectId={objectId} scenario={scenario} busy={busy} onRun={(property, value) => void act("Scenario completed", async () => setScenario(await createDecisionScenario({ project_id: projectId, display_name: `Impact scenario for ${objectId}`, seed_object_ids: [objectId], overrides: { [objectId]: { [property]: parsedValue(value) } } })))} /> : null}
    {tab === "agent" ? <div className="decision-agent-wrap"><AgentRuntimePanel /></div> : null}
  </Page>;
}

function RiskBoard({ evaluation, rules, scorecards, onSelect }: { evaluation: DecisionEvaluation | null; rules: DecisionRule[]; scorecards: DecisionScorecard[]; onSelect: (id: string) => void }) {
  const sorted = useMemo(() => [...(evaluation?.findings || [])].sort((a, b) => b.risk.score - a.risk.score), [evaluation]);
  return <div className="decision-risk-layout"><Panel title="Risk Board" action={<ShieldAlert size={17} />}>{evaluation && evaluation.findings.length < evaluation.object_count ? <p className="table-truncated" role="note">Showing the {evaluation.findings.length.toLocaleString()} highest-risk of {evaluation.object_count.toLocaleString()} evaluated objects; none of the other {(evaluation.object_count - evaluation.findings.length).toLocaleString()} scores above {evaluation.unlisted_max_score ?? 0}.</p> : null}<div className="decision-risk-grid">{sorted.map((finding) => <button key={finding.object_id} onClick={() => onSelect(finding.object_id)}><header><strong>{String(finding.object.properties.name || finding.object.properties.title || finding.object_id)}</strong><StatusBadge value={finding.risk.band} intent={intentOf(RISK_BAND, finding.risk.band)} /></header><span>{finding.object_id}</span><div className="decision-score"><b>{finding.risk.score}</b><span>risk score</span></div><p>{finding.risk.explanation}</p><footer>{finding.risk.drivers.slice(0, 3).map((driver, index) => <span key={index}>{driver.feature || driver.rule_id || "driver"}</span>)}</footer></button>)}</div>{!sorted.length ? <EmptyState title="No evaluated objects" description="Bootstrap decision rules, then evaluate the selected ontology type." /> : null}</Panel><aside><Panel title="Active Rules"><div className="decision-definition-list">{rules.map((rule) => <article key={rule.id}><span><strong>{rule.display_name}</strong><small>{String(rule.expression.field || "linked condition")} {String(rule.expression.op || "")}</small></span><StatusBadge value={rule.severity} intent={intentOf(SEVERITY, rule.severity)} /></article>)}</div>{!rules.length ? <EmptyState inline>No rules configured.</EmptyState> : null}</Panel><Panel title="Risk Scorecards"><div className="decision-definition-list">{scorecards.map((scorecard) => <article key={scorecard.id}><span><strong>{scorecard.display_name}</strong><small>{scorecard.features.length} weighted drivers</small></span><StatusBadge value={scorecard.active ? "active" : "disabled"} intent={scorecard.active ? "success" : "neutral"} /></article>)}</div>{!scorecards.length ? <EmptyState inline>No scorecards configured.</EmptyState> : null}</Panel></aside></div>;
}

// "clear" only when the latest entity-resolution job compared this object with every other and
// left no pending candidate. A job compares every pair among the first N objects by id and pairs
// the rest only where they share an exact value, so an object past the scan that shares none reads
// "no exact-match candidate" -- unless the job left a crowded value unpaired, when nothing narrower
// than "not compared" is true. An object made after the job was not read at all.
function duplicateStatus(explanation: DecisionExplanation | null): string {
  if (!explanation) return "not loaded";
  const warnings = explanation.duplicate_warning_count ?? explanation.duplicate_warnings.length;
  if (warnings) return `${warnings.toLocaleString()} warnings`;
  const coverage = explanation.duplicate_coverage;
  if (coverage?.compared) return "clear";
  if (coverage?.exact_checked && !coverage.exact_values_skipped) return "no exact-match candidate";
  return "not compared";
}
// The badge's intent follows its text: warnings warn, "clear" is the one all-clear, the rest say nothing.
function duplicateIntent(status: string): Intent { return status === "clear" ? "success" : status.endsWith(" warnings") ? "warning" : "neutral"; }

function ExplainPanel({ objectId, explanation, busy, onExplain }: { objectId: string; explanation: DecisionExplanation | null; busy: string; onExplain: () => void }) {
  const rows: TableRow[] = (explanation?.risk.drivers || []).map((driver) => ({ driver: driver.feature || driver.rule_id || "rule", reason: driver.reason || "Matched decision condition", weight: driver.weight || 0, contribution: driver.contribution || driver.weight || 0 }));
  return <div className="decision-evidence-layout"><Panel title="Object Explanation" action={<button className="primary" disabled={!objectId || !!busy} onClick={onExplain}><Search size={14} />Explain selected object</button>}>{explanation ? <><div className="decision-explain-heading"><div><strong>{String(explanation.object.properties.name || explanation.object.id)}</strong><span>{explanation.object.id}</span></div><div className="decision-score"><b>{explanation.risk.score}</b><StatusBadge value={explanation.risk.band} intent={intentOf(RISK_BAND, explanation.risk.band)} /></div></div><p className="decision-narrative">{explanation.explanation || explanation.risk.explanation}</p><DataTable rows={rows} empty="No active risk drivers" /></> : <EmptyState title="Choose an object to explain" description="Select a finding from the Risk Board or enter an object ID above." />}</Panel><Panel title="Recommended Actions">{explanation?.recommended_actions?.length ? <ol className="decision-action-list">{explanation.recommended_actions.map((action) => <li key={action}><Check size={14} />{action.replace(/_/g, " ")}</li>)}</ol> : <EmptyState inline>No recommendation loaded.</EmptyState>}<h3>Temporal context</h3>{explanation ? <KeyValueGrid data={explanation.temporal_summary} /> : <EmptyState inline>Explain an object to load temporal evidence.</EmptyState>}<h3>Duplicate warnings</h3><StatusBadge value={duplicateStatus(explanation)} intent={duplicateIntent(duplicateStatus(explanation))} /></Panel></div>;
}

function TimelinePanel({ objectId, timeline, busy, specs, onLoad }: { objectId: string; timeline: ObjectSnapshot[]; busy: string; specs: Record<string, PropertySpec>; onLoad: () => void }) {
  return <Panel title="Object Activity Timeline" action={<button className="primary" disabled={!objectId || !!busy} onClick={onLoad}><Activity size={14} />Load timeline</button>}><div className="decision-timeline">{timeline.map((item) => <article key={item.id}><span className="decision-timeline-marker">{item.seq}</span><div><header><strong>{item.event_type.replace(/_/g, " ")}</strong><time>{new Date(item.created_at * 1000).toLocaleString()}</time></header><p>{item.actor} via {item.source_type || "platform"}{item.source_id ? ` · ${item.source_id}` : ""}</p><KeyValueGrid data={item.properties} specs={specs} /></div></article>)}</div>{!timeline.length ? <EmptyState title="No timeline loaded" description="Load append-only object snapshots for the selected object." /> : null}</Panel>;
}

function EntityPanel({ job, candidates, busy, onRun, onAccept, onReject }: { job: EntityJob | null; candidates: EntityCandidate[]; busy: string; onRun: (fields: string[], threshold: number) => void; onAccept: (id: string) => void; onReject: (id: string) => void }) {
  const [fieldText, setFieldText] = useState("name, serial_number"); const [threshold, setThreshold] = useState(70);
  // The job compared every pair among the first `scanned` objects by id. When that is not
  // every object, the queue says so, and so does an empty queue: "No candidates" claimed
  // the whole type.
  const scanned = job?.objects_scanned ?? null; const inScope = job?.objects_in_scope ?? null;
  const partial = scanned !== null && inScope !== null && scanned < inScope;
  // The exact pass pairs every object the type held on a shared value of a matching field, so the
  // objects past the scan were compared where they share one. A job from before the pass has none.
  const exact = job?.exact_objects ?? null; const skipped = job?.exact_values_skipped ?? 0; const ceiling = job?.exact_group_ceiling ?? 0;
  const fieldNames = (job?.fields || []).join(" or "); const rest = (inScope ?? 0) - (scanned ?? 0);
  const crowded = skipped ? ` ${skipped.toLocaleString()} shared ${skipped === 1 ? `value held by more than ${ceiling.toLocaleString()} objects was` : `values, each held by more than ${ceiling.toLocaleString()} objects, were`} not paired.` : "";
  const emptyTitle = exact === null ? `No candidates among the first ${(scanned ?? 0).toLocaleString()} objects`
    : `No candidates among the first ${(scanned ?? 0).toLocaleString()} objects, or from an exact ${fieldNames} match across all ${exact.toLocaleString()}`;
  return <div className="decision-evidence-layout"><Panel title="Resolution Settings"><label className="stacked-field"><span>Matching fields</span><input aria-label="Entity resolution fields" value={fieldText} onChange={(event) => setFieldText(event.target.value)} /></label><label className="stacked-field"><span>Minimum confidence: {threshold}%</span><input aria-label="Entity resolution threshold" type="range" min="40" max="100" value={threshold} onChange={(event) => setThreshold(Number(event.target.value))} /></label><button className="primary" disabled={!!busy || !splitFields(fieldText).length} onClick={() => onRun(splitFields(fieldText), threshold)}><GitCompareArrows size={15} />Find duplicates</button></Panel><Panel title="Candidate Review Queue">{partial ? <p className="table-truncated" role="note">{exact === null ? <>Compared the first {(scanned ?? 0).toLocaleString()} of {(inScope ?? 0).toLocaleString()} objects, by id. Pairs involving the other {rest.toLocaleString()} were not compared.</> : <>Compared every pair among the first {(scanned ?? 0).toLocaleString()} of {(inScope ?? 0).toLocaleString()} objects, by id, and paired all {exact.toLocaleString()} on an exact {fieldNames}, ignoring case and punctuation. Pairs involving the other {rest.toLocaleString()} were compared only where they share such a value.{crowded}</>}</p> : null}<div className="decision-candidate-list">{candidates.map((candidate) => <article key={candidate.id}><header><span><strong>{candidate.object_ids.join(" + ")}</strong><small>{candidate.reasons.length} matching signals</small></span><StatusBadge value={`${candidate.score}%`} intent="neutral" /></header><div className="button-row"><button disabled={candidate.status !== "PENDING" || !!busy} onClick={() => onAccept(candidate.id)}><Check size={14} />Accept merge</button><button disabled={candidate.status !== "PENDING" || !!busy} onClick={() => onReject(candidate.id)}><X size={14} />Reject</button><StatusBadge value={candidate.status} intent={candidate.status === "REJECTED" ? "neutral" : intentOf(APPROVAL, candidate.status)} /></div></article>)}</div>{!candidates.length ? <EmptyState title={partial ? emptyTitle : "No candidates"} description="Choose matching fields and generate a deterministic review queue." /> : null}</Panel></div>;
}

function ScenarioPanel({ objectId, scenario, busy, onRun }: { objectId: string; scenario: DecisionScenario | null; busy: string; onRun: (property: string, value: string) => void }) {
  const [property, setProperty] = useState("status"); const [value, setValue] = useState("DEGRADED");
  const rows: TableRow[] = scenario?.impact.changed_object_ids.map((id) => ({ object_id: id, changed_properties: Object.keys(scenario.impact.by_object[id]?.properties || {}).join(", "), outcome: "changed" })) || [];
  return <div className="decision-evidence-layout"><Panel title="Scenario Inputs"><label className="stacked-field"><span>Seed object</span><input value={objectId} readOnly aria-label="Scenario seed object" /></label><div className="form-grid"><label><span>Override property</span><input aria-label="Scenario override property" value={property} onChange={(event) => setProperty(event.target.value)} /></label><label><span>Override value</span><input aria-label="Scenario override value" value={value} onChange={(event) => setValue(event.target.value)} /></label></div><button className="primary" disabled={!objectId || !property.trim() || !!busy} onClick={() => onRun(property.trim(), value)}><Play size={15} />Run impact scenario</button></Panel><Panel title="Before / After Impact" action={scenario ? <StatusBadge value={`${scenario.impact.changed_object_count} changed`} intent="neutral" /> : null}>{scenario ? <><DataTable rows={rows} empty="Scenario produced no object changes" /><div className="decision-scenario-counts"><Metric label="Seed objects" value={scenario.seed_object_ids.length} /><Metric label="Changed objects" value={scenario.impact.changed_object_count} /></div></> : <EmptyState title="No scenario run" description="Override one property to compare deterministic before-and-after impact." />}</Panel></div>;
}
