import { lazy, Suspense, useEffect, useLayoutEffect, useMemo, useRef, useState, type ComponentType } from "react";
import { Check, PlayCircle, Search, XCircle } from "lucide-react";
import { api, postJson } from "./api";
import {
  bootstrapProjectDemo,
  getCommandCenterState,
  getImportsState,
  getProjectReadiness,
  getValidationState,
  resetProjectDemo
} from "./api/workspaceState";
import {
  DataTable,
  DeveloperEvidence,
  EmptyState,
  ErrorBanner,
  EvidenceList,
  KeyValueGrid,
  LoadingState,
  Metric,
  Panel,
  SectionCards,
  StatusBadge,
  WarningList
} from "./components/data/DataDisplay";
import { APPROVAL, intentOf, JOB_STATUS, READINESS, RISK_BAND, STEP_STATUS } from "./components/data/intents";
import { Dialog } from "./components/layout/Dialog";
import { ScreenBoundary } from "./components/layout/ScreenBoundary";
import { keepCollapsed, readCollapsed, Sidebar } from "./components/shell/Sidebar";
import { OfflineBanner } from "./components/shell/Status";
import { Walkthrough, WALKTHROUGH_BESIDE_BAR, WALKTHROUGH_DOCKED, WALKTHROUGH_ID } from "./components/shell/Walkthrough";
import { Page } from "./components/workbench/Workbench";
import { useAsyncState } from "./hooks/useAsyncState";
import { asRows, asString, classNames } from "./utils/format";
import { currentWorkspaceView, follow, hrefFor, navigate, navigateHref, resourceParamsOf, useRouteParams } from "./utils/navigation";
import { recordApp } from "./lib/recents";
import { useMediaQuery } from "./lib/media";
import { noteWorkflowChanged, useWorkflowGeneration } from "./lib/workflow";
import { PALETTE_HOTKEY, QUICKSEARCH_HOTKEY } from "./lib/hotkeys";
import { APP_ICONS, APPS, appsMatching, categoryLabel, SHELL_VIEWS, type AppEntry } from "./lib/apps";
import { getAuthSession, type AuthSession } from "./api/authApi";
import { getJob } from "./api/jobApi";
import { FileSourcesPanel } from "./workspaces/FileSourcesPanel";
import {
  createConnectionSource,
  getConnectionSource,
  getConnectorAdapters,
  listConnectorCredentials,
  listConnectorFetchAttempts,
  previewLiveConnector,
  rotateConnectorCredential
} from "./api/connectorApi";
import type {
  ConnectionSource,
  ConnectorCredentialMetadata,
  ConnectorFetchAttempt,
  ApprovalRequest,
  AssetReliabilityTriageResult,
  CommandCenterSummary,
  CommandCenterUiState,
  GovernedActionEvidence,
  ImportsUiState,
  IndustrialWorkflowState,
  JsonObject,
  JsonValue,
  PlatformJob,
  ProjectReadiness,
  TableRow,
  ValidationUiState,
  WorkflowState
} from "./types";

const CORE_VIEWS = new Set([...APPS, ...SHELL_VIEWS].map((entry) => entry.id));
const OntologyManager = lazy(() => import("./workspaces/OntologyManager").then((module) => ({ default: module.OntologyManager })));
const PipelineBuilder = lazy(() => import("./workspaces/PipelineBuilder").then((module) => ({ default: module.PipelineBuilder })));
const ObjectExplorer = lazy(() => import("./workspaces/ObjectExplorer").then((module) => ({ default: module.ObjectExplorer })));
const MapWorkspace = lazy(() => import("./workspaces/MapWorkspace").then((module) => ({ default: module.MapWorkspace })));
const ModelOps = lazy(() => import("./workspaces/ModelOps").then((module) => ({ default: module.ModelOps })));
const DecisionWorkspace = lazy(() => import("./workspaces/DecisionWorkspace").then((module) => ({ default: module.DecisionWorkspace })));
const OpsWorkspace = lazy(() => import("./workspaces/OpsWorkspace").then((module) => ({ default: module.OpsWorkspace })));
const ControlPanel = lazy(() => import("./workspaces/ControlPanel").then((module) => ({ default: module.ControlPanel })));
const Security = lazy(() => import("./workspaces/Security").then((module) => ({ default: module.Security })));
const Automate = lazy(() => import("./workspaces/Automate").then((module) => ({ default: module.Automate })));
const DataMedia = lazy(() => import("./workspaces/DataMedia").then((module) => ({ default: module.DataMedia })));
const Vertex = lazy(() => import("./workspaces/Vertex").then((module) => ({ default: module.Vertex })));
const Fusion = lazy(() => import("./workspaces/Fusion").then((module) => ({ default: module.Fusion })));
const Analytics = lazy(() => import("./workspaces/Analytics").then((module) => ({ default: module.Analytics })));
const Delivery = lazy(() => import("./workspaces/Delivery").then((module) => ({ default: module.Delivery })));
const PlatformGraphWorkspace = lazy(() => import("./workspaces/PlatformGraph").then((module) => ({ default: module.PlatformGraphWorkspace })));
const VisualBuilder = lazy(() => import("./workspaces/VisualBuilder").then((module) => ({ default: module.VisualBuilder })));
// Quicksearch's body loads when it is first opened (GOAL_HOME H2). A chunk that will not load
// says so inside the dialog, where a Try again could not help, rather than taking the shell down.
const Quicksearch = lazy<ComponentType<{ onClose: () => void }>>(() => import("./components/shell/Quicksearch").then(
  (module) => ({ default: module.Quicksearch }),
  (error: unknown) => ({
    default: () => (
      <p className="quicksearch-failure" role="alert">
        Search could not load ({error instanceof Error ? error.message : String(error)}). Reload the page to try again.
      </p>
    ),
  })));
// The Applications launcher (GOAL_HOME H6) loads when first opened, as Quicksearch does; a chunk
// that will not load says so inside the dialog.
const Launcher = lazy<ComponentType<{ onClose: () => void }>>(() => import("./components/shell/Launcher").then(
  (module) => ({ default: module.Launcher }),
  (error: unknown) => ({
    default: () => (
      <p className="launcher-failure" role="alert">
        Applications could not load ({error instanceof Error ? error.message : String(error)}). Reload the page to try again.
      </p>
    ),
  })));
// AIP Assist (GOAL_HOME H15) loads when first opened, as Quicksearch does; a chunk that will not load says
// so inside the dialog.
const Assist = lazy<ComponentType<{ onClose: () => void }>>(() => import("./components/shell/Assist").then(
  (module) => ({ default: module.Assist }),
  (error: unknown) => ({
    default: () => (
      <p className="assist-failure" role="alert">
        AIP Assist could not load ({error instanceof Error ? error.message : String(error)}). Reload the page to try again.
      </p>
    ),
  })));
// The search page (GOAL_HOME H3) loads when opened, with Quicksearch's chunk, whose helpers it shares.
const SearchPage = lazy(() => import("./workspaces/Search").then((module) => ({ default: module.SearchPage })));
// Home (GOAL_HOME H4), where /workspace arrives (decision Z), loads when opened.
const Home = lazy(() => import("./workspaces/Home").then((module) => ({ default: module.Home })));
type Overlay = "palette" | "quicksearch" | "launcher" | "assist";
const MODAL = '[role="dialog"][aria-modal="true"]';
// A live dnd-kit drag marks what it holds; keys typed into a dialog would still drive it.
const DRAGGING = '[aria-roledescription][aria-pressed="true"]';
const blocked = () => Boolean(document.querySelector(MODAL) || document.querySelector(DRAGGING));


const ENDPOINT_INVENTORY: TableRow[] = [
  {
    route: "/workspace/command-center",
    ui_state: "/ui-state/command-center",
    primary_actions: "/project/demo/bootstrap, /scenarios/asset-reliability/run-triage",
    evidence: "/scenarios/asset-reliability/report, /project/readiness"
  },
  {
    route: "/workspace/imports",
    ui_state: "/ui-state/imports",
    primary_actions: "/imports/csv, /imports/jobs/{id}/apply-transforms, /connections/sources/{id}/preview, /streams/{id}/replay",
    evidence: "/imports/jobs, /imports/templates"
  },
  {
    route: "/workspace/ontology",
    ui_state: "/ui-state/ontology",
    primary_actions: "/ontology-generator/drafts, /ontology-generator/drafts/{id}/apply, /ontology/object-types/{id}/properties",
    evidence: "/ui-state/ontology/object-types/{id}/walkthrough"
  },
  {
    route: "/workspace/pipeline",
    ui_state: "/ui-state/pipeline",
    primary_actions: "/pipeline-builder/graphs/{id}/nodes, /pipeline-builder/graphs/{id}/layout, /pipeline-builder/graphs/{id}/deliver",
    evidence: "/ui-state/pipeline/{id}/canvas, /ui-state/pipeline/{id}/outputs"
  },
  {
    route: "/workspace/object-explorer",
    ui_state: "/object-explorer/query, /object-explorer/explorations",
    primary_actions: "/objects/{type}/{id}/profile, /decision/evaluate, /actions/execute",
    evidence: "/object-explorer/histogram, /object-sets/search-around"
  },
  {
    route: "/workspace/map",
    ui_state: "/gis/map-layers, /gis/map-layers/{id}/features",
    primary_actions: "/gis/feature-collection, /gis/mgrs/encode, /gis/mgrs/decode, /gis/geofence/evaluate",
    evidence: "/gis/spatial-query, /gis/ops/buffer"
  },
  {
    route: "/workspace/models",
    ui_state: "/modelops/summary, /modeling/objectives, /modelops/monitors",
    primary_actions: "/modeling/objectives/{id}/train, /modeling/deployments, /modelops/monitors/{id}/run",
    evidence: "/modeling/submissions/{id}/release-eligibility, /modelops/deployments/{id}/prediction-logs"
  },
  {
    route: "/workspace/decision",
    ui_state: "/decision/rules, /decision/scorecards, /decision/evaluate",
    primary_actions: "/decision/objects/{type}/{id}/explain, /entity-resolution/jobs, /decision/scenarios",
    evidence: "/temporal/objects/{type}/{id}/timeline, /aip/agents/{id}/runs"
  },
  {
    route: "/workspace/ops",
    ui_state: "/ops/summary, /ops/events, /ops/alerts, /reliability/summary",
    primary_actions: "/ops/alerts/evaluate, /ops/incidents, /ops/runbooks/{id}/execute",
    evidence: "/ops/inbox, /ops/incidents/{id}, /reliability/data-contracts/{id}/runs"
  },
  {
    route: "/workspace/graph",
    ui_state: "/graph/overview",
    primary_actions: "search/filter/select local graph nodes",
    evidence: "/graph/overview"
  },
  {
    route: "/workspace/validation",
    ui_state: "/ui-state/validation",
    primary_actions: "/project/validate, /project/readiness",
    evidence: "/system/migrations, /system/schema-health, docs conformance matrix"
  }
];

interface ImportJob extends TableRow {
  id?: string;
  status?: string;
  target_dataset_id?: string;
  validation?: JsonObject;
  /** `_job_dict` returns validation errors here; `validation.errors` is a legacy shape. */
  validation_errors?: JsonValue[];
  transformed_records?: TableRow[];
  /** The server's inferred schema, including `transform_summary` after transforms. */
  schema?: JsonObject;
}

/**
 * `POST /imports/jobs/{id}/generate-ontology-draft` returns the promoted job, the
 * dataset it wrote, and the generator draft. The whole response used to be typed and
 * stored as an ImportJob, which lost the job id and hid the draft.
 */
interface GeneratedDraftResult extends TableRow {
  status?: string;
  job?: ImportJob;
  dataset?: TableRow;
  draft?: TableRow;
}

interface ImportJobsResponse {
  jobs?: ImportJob[];
  count?: number;
  total?: number;
}

interface DataAssetsResponseItem extends TableRow {
  id: string;
  display_name?: string;
}

export function App() {
  const [, setLocationVersion] = useState(0);
  useEffect(() => {
    const handleNavigation = () => setLocationVersion((version) => version + 1);
    window.addEventListener("popstate", handleNavigation);
    return () => window.removeEventListener("popstate", handleNavigation);
  }, []);
  const view = currentWorkspaceView(CORE_VIEWS);
  const authSession = useAsyncState<AuthSession>(getAuthSession, []);
  // One overlay at a time, and none over another dialog (the Account menu's Keyboard shortcuts) or a
  // live drag: two modals would each take Escape and Tab, so one Escape closed both and Tab could not
  // leave either.
  const [overlay, setOverlay] = useState<Overlay | null>(null);
  // The walkthrough (GOAL_HOME H12): closed on every load, never in the URL (decision EV). Below the
  // dock it covers the app, which goes inert while it is open; at 1100 and below the bar goes too.
  const [walkthrough, setWalkthrough] = useState(false);
  const docked = useMediaQuery(WALKTHROUGH_DOCKED);
  const narrow = !useMediaQuery(WALKTHROUGH_BESIDE_BAR);
  // The sidebar collapsed to its rail (GOAL_HOME H14): this browser's choice, read before the first
  // paint (decision FX). It acts from 1101 up, where the sidebar stands beside the app.
  const [collapsed, setCollapsed] = useState(readCollapsed);
  const toggleCollapsed = () => { keepCollapsed(!collapsed); setCollapsed(!collapsed); };
  // Focus goes back once the commit that closes the panel has lifted the inert it set.
  const focusAfterClose = useRef<HTMLElement | null>(null);
  useLayoutEffect(() => {
    if (walkthrough || !focusAfterClose.current) return;
    focusAfterClose.current.focus({ preventScroll: true });
    focusAfterClose.current = null;
  }, [walkthrough]);
  const closeWalkthrough = (focusTo: HTMLElement | null) => { focusAfterClose.current = focusTo; setWalkthrough(false); };
  // A width that turns the panel from beside the app to over it (or over the bar too) makes inert
  // what holds focus: the panel takes it, rather than the page.
  useLayoutEffect(() => {
    const active = document.activeElement;
    if (walkthrough && (!active || active === document.body || active.closest("[inert]"))) document.getElementById(WALKTHROUGH_ID)?.focus({ preventScroll: true });
  }, [walkthrough, docked, narrow]);
  // Get started opens it, or brings focus to it when it is already open; the row toggles it.
  const openWalkthrough = () => { if (walkthrough) document.getElementById(WALKTHROUGH_ID)?.focus(); else setWalkthrough(true); };
  const toggleWalkthrough = () => setWalkthrough((open) => !open);
  const openOverlay = (which: Overlay) =>
    setOverlay((open) => open ?? (blocked() ? null : which));
  const closeOverlay = () => setOverlay(null);
  // An app is a recent when its view opens naming no resource; a resource the URL names is
  // its screen's to record, once resolved (GOAL_HOME H5).
  const routeParams = useRouteParams(view);
  const namesResource = resourceParamsOf(view).some((param) => routeParams[param]);
  useEffect(() => {
    if (!namesResource) recordApp(view);
  }, [view, namesResource]);
  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      const which = QUICKSEARCH_HOTKEY.matches(event) ? "quicksearch" : PALETTE_HOTKEY.matches(event) ? "palette" : null;
      if (!which) return;
      // Always: Ctrl+J is the browser's Downloads, and Ctrl+K its search bar.
      event.preventDefault();
      setOverlay((open) => open ?? (blocked() ? null : which));
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, []);
  // The tab says which app this is (GOAL_HOME H16): the registry's label, so a renamed app
  // renames its tab, and a person with six tabs open can tell them apart.
  const viewLabel = [...APPS, ...SHELL_VIEWS].find((entry) => entry.id === view)?.label;
  useEffect(() => {
    document.title = viewLabel ? `${viewLabel} · Ontology AIP` : "Ontology AIP";
  }, [viewLabel]);

  return (
    <div className={classNames("app-shell", walkthrough && "walkthrough-open", collapsed && "sidebar-collapsed")}>
      <Sidebar view={view} session={authSession} onSearch={() => openOverlay("quicksearch")} onApplications={() => openOverlay("launcher")}
               walkthroughOpen={walkthrough} onWalkthrough={toggleWalkthrough} inert={walkthrough && narrow}
               onAssist={() => openOverlay("assist")}
               collapsed={collapsed} wide={!narrow} onCollapse={toggleCollapsed} />
      {walkthrough ? <Walkthrough docked={docked} onClose={closeWalkthrough} /> : null}
      <main className="workspace" inert={walkthrough && !docked}>
        <OfflineBanner />
        <ScreenBoundary key={view} resetKey={window.location.search} screen={viewLabel || view}>
        <Suspense fallback={<LoadingState label="Loading visual workspace..." />}>
          {view === "command-center" && <CommandCenter />}
          {view === "imports" && <DataOnboarding />}
          {view === "ontology" && <OntologyManager />}
          {view === "pipeline" && <PipelineBuilder />}
          {view === "object-explorer" && <ObjectExplorer />}
          {view === "map" && <MapWorkspace />}
          {view === "models" && <ModelOps />}
          {view === "decision" && <DecisionWorkspace />}
          {view === "ops" && <OpsWorkspace />}
          {view === "workshop" && <VisualBuilder artifactType="workshop" title="Workshop" subtitle="Compose responsive operational applications from governed data and actions." />}
          {view === "aip" && <VisualBuilder artifactType="aip_logic" title="AIP Logic" subtitle="Build typed, governed decision flows with visible tools and approval gates." />}
          {view === "investigations" && <VisualBuilder artifactType="investigation_graph" title="Investigations" subtitle="Organize entities, evidence, hypotheses, findings, and reports." />}
          {view === "entity-resolution" && <VisualBuilder artifactType="entity_resolution" title="Entity Resolution" subtitle="Review candidate matches and stage merge or split decisions." />}
          {view === "graph" && <PlatformGraphWorkspace />}
          {view === "validation" && <ValidationWorkspace />}
          {view === "data-media" && <DataMedia />}
          {view === "automate" && <Automate />}
          {view === "security" && <Security />}
          {view === "control-panel" && <ControlPanel />}
          {view === "vertex" && <Vertex />}
          {view === "fusion" && <Fusion />}
          {view === "analytics" && <Analytics />}
          {view === "delivery" && <Delivery />}
          {view === "search" && <SearchPage />}
          {view === "home" && <Home session={authSession} onSearch={() => openOverlay("quicksearch")} walkthroughOpen={walkthrough} onWalkthrough={openWalkthrough} />}
        </Suspense>
        </ScreenBoundary>
      </main>
      {overlay === "palette" ? <CommandPalette onClose={closeOverlay} onOpen={(item) => { navigate(item); closeOverlay(); }} /> : null}
      {overlay === "quicksearch" ? (
        <Dialog className="quicksearch" backdropClassName="quicksearch-backdrop" label="Quicksearch" onClose={closeOverlay}>
          <ScreenBoundary screen="Quicksearch">
            <Suspense fallback={<p className="quicksearch-loading">Loading search...</p>}>
              <Quicksearch onClose={closeOverlay} />
            </Suspense>
          </ScreenBoundary>
        </Dialog>
      ) : null}
      {overlay === "launcher" ? (
        <Dialog className="launcher" label="Applications" onClose={closeOverlay}>
          <ScreenBoundary screen="Applications">
            <Suspense fallback={<p className="launcher-loading">Loading applications...</p>}>
              <Launcher onClose={closeOverlay} />
            </Suspense>
          </ScreenBoundary>
        </Dialog>
      ) : null}
      {overlay === "assist" ? (
        <Dialog className="assist" label="AIP Assist" onClose={closeOverlay}>
          <ScreenBoundary screen="AIP Assist">
            <Suspense fallback={<p className="assist-loading">Loading AIP Assist...</p>}>
              <Assist onClose={closeOverlay} />
            </Suspense>
          </ScreenBoundary>
        </Dialog>
      ) : null}
    </div>
  );
}

// Each app with its registry icon and category (GOAL_HOME H6a); a category's name finds
// its apps, so "governance" lists Security & Governance and Control Panel.
function PaletteEntry({ app, onOpen }: { app: AppEntry; onOpen: (view: string) => void }) {
  // An icon the map lacks draws nothing rather than taking the palette down; the registry
  // test and home.spec.ts both name it.
  const Icon = APP_ICONS[app.icon] as (typeof APP_ICONS)[string] | undefined;
  return (
    <button onClick={() => onOpen(app.id)}>
      {Icon ? <Icon size={16} aria-hidden="true" /> : <span aria-hidden="true" />}
      <span><strong>{app.label}</strong><small>{categoryLabel(app)} · {app.description}</small></span>
    </button>
  );
}

function CommandPalette({ onClose, onOpen }: { onClose: () => void; onOpen: (view: string) => void }) {
  const [query, setQuery] = useState("");
  const filtered = useMemo(() => appsMatching(query), [query]);
  return (
    <Dialog className="command-palette" backdropClassName="command-palette-backdrop" label="Search workspaces" onClose={onClose}>
        <label><Search size={18} /><input autoFocus value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Find a workspace or capability" /></label>
        <div>{filtered.map((app) => <PaletteEntry key={app.id} app={app} onOpen={onOpen} />)}</div>
        {!filtered.length ? <p>No matching workspaces.</p> : null}
    </Dialog>
  );
}

// GOAL_HOME A10: every open approval is in Operational Control's Approvals tab, opened in this page.
const APPROVALS_HREF = hrefFor("ops", { tab: "approvals" });

function CommandCenter() {
  const [refreshKey, setRefreshKey] = useState(0);
  // A change made elsewhere on this page (the walkthrough, Ops' Approvals) asks again here, and drops
  // the approval and action this screen last touched, so the panel shows the server's (GOAL_HOME H12).
  // A change made here notes itself seen, so this screen asks once.
  const generation = useWorkflowGeneration();
  const seenWorkflow = useRef(generation);
  useEffect(() => {
    if (generation === seenWorkflow.current) return;
    seenWorkflow.current = generation;
    setActiveApproval(null);
    setActionResult(null);
    setRefreshKey((key) => key + 1);
  }, [generation]);
  const changed = () => { seenWorkflow.current = noteWorkflowChanged(); setRefreshKey((key) => key + 1); };
  const [lastRun, setLastRun] = useState<JsonObject | null>(null);
  const [activeApproval, setActiveApproval] = useState<ApprovalRequest | null>(null);
  const [actionResult, setActionResult] = useState<GovernedActionEvidence | null>(null);
  const [approvalReason, setApprovalReason] = useState("Operational evidence reviewed; escalation is authorized.");
  const [governanceBusy, setGovernanceBusy] = useState(false);
  const [governanceError, setGovernanceError] = useState<string | null>(null);
  const [governanceMessage, setGovernanceMessage] = useState<string | null>(null);
  const [industrialSource, setIndustrialSource] = useState({
    projectId: "default", assetId: "", idField: "id", nameField: "name", statusField: "status",
    criticalityField: "criticality", riskField: "predicted_failure_probability", latitudeField: "latitude", longitudeField: "longitude",
    executionMode: "synchronous" as "synchronous" | "background"
  });
  const [industrialResult, setIndustrialResult] = useState<JsonObject | null>(null);
  const [industrialJob, setIndustrialJob] = useState<PlatformJob | null>(null);
  const [industrialWorkflow, setIndustrialWorkflow] = useState<IndustrialWorkflowState | null>(null);
  const [evaluatorBundle, setEvaluatorBundle] = useState<JsonObject | null>(null);
  const [evaluatorEvidence, setEvaluatorEvidence] = useState({
    teamId: "", organizationId: "", deploymentId: "", evaluatorAlias: "",
    externalTeamConfirmation: false, ownDataConfirmation: false
  });
  const ui = useAsyncState<CommandCenterUiState>(getCommandCenterState, [refreshKey]);
  const workflow = ui.value?.workflow || null;
  const summary: CommandCenterSummary = workflow?.summary || {};
  const kpis = summary.kpis || {};
  const openApprovals = Number(kpis.open_approvals ?? 0);
  const highRisk = summary.high_risk_assets || [];
  const evaluatorSummary = ui.value?.evaluator_summary || {};
  const readyToRun = summary.latest_approval?.status === "APPROVED" && !summary.latest_approval.consumed_at ? summary.latest_approval : null;
  const approval = activeApproval || industrialWorkflow?.summary.latest_approval || readyToRun || summary.approvals?.[0] || summary.latest_approval || null;
  const latestAction = actionResult || industrialWorkflow?.summary.latest_action || summary.latest_action || null;
  const actionMatchesApproval = Boolean(approval?.id && latestAction?.approval_request_id === approval.id);
  const activeWorkflow = industrialWorkflow || workflow;

  async function refreshIndustrialWorkflow(projectId = industrialSource.projectId) {
    const state = await api<IndustrialWorkflowState>(`/api/v1/industrial/workflows/asset-reliability/workflow-state?project_id=${encodeURIComponent(projectId)}`);
    if (state.status !== "NOT_CONFIGURED") setIndustrialWorkflow(state);
    if (state.summary.latest_execution_job) setIndustrialJob(state.summary.latest_execution_job);
    if (state.summary.latest_approval) setActiveApproval(state.summary.latest_approval);
    return state;
  }

  useEffect(() => {
    void refreshIndustrialWorkflow(industrialSource.projectId).catch(() => undefined);
  }, []);

  useEffect(() => {
    if (!industrialJob?.id || !["BLOCKED", "QUEUED", "RUNNING"].includes(industrialJob.status)) return;
    let cancelled = false;
    const poll = async () => {
      try {
        const next = await getJob(industrialJob.id);
        if (cancelled) return;
        setIndustrialJob(next);
        if (next.status === "SUCCEEDED") {
          setIndustrialResult(next.result);
          await refreshIndustrialWorkflow(industrialSource.projectId);
          setGovernanceMessage("Background onboarding completed. Snapshot, ontology, risk, and execution evidence are ready.");
          changed();
        } else if (["FAILED", "CANCELLED"].includes(next.status)) {
          setGovernanceError(next.error || `Background onboarding ${next.status.toLowerCase()}.`);
        }
      } catch (error) {
        if (!cancelled) setGovernanceError(error instanceof Error ? error.message : "Could not refresh background onboarding");
      }
    };
    const timer = window.setInterval(() => void poll(), 1500);
    void poll();
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [industrialJob?.id, industrialJob?.status, industrialSource.projectId]);

  async function bootstrap() {
    setGovernanceBusy(true);
    setGovernanceError(null);
    try {
      setLastRun(await bootstrapProjectDemo());
      setIndustrialWorkflow(null);
      setIndustrialResult(null);
      setIndustrialJob(null);
      setGovernanceMessage("Sample data, pipeline evidence, ontology objects, and reliability checks are ready.");
      changed();
    } catch (error) {
      setGovernanceError(error instanceof Error ? error.message : "Scenario bootstrap failed");
    } finally {
      setGovernanceBusy(false);
    }
  }

  async function resetDemo() {
    setGovernanceBusy(true);
    setGovernanceError(null);
    try {
      setLastRun(await resetProjectDemo());
      setActiveApproval(null);
      setActionResult(null);
      setIndustrialWorkflow(null);
      setIndustrialResult(null);
      setIndustrialJob(null);
      setGovernanceMessage("Demo resources are ready.");
      changed();
    } catch (error) {
      setGovernanceError(error instanceof Error ? error.message : "Demo reset failed");
    } finally {
      setGovernanceBusy(false);
    }
  }

  async function triage() {
    setGovernanceBusy(true);
    setGovernanceError(null);
    try {
      const result = industrialWorkflow
        ? await postJson<AssetReliabilityTriageResult>("/api/v1/industrial/workflows/asset-reliability/triage", { project_id: industrialWorkflow.project_id })
        : await postJson<AssetReliabilityTriageResult>("/scenarios/asset-reliability/run-triage", { actor: "react" });
      setLastRun(result as unknown as JsonObject);
      setActiveApproval(result.approval);
      setActionResult(null);
      setGovernanceMessage("Triage completed. The proposed action is waiting for human approval.");
      if (industrialWorkflow) await refreshIndustrialWorkflow(industrialWorkflow.project_id);
      changed();
    } catch (error) {
      setGovernanceError(error instanceof Error ? error.message : "Reliability triage failed");
    } finally {
      setGovernanceBusy(false);
    }
  }

  async function decideApproval(decision: "APPROVED" | "REJECTED") {
    if (!approval) return;
    setGovernanceBusy(true);
    setGovernanceError(null);
    try {
      const decided = await postJson<ApprovalRequest>(`/approvals/${encodeURIComponent(approval.id)}/decision`, {
        actor: "react",
        decision,
        reason: approvalReason
      });
      setActiveApproval(decided);
      setGovernanceMessage(decision === "APPROVED" ? "Approval recorded. The governed action is ready to execute." : "Proposal rejected. No object state was changed.");
      if (industrialWorkflow) await refreshIndustrialWorkflow(industrialWorkflow.project_id);
      changed();
    } catch (error) {
      setGovernanceError(error instanceof Error ? error.message : "Approval decision failed");
    } finally {
      setGovernanceBusy(false);
    }
  }

  async function executeApprovedAction() {
    if (!approval || approval.status !== "APPROVED" || approval.consumed_at) return;
    setGovernanceBusy(true);
    setGovernanceError(null);
    try {
      const result = await postJson<GovernedActionEvidence>("/actions/execute", {
        action_type_id: approval.action_type_id,
        parameters: approval.parameters,
        idempotency_key: `command-center-${approval.id}`,
        actor: "react",
        approval_request_id: approval.id
      });
      setActionResult({ ...result, approval_request_id: approval.id, action_type_id: approval.action_type_id });
      setGovernanceMessage("Governed action executed. Audit and transactional outbox evidence are available.");
      if (industrialWorkflow) await refreshIndustrialWorkflow(industrialWorkflow.project_id);
      changed();
    } catch (error) {
      setGovernanceError(error instanceof Error ? error.message : "Action execution failed");
    } finally {
      setGovernanceBusy(false);
    }
  }

  async function exportReport() {
    const reportPath = industrialWorkflow
      ? `/api/v1/industrial/workflows/asset-reliability/report?project_id=${encodeURIComponent(industrialWorkflow.project_id)}&format=markdown`
      : "/scenarios/asset-reliability/report?format=markdown";
    const markdown = await api<string>(reportPath);
    const blob = new Blob([markdown], { type: "text/markdown" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = industrialWorkflow ? `${industrialWorkflow.project_id}-asset-reliability-report.md` : "asset-reliability-report.md";
    link.click();
    URL.revokeObjectURL(url);
    changed();
  }

  async function exportEvaluatorEvidence() {
    if (!industrialWorkflow) return;
    setGovernanceBusy(true);
    setGovernanceError(null);
    try {
      const bundle = await postJson<JsonObject>("/api/v1/industrial/workflows/asset-reliability/evaluator-evidence", {
        project_id: industrialWorkflow.project_id,
        team_id: evaluatorEvidence.teamId,
        organization_id: evaluatorEvidence.organizationId,
        deployment_id: evaluatorEvidence.deploymentId,
        evaluator_alias: evaluatorEvidence.evaluatorAlias,
        external_team_confirmation: evaluatorEvidence.externalTeamConfirmation,
        own_data_confirmation: evaluatorEvidence.ownDataConfirmation
      });
      setEvaluatorBundle(bundle);
      const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `${evaluatorEvidence.teamId}-ontologyos-evaluation.json`;
      link.click();
      URL.revokeObjectURL(url);
      const qualification = bundle.qualification as JsonObject | undefined;
      setGovernanceMessage(qualification?.qualifies === true
        ? "Qualifying evaluator evidence downloaded. Submit the sealed JSON bundle for independent corpus verification."
        : "Evaluator evidence downloaded, but it is not yet qualifying. Review the listed requirements.");
    } catch (error) {
      setGovernanceError(error instanceof Error ? error.message : "Evaluator evidence export failed");
    } finally {
      setGovernanceBusy(false);
    }
  }

  async function onboardPromotedDataset() {
    setGovernanceBusy(true);
    setGovernanceError(null);
    try {
      const result = await postJson<JsonObject>("/api/v1/industrial/workflows/asset-reliability/onboard", {
        project_id: industrialSource.projectId,
        source_asset_id: industrialSource.assetId,
        display_name: "Industrial Asset",
        mapping: {
          id_field: industrialSource.idField,
          name_field: industrialSource.nameField || null,
          status_field: industrialSource.statusField || null,
          criticality_field: industrialSource.criticalityField || null,
          risk_field: industrialSource.riskField || null,
          latitude_field: industrialSource.latitudeField || null,
          longitude_field: industrialSource.longitudeField || null,
          serial_number_field: null
        },
        risk_threshold: 0.7,
        run_pipeline: true,
        publish_ontology: true,
        allow_breaking_ontology: false,
        execution_mode: industrialSource.executionMode
      });
      setIndustrialResult(result);
      const queuedJob = result.execution as unknown as PlatformJob | undefined;
      setIndustrialJob(queuedJob?.id ? queuedJob : null);
      if (asString(result.status) !== "QUEUED") await refreshIndustrialWorkflow(industrialSource.projectId);
      setActiveApproval(null);
      setActionResult(null);
      setLastRun(result);
      setGovernanceMessage(asString(result.status) === "QUEUED"
        ? "Background onboarding queued. A worker will deliver the snapshot and reconcile ontology objects with resumable checkpoints."
        : "Your dataset is connected to a project-owned ontology, hydration pipeline, and explainable risk scorecard.");
      changed();
    } catch (error) {
      setGovernanceError(error instanceof Error ? error.message : "Industrial dataset onboarding failed");
    } finally {
      setGovernanceBusy(false);
    }
  }

  return (
    <Page title="Asset Reliability Command Center" subtitle="Guided path from data onboarding to governed operational action.">
      <ErrorBanner message={ui.error || governanceError || undefined} />
      {ui.loading && <LoadingState label="Loading Command Center evidence..." />}
      <WarningList warnings={ui.value?.warnings} />
      <div className="hero-summary">
        <div>
          <span className="eyebrow">Evaluator summary</span>
          <h2>{asString(evaluatorSummary.title, "Reliability decision summary")}</h2>
          <p>{asString(evaluatorSummary.why, "Bootstrap the sample workflow to populate evidence and recommendations.")}</p>
        </div>
        <div className="decision-card">
          <StatusBadge value={asString(evaluatorSummary.risk_band, "not_scored")} intent={intentOf(RISK_BAND, asString(evaluatorSummary.risk_band, "not_scored"))} />
          <strong>{asString(evaluatorSummary.decision, "Start sample data")}</strong>
          <span>{asString(evaluatorSummary.recommendation, "Load data, inspect risk, run triage, approve action, and export the report.")}</span>
        </div>
      </div>
      <div className="button-row top-actions">
        <button onClick={bootstrap} disabled={governanceBusy}>Start with sample data</button>
        <button onClick={triage} disabled={governanceBusy || Boolean(industrialResult && !industrialWorkflow)}>{governanceBusy ? "Working..." : industrialWorkflow ? "Analyze your highest-risk asset" : "Run reliability triage"}</button>
        <button onClick={exportReport} disabled={governanceBusy}>Export proof report</button>
        <button onClick={resetDemo} disabled={governanceBusy}>Reset demo state</button>
      </div>
      <Panel title="Use your promoted dataset" action={<StatusBadge value={industrialResult ? "READY" : "OPTIONAL"} intent={industrialResult ? "success" : "neutral"} />}>
        <p className="panel-intro">Compile a project-owned asset ontology, executable hydration pipeline, geospatial fields, and governed reliability scorecard from imported data.</p>
        <div className="form-grid industrial-onboarding-grid">
          <label><span>Project ID</span><input value={industrialSource.projectId} onChange={(event) => setIndustrialSource((value) => ({ ...value, projectId: event.target.value }))} /></label>
          <label><span>Promoted dataset ID</span><input value={industrialSource.assetId} placeholder="asset-import-output" onChange={(event) => setIndustrialSource((value) => ({ ...value, assetId: event.target.value }))} /></label>
          <label><span>Unique asset field</span><input value={industrialSource.idField} onChange={(event) => setIndustrialSource((value) => ({ ...value, idField: event.target.value }))} /></label>
          <label><span>Display name field</span><input value={industrialSource.nameField} onChange={(event) => setIndustrialSource((value) => ({ ...value, nameField: event.target.value }))} /></label>
          <label><span>Status field</span><input value={industrialSource.statusField} onChange={(event) => setIndustrialSource((value) => ({ ...value, statusField: event.target.value }))} /></label>
          <label><span>Criticality field</span><input value={industrialSource.criticalityField} onChange={(event) => setIndustrialSource((value) => ({ ...value, criticalityField: event.target.value }))} /></label>
          <label><span>Failure probability field</span><input value={industrialSource.riskField} onChange={(event) => setIndustrialSource((value) => ({ ...value, riskField: event.target.value }))} /></label>
          <label><span>Latitude / longitude fields</span><div className="inline-field-pair"><input aria-label="Latitude field" value={industrialSource.latitudeField} onChange={(event) => setIndustrialSource((value) => ({ ...value, latitudeField: event.target.value }))} /><input aria-label="Longitude field" value={industrialSource.longitudeField} onChange={(event) => setIndustrialSource((value) => ({ ...value, longitudeField: event.target.value }))} /></div></label>
          <label><span>Execution mode</span><select aria-label="Execution mode" value={industrialSource.executionMode} onChange={(event) => setIndustrialSource((value) => ({ ...value, executionMode: event.target.value as "synchronous" | "background" }))}><option value="synchronous">Immediate - small datasets</option><option value="background">Background worker - large datasets</option></select></label>
        </div>
        <div className="button-row">
          <button className="primary" onClick={() => void onboardPromotedDataset()} disabled={governanceBusy || !industrialSource.projectId.trim() || !industrialSource.assetId.trim() || !industrialSource.idField.trim()}>Compile and run workflow</button>
          <a className="button-link" href="/workspace/imports">Import or promote data</a>
        </div>
        {industrialResult ? <div className="governed-action-summary industrial-result-summary">
          <div><span>Workflow</span><strong>{asString(industrialResult.status, "READY")}</strong></div>
          <div><span>Ontology contract</span><strong>{asString(((industrialResult.ontology_contract as JsonObject | undefined)?.registry as JsonObject | undefined)?.version, "published")}</strong></div>
          <div><span>Objects hydrated</span><strong>{asString((industrialResult.summary as JsonObject | undefined)?.objects_hydrated, "0")}</strong></div>
          <div><span>High-risk assets</span><strong>{asString((industrialResult.summary as JsonObject | undefined)?.high_risk_assets, "0")}</strong></div>
          <div><span>Immutable source</span><strong>{asString((industrialResult.resources as JsonObject | undefined)?.source_snapshot, "not created")}</strong></div>
          <div><span>Execution plan</span><strong>{asString((industrialResult.resources as JsonObject | undefined)?.pipeline_plan, "not compiled")}</strong></div>
        </div> : null}
        {industrialJob ? <div className="operation-feedback" role="status" aria-label="Background onboarding status">
          <StatusBadge value={industrialJob.status} intent={intentOf(JOB_STATUS, industrialJob.status)} />
          <span>Background onboarding {industrialJob.progress}%</span>
          <span>Attempt {industrialJob.attempt}</span>
          {industrialJob.error ? <span>{industrialJob.error}</span> : null}
        </div> : null}
      </Panel>
      <Panel title="Independent evaluator evidence" action={<StatusBadge value={asString((evaluatorBundle?.qualification as JsonObject | undefined)?.qualifies === true ? "QUALIFYING" : "NOT_VERIFIED")} intent={(evaluatorBundle?.qualification as JsonObject | undefined)?.qualifies === true ? "success" : "neutral"} />}>
        <p className="panel-intro">Export a privacy-preserving proof that an external team completed the full workflow with its own promoted data on a pinned OIDC release. Evaluator aliases are hashed before export.</p>
        <div className="form-grid evaluator-evidence-grid">
          <label><span>External team ID</span><input value={evaluatorEvidence.teamId} placeholder="reliability-team-west" onChange={(event) => setEvaluatorEvidence((value) => ({ ...value, teamId: event.target.value }))} /></label>
          <label><span>Organization ID</span><input value={evaluatorEvidence.organizationId} placeholder="external-organization" onChange={(event) => setEvaluatorEvidence((value) => ({ ...value, organizationId: event.target.value }))} /></label>
          <label><span>Deployment ID</span><input value={evaluatorEvidence.deploymentId} placeholder="pilot-deployment-001" onChange={(event) => setEvaluatorEvidence((value) => ({ ...value, deploymentId: event.target.value }))} /></label>
          <label><span>Evaluator alias</span><input value={evaluatorEvidence.evaluatorAlias} placeholder="operator-01" onChange={(event) => setEvaluatorEvidence((value) => ({ ...value, evaluatorAlias: event.target.value }))} /></label>
        </div>
        <div className="attestation-list">
          <label><input type="checkbox" checked={evaluatorEvidence.externalTeamConfirmation} onChange={(event) => setEvaluatorEvidence((value) => ({ ...value, externalTeamConfirmation: event.target.checked }))} /><span>This team is independent from OntologyOS development.</span></label>
          <label><input type="checkbox" checked={evaluatorEvidence.ownDataConfirmation} onChange={(event) => setEvaluatorEvidence((value) => ({ ...value, ownDataConfirmation: event.target.checked }))} /><span>The workflow used this organization&apos;s operational data, not the bundled sample scenario.</span></label>
        </div>
        <div className="button-row">
          <button onClick={() => void exportEvaluatorEvidence()} disabled={governanceBusy || !industrialWorkflow || !evaluatorEvidence.teamId.trim() || !evaluatorEvidence.organizationId.trim() || !evaluatorEvidence.deploymentId.trim() || !evaluatorEvidence.evaluatorAlias.trim() || !evaluatorEvidence.externalTeamConfirmation || !evaluatorEvidence.ownDataConfirmation}>Export sealed evaluator evidence</button>
          <a className="button-link" href="https://github.com/jeehoonyu/Ontology_Platform/blob/master/docs/EXTERNAL_EVALUATOR_GUIDE.md" target="_blank" rel="noreferrer">Open evaluator guide</a>
        </div>
        {evaluatorBundle ? <div className="evaluation-qualification" role="status">
          <StatusBadge value={(evaluatorBundle.qualification as JsonObject | undefined)?.qualifies === true ? "QUALIFYING" : "INCOMPLETE"} intent={(evaluatorBundle.qualification as JsonObject | undefined)?.qualifies === true ? "success" : "warning"} />
          <span>Bundle {asString(evaluatorBundle.bundle_hash, "not sealed")}</span>
          {((evaluatorBundle.qualification as JsonObject | undefined)?.reasons as unknown[] | undefined)?.length
            ? <ul>{((evaluatorBundle.qualification as JsonObject).reasons as unknown[]).map((reason) => <li key={String(reason)}>{String(reason).replaceAll("_", " ")}</li>)}</ul>
            : <span>All server-side qualification checks passed.</span>}
        </div> : null}
      </Panel>
      <section className="stepper">
        {(activeWorkflow?.steps || []).map((step, index) => (
          <button key={step.id} className={classNames(step.status === "complete" && "complete", step.status === "active" && "active")} onClick={() => {
            if (step.id === "bootstrap") void bootstrap();
            else if (step.id === "triage") void triage();
            else if (step.id === "report") void exportReport();
            else if (step.href?.startsWith("/workspace/")) navigateHref(step.href);
          }}>
            <span>{index + 1}</span>
            {step.label}
            <StatusBadge value={step.status} intent={intentOf(STEP_STATUS, step.status)} />
          </button>
        ))}
      </section>
      <div className="grid metrics">
        <Metric label="High risk assets" value={kpis.high_risk_assets ?? 0} />
        <Metric label="Open alerts" value={kpis.open_alerts ?? 0} />
        <Metric label="Failing checks" value={kpis.data_contract_status ?? "NOT_RUN"} />
        <Metric label={openApprovals > 0 ? <a href={APPROVALS_HREF} onClick={(event) => follow(event, APPROVALS_HREF)}>Open approvals</a> : "Open approvals"} value={kpis.open_approvals ?? 0} />
      </div>
      <Panel title="Governed Approval and Action" action={<StatusBadge value={actionMatchesApproval ? "EXECUTED" : approval?.status || "NOT_STAGED"} intent={intentOf(APPROVAL, actionMatchesApproval ? "EXECUTED" : approval?.status || "NOT_STAGED")} />}>
        {approval ? (
          <div className="governed-action-panel">
            {approval.id === summary.approvals?.[0]?.id && openApprovals > 1 ? <p className="table-truncated" role="note">Showing the newest of {openApprovals.toLocaleString()} open approvals. <a href={APPROVALS_HREF} onClick={(event) => follow(event, APPROVALS_HREF)}>Review all in Operational Control</a></p> : null}
            <div className="governed-action-summary">
              <div><span>Action</span><strong>{approval.action_type_id}</strong></div>
              <div><span>Requested by</span><strong>{approval.requester}</strong></div>
              <div><span>Approval</span><StatusBadge value={approval.status} intent={intentOf(APPROVAL, approval.status)} /></div>
              <div><span>Execution</span><StatusBadge value={actionMatchesApproval ? latestAction?.status || "EXECUTED" : "NOT_EXECUTED"} intent={intentOf(JOB_STATUS, actionMatchesApproval ? latestAction?.status || "EXECUTED" : "NOT_EXECUTED")} /></div>
            </div>
            <KeyValueGrid data={approval.parameters} />
            {approval.status === "PENDING" ? (
              <>
                <label className="approval-reason-field"><span>Decision reason</span><input value={approvalReason} onChange={(event) => setApprovalReason(event.target.value)} /></label>
                <div className="button-row">
                  <button onClick={() => void decideApproval("APPROVED")} disabled={governanceBusy || !approvalReason.trim()}><Check size={15} /> Approve action</button>
                  <button className="secondary" onClick={() => void decideApproval("REJECTED")} disabled={governanceBusy || !approvalReason.trim()}><XCircle size={15} /> Reject</button>
                </div>
              </>
            ) : null}
            {approval.status === "APPROVED" && !approval.consumed_at && !actionMatchesApproval ? (
              <button onClick={() => void executeApprovedAction()} disabled={governanceBusy}><PlayCircle size={15} /> Execute approved action</button>
            ) : null}
            {approval.consumed_at && !actionMatchesApproval ? (
              <p className="panel-description" role="note">This approval has run its action; a new one needs a new approval.</p>
            ) : null}
            {actionMatchesApproval && latestAction ? (
              <div className="action-evidence" aria-label="Governed action evidence">
                <strong>Execution evidence</strong>
                <KeyValueGrid data={{
                  status: latestAction.status,
                  outbox_event_id: latestAction.id || latestAction.outbox_event_id || "recorded",
                  delivery_status: latestAction.outbox_status || "QUEUED",
                  mutated_objects: latestAction.mutated_object_ids?.join(", ") || "No direct mutation"
                }} />
              </div>
            ) : null}
          </div>
        ) : <EmptyState title="No action is staged" description="Run reliability triage to produce an explainable recommendation and approval request." action={<button onClick={triage}>Run triage</button>} />}
        {governanceMessage ? <div className="operation-feedback" role="status">{governanceMessage}</div> : null}
      </Panel>
      <div className="two-col">
        <Panel title="High-Risk Assets" action={<button onClick={() => setRefreshKey((key) => key + 1)}>Refresh</button>}>
          {highRisk.length ? <DataTable rows={highRisk.map((item) => {
            const properties = (item.object?.properties || {}) as JsonObject;
            return {
              id: item.object_id,
              name: asString(properties.name || properties.display_name || item.object?.id),
              risk: asString(item.risk?.band),
              score: item.risk?.score,
              explanation: item.risk?.explanation
            };
          })} /> : <EmptyState title="No high-risk assets yet" description="Start with sample data or run triage to populate risk evidence." action={<button onClick={bootstrap}>Bootstrap scenario</button>} />}
        </Panel>
        <Panel title="Proof Trail" action={<button onClick={() => navigate("graph")}>Open graph</button>}>
          <ProofTrail workflow={activeWorkflow} />
          <EvidenceList links={ui.value?.evidence_links} />
        </Panel>
      </div>
      <SectionCards sections={ui.value?.sections} onNavigate={navigateHref} />
      {lastRun ? (
        <DeveloperEvidence title="Developer evidence: latest action result">
          <KeyValueGrid data={lastRun} />
        </DeveloperEvidence>
      ) : null}
      {!ui.value && !ui.loading && <div className="notice">Bootstrap the sample scenario to populate the Command Center.</div>}
    </Page>
  );
}

// The live preview reads at most this many records. No adapter reports how many a source
// holds, and a form-made REST source has no cursor, so a full preview can only say it stopped.
const LIVE_PREVIEW_LIMIT = 25;

function DataOnboarding() {
  const [csvContent, setCsvContent] = useState("asset_id,name,status,criticality,vibration_mm_s,temperature_f,longitude,latitude\nasset_react_1,React Pump,degraded,HIGH,0.42,194,-122.4012,37.7924\nasset_react_1,React Pump,degraded,HIGH,0.42,194,-122.4012,37.7924\n");
  const [job, setJob] = useState<ImportJob | null>(null);
  const [generatedDraft, setGeneratedDraft] = useState<GeneratedDraftResult | null>(null);
  const [importError, setImportError] = useState<string | null>(null);
  const [suggestions, setSuggestions] = useState<TableRow[]>([]);
  const [sourcePreview, setSourcePreview] = useState<TableRow[]>([]);
  const [activeSource, setActiveSource] = useState<ConnectionSource | null>(null);
  const [credentials, setCredentials] = useState<ConnectorCredentialMetadata[]>([]);
  const [fetchAttempts, setFetchAttempts] = useState<ConnectorFetchAttempt[]>([]);
  const [fetchAttemptTotal, setFetchAttemptTotal] = useState<number | null>(null);
  const [connectorError, setConnectorError] = useState<string | null>(null);
  const [connectorBusy, setConnectorBusy] = useState(false);
  const [connectorForm, setConnectorForm] = useState({
    sourceId: "react_live_rest_source",
    displayName: "Live Asset REST Source",
    adapter: "rest" as "rest" | "jdbc" | "s3" | "sftp" | "kafka",
    endpoint: "http://localhost:9100",
    recordsPath: "records",
    table: "assets",
    bucket: "operations-data",
    region: "us-west-2",
    prefix: "assets/",
    port: "22",
    username: "operator",
    remotePath: "/incoming",
    hostKey: "",
    topic: "asset-events",
    securityProtocol: "PLAINTEXT" as "PLAINTEXT" | "SSL" | "SASL_PLAINTEXT" | "SASL_SSL",
    saslMechanism: "PLAIN" as "PLAIN" | "SCRAM-SHA-256" | "SCRAM-SHA-512",
    credentialType: "bearer" as "none" | "bearer" | "api_key" | "basic" | "aws" | "sftp_password" | "sftp_private_key" | "kafka_sasl_plain",
    secret: "",
    identity: "",
    sessionToken: ""
  });
  const [streamReplay, setStreamReplay] = useState<JsonObject | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);
  const importsUi = useAsyncState<ImportsUiState>(getImportsState, [job?.id, streamReplay?.stream_id, refreshKey]);
  const jobs = useAsyncState<ImportJobsResponse>(() => api<ImportJobsResponse>("/imports/jobs"), [job?.id, streamReplay?.stream_id]);
  const connectorCatalog = useAsyncState(getConnectorAdapters, [refreshKey]);

  async function createCsvJob() {
    setImportError(null);
    try {
      const created = await postJson<ImportJob>("/imports/csv", {
        filename: "react-assets.csv",
        display_name: "React Asset Import",
        target_dataset_id: "react_asset_import_dataset",
        content: csvContent
      });
      setJob(created);
      // A draft belongs to the job it was generated from. A new job starts with no
      // generated draft, so an old draft's ids cannot be read as this job's.
      setGeneratedDraft(null);
      setSuggestions([]);
    } catch (error) {
      setImportError(error instanceof Error ? error.message : "The import job could not be created.");
    }
    setRefreshKey((key) => key + 1);
  }

  async function suggestMapping() {
    const jobId = job?.id;
    if (!jobId) return;
    const response = await api<{ suggestions?: TableRow[] }>(`/imports/jobs/${encodeURIComponent(jobId)}/mapping-suggestions?template=asset`);
    setSuggestions(response.suggestions || []);
  }

  async function transformJob() {
    const jobId = job?.id;
    if (!jobId) return;
    const transformed = await postJson<{ job?: ImportJob }>(`/imports/jobs/${encodeURIComponent(jobId)}/apply-transforms`, {
      actor: "react",
      steps: [
        { op: "enum_cleanup", field: "status", mapping: { degraded: "DEGRADED", running: "RUNNING" } },
        { op: "enum_cleanup", field: "criticality", mapping: { high: "high", medium: "medium", low: "low" } },
        { op: "normalize_unit", source: "temperature_f", target: "temperature_c", from_unit: "fahrenheit", to_unit: "celsius" },
        { op: "derive_point", latitude_field: "latitude", longitude_field: "longitude", target: "geometry" },
        { op: "deduplicate", keys: ["asset_id"] }
      ]
    });
    if (transformed.job) setJob(transformed.job);
    // Transforms change the records a draft would be generated from, so a draft
    // generated before them is no longer this job's current draft.
    setGeneratedDraft(null);
    setRefreshKey((key) => key + 1);
  }

  async function generateDraft() {
    const jobId = job?.id;
    if (!jobId) return;
    setImportError(null);
    try {
      const result = await postJson<GeneratedDraftResult>(`/imports/jobs/${encodeURIComponent(jobId)}/generate-ontology-draft`, {
        actor: "react",
        object_type_id: "react_asset",
        display_name: "React Asset"
      });
      setGeneratedDraft(result);
      // The job is promoted by this call; keep its returned state rather than the
      // response itself, which is a draft result, not an ImportJob.
      if (result.job) setJob(result.job);
    } catch (error) {
      // A failed response does not prove the server rolled back: the request can
      // fail after the commit. Re-read the job so its promotion state is the
      // server's, and point at Drafts because a draft may exist unacknowledged.
      let reconciled = " The job below could not be re-read; the previous state is shown.";
      try {
        setJob(await api<ImportJob>(`/imports/jobs/${encodeURIComponent(jobId)}`));
        reconciled = " The job below was re-read from the server.";
      } catch {
        // The previous job stays visible with the failure that follows.
      }
      setImportError(`Draft generation did not complete.${reconciled} Check Ontology Manager's Drafts panel for a draft that may have been created before retrying. ${error instanceof Error ? error.message : String(error)}`);
    }
    setRefreshKey((key) => key + 1);
  }

  async function refreshConnectorEvidence(sourceId: string) {
    const [credentialRows, attemptPage] = await Promise.all([
      listConnectorCredentials(sourceId).catch(() => []),
      listConnectorFetchAttempts(sourceId)
    ]);
    setCredentials(credentialRows);
    setFetchAttempts(attemptPage.attempts);
    setFetchAttemptTotal(attemptPage.total);
  }

  async function connectorPreview() {
    setConnectorBusy(true);
    setConnectorError(null);
    const sourceId = connectorForm.sourceId.trim();
    try {
      const config: JsonObject = connectorForm.adapter === "rest"
        ? { execution_mode: "live", base_url: connectorForm.endpoint.trim(), records_path: connectorForm.recordsPath.trim() || "records" }
        : connectorForm.adapter === "jdbc"
          ? { execution_mode: "live", sqlalchemy_url: connectorForm.endpoint.trim(), table: connectorForm.table.trim(), driver_class: "sqlalchemy" }
          : connectorForm.adapter === "s3" ? {
              execution_mode: "live", endpoint_url: connectorForm.endpoint.trim(), bucket: connectorForm.bucket.trim(),
              region: connectorForm.region.trim(), prefix: connectorForm.prefix.trim(), format: "auto",
              max_objects: 100, max_object_bytes: 10_000_000, max_records: 100_000
            } : connectorForm.adapter === "sftp" ? {
              execution_mode: "live", host: connectorForm.endpoint.trim(), port: Number(connectorForm.port),
              username: connectorForm.username.trim(), remote_path: connectorForm.remotePath.trim(),
              host_key_sha256: connectorForm.hostKey.trim(), format: "auto",
              max_files: 100, max_file_bytes: 10_000_000, max_records: 100_000
            } : {
              execution_mode: "live", bootstrap_servers: connectorForm.endpoint.trim(), topic: connectorForm.topic.trim(),
              security_protocol: connectorForm.securityProtocol, sasl_mechanism: connectorForm.saslMechanism,
              auto_offset_reset: "earliest", poll_timeout_ms: 1000, max_records: 1000
            };
      const source = await createConnectionSource({
        id: sourceId,
        display_name: connectorForm.displayName.trim(),
        source_type: connectorForm.adapter,
        config
      }).catch(() => getConnectionSource(sourceId));
      setActiveSource(source);
      if (connectorForm.secret && connectorForm.credentialType !== "none") {
        const metadata: Record<string, string> = connectorForm.credentialType === "api_key"
          ? { header_name: connectorForm.identity.trim() || "X-API-Key" }
          : connectorForm.credentialType === "basic"
            ? { username: connectorForm.identity.trim() }
            : connectorForm.credentialType === "aws"
              ? { access_key_id: connectorForm.identity.trim(), ...(connectorForm.sessionToken ? { session_token: connectorForm.sessionToken } : {}) }
              : connectorForm.credentialType === "kafka_sasl_plain"
                ? { username: connectorForm.identity.trim() }
                : {};
        await rotateConnectorCredential(source.id, {
          credential_type: connectorForm.credentialType,
          secret: connectorForm.secret,
          metadata
        });
        setConnectorForm((current) => ({ ...current, secret: "", sessionToken: "" }));
      }
      const preview = await previewLiveConnector(source.id, LIVE_PREVIEW_LIMIT);
      setSourcePreview(preview.preview_rows || []);
      await refreshConnectorEvidence(source.id);
    } catch (error) {
      setConnectorError(error instanceof Error ? error.message : "Connector preview failed");
      if (sourceId) await listConnectorFetchAttempts(sourceId).then((page) => { setFetchAttempts(page.attempts); setFetchAttemptTotal(page.total); }).catch(() => undefined);
    } finally {
      setConnectorBusy(false);
      setRefreshKey((key) => key + 1);
    }
  }

  async function replayStream() {
    await postJson("/streams", {
      id: "react_sensor_stream",
      display_name: "React Sensor Stream",
      schema: { sample_records: [{ reading_id: "r1", asset_id: "asset_react_1", vibration_mm_s: 11.2, observed_at: "1782684300" }] }
    }).catch(() => api("/streams/react_sensor_stream"));
    setStreamReplay(await postJson<JsonObject>("/streams/react_sensor_stream/replay", {
      actor: "react",
      target_asset_id: "react_sensor_archive",
      archive_to_dataset: true,
      records: [
        { reading_id: "r1", asset_id: "asset_react_1", vibration_mm_s: 11.2, observed_at: "1782684300" },
        { reading_id: "r2", asset_id: "asset_react_1", vibration_mm_s: 12.1, observed_at: "1782684310" }
      ],
      timestamp_field: "observed_at"
    }));
    setRefreshKey((key) => key + 1);
  }

  return (
    <Page title="Data Onboarding" subtitle="Upload, map, transform, connect, and replay data before promotion.">
      <ErrorBanner message={importsUi.error || connectorCatalog.error || connectorError || importError || undefined} />
      {(importsUi.loading || jobs.loading) && <LoadingState label="Loading import endpoints..." />}
      <WarningList warnings={importsUi.value?.warnings} />
      <div className="workspace-summary-row">
        <Metric label="Import jobs" value={importsUi.value?.summary.job_count ?? 0} />
        <Metric label="Templates" value={importsUi.value?.summary.template_count ?? 0} />
        <Metric label="Latest job" value={importsUi.value?.summary.latest_job_id || "-"} />
      </div>
      <SectionCards sections={importsUi.value?.sections} onNavigate={(href) => {
        if (href.startsWith("/workspace/")) navigateHref(href);
      }} />
      <FileSourcesPanel />
      <div className="two-col">
        <Panel title="CSV Import and Transform" action={<button onClick={createCsvJob}>Create Job</button>}>
          <textarea aria-label="CSV records" value={csvContent} onChange={(event) => setCsvContent(event.target.value)} />
          <div className="button-row">
            <button onClick={suggestMapping} disabled={!job?.id}>Suggest Mapping</button>
            <button onClick={transformJob} disabled={!job?.id}>Apply Transforms</button>
            <button onClick={generateDraft} disabled={!job?.id}>Generate Ontology Draft</button>
          </div>
          <ImportJobSummary job={job} />
          {generatedDraft ? (
            <GeneratedDraftSummary result={generatedDraft} onReview={() => navigateHref("/workspace/ontology")} />
          ) : null}
        </Panel>
        <Panel title="Mapping Suggestions">
          <DataTable rows={suggestions} empty="Create an import job, then request mapping suggestions." />
        </Panel>
      </div>
      <div className="two-col connector-onboarding-grid">
        <Panel title="Live Connector" action={<button onClick={connectorPreview} disabled={connectorBusy || !connectorForm.sourceId.trim()}>{connectorBusy ? "Connecting..." : "Save and Preview"}</button>}>
          <div className="connector-form-grid">
            <label><span>Adapter</span><select value={connectorForm.adapter} onChange={(event) => {
              const adapter = event.target.value as "rest" | "jdbc" | "s3" | "sftp" | "kafka";
              setConnectorForm((current) => ({
                ...current, adapter,
                credentialType: adapter === "s3" ? "aws" : adapter === "sftp" ? "sftp_password" : adapter === "kafka" ? "none" : ["aws", "sftp_password", "sftp_private_key", "kafka_sasl_plain", "none"].includes(current.credentialType) ? "bearer" : current.credentialType
              }));
            }}><option value="rest">REST API</option><option value="jdbc">PostgreSQL / SQL</option><option value="s3">S3-compatible storage</option><option value="sftp">SFTP files</option><option value="kafka">Kafka stream</option></select></label>
            <label><span>Source ID</span><input value={connectorForm.sourceId} onChange={(event) => setConnectorForm((current) => ({ ...current, sourceId: event.target.value }))} /></label>
            <label className="connector-wide-field"><span>Display name</span><input value={connectorForm.displayName} onChange={(event) => setConnectorForm((current) => ({ ...current, displayName: event.target.value }))} /></label>
            <label className="connector-wide-field"><span>{connectorForm.adapter === "rest" ? "Base URL" : connectorForm.adapter === "jdbc" ? "SQLAlchemy URL" : connectorForm.adapter === "s3" ? "S3 endpoint URL" : connectorForm.adapter === "sftp" ? "SFTP host" : "Bootstrap servers"}</span><input value={connectorForm.endpoint} onChange={(event) => setConnectorForm((current) => ({ ...current, endpoint: event.target.value }))} placeholder={connectorForm.adapter === "rest" ? "https://api.example.com/assets" : connectorForm.adapter === "jdbc" ? "postgresql+psycopg2://user@host/database" : connectorForm.adapter === "s3" ? "https://s3.us-west-2.amazonaws.com" : connectorForm.adapter === "sftp" ? "files.example.com" : "kafka.example.com:9093"} /></label>
            {connectorForm.adapter === "rest" ? <label><span>Records path</span><input value={connectorForm.recordsPath} onChange={(event) => setConnectorForm((current) => ({ ...current, recordsPath: event.target.value }))} /></label> : connectorForm.adapter === "jdbc" ? <label><span>Table</span><input value={connectorForm.table} onChange={(event) => setConnectorForm((current) => ({ ...current, table: event.target.value }))} /></label> : connectorForm.adapter === "s3" ? <>
              <label><span>Bucket</span><input value={connectorForm.bucket} onChange={(event) => setConnectorForm((current) => ({ ...current, bucket: event.target.value }))} /></label>
              <label><span>Region</span><input value={connectorForm.region} onChange={(event) => setConnectorForm((current) => ({ ...current, region: event.target.value }))} /></label>
              <label className="connector-wide-field"><span>Object prefix</span><input value={connectorForm.prefix} onChange={(event) => setConnectorForm((current) => ({ ...current, prefix: event.target.value }))} placeholder="assets/" /></label>
            </> : connectorForm.adapter === "sftp" ? <>
              <label><span>Port</span><input inputMode="numeric" value={connectorForm.port} onChange={(event) => setConnectorForm((current) => ({ ...current, port: event.target.value }))} /></label>
              <label><span>Username</span><input value={connectorForm.username} onChange={(event) => setConnectorForm((current) => ({ ...current, username: event.target.value }))} /></label>
              <label className="connector-wide-field"><span>Remote path</span><input value={connectorForm.remotePath} onChange={(event) => setConnectorForm((current) => ({ ...current, remotePath: event.target.value }))} /></label>
              <label className="connector-wide-field"><span>Host key SHA256</span><input value={connectorForm.hostKey} onChange={(event) => setConnectorForm((current) => ({ ...current, hostKey: event.target.value }))} placeholder="SHA256:..." /></label>
            </> : <>
              <label><span>Topic</span><input value={connectorForm.topic} onChange={(event) => setConnectorForm((current) => ({ ...current, topic: event.target.value }))} /></label>
              <label><span>Security protocol</span><select value={connectorForm.securityProtocol} onChange={(event) => {
                const securityProtocol = event.target.value as "PLAINTEXT" | "SSL" | "SASL_PLAINTEXT" | "SASL_SSL";
                setConnectorForm((current) => ({ ...current, securityProtocol, credentialType: securityProtocol.startsWith("SASL") ? "kafka_sasl_plain" : "none" }));
              }}><option value="PLAINTEXT">PLAINTEXT (development)</option><option value="SSL">TLS</option><option value="SASL_PLAINTEXT">SASL plaintext</option><option value="SASL_SSL">SASL over TLS</option></select></label>
              {connectorForm.securityProtocol.startsWith("SASL") && <label><span>SASL mechanism</span><select value={connectorForm.saslMechanism} onChange={(event) => setConnectorForm((current) => ({ ...current, saslMechanism: event.target.value as "PLAIN" | "SCRAM-SHA-256" | "SCRAM-SHA-512" }))}><option value="PLAIN">PLAIN</option><option value="SCRAM-SHA-256">SCRAM-SHA-256</option><option value="SCRAM-SHA-512">SCRAM-SHA-512</option></select></label>}
            </>}
            <label><span>Authentication</span><select value={connectorForm.credentialType} disabled={connectorForm.adapter === "s3" || connectorForm.adapter === "kafka"} onChange={(event) => setConnectorForm((current) => ({ ...current, credentialType: event.target.value as "none" | "bearer" | "api_key" | "basic" | "aws" | "sftp_password" | "sftp_private_key" | "kafka_sasl_plain" }))}>{connectorForm.adapter === "s3" ? <option value="aws">AWS SigV4</option> : connectorForm.adapter === "sftp" ? <><option value="sftp_password">Password</option><option value="sftp_private_key">Private key</option></> : connectorForm.adapter === "kafka" ? <option value={connectorForm.securityProtocol.startsWith("SASL") ? "kafka_sasl_plain" : "none"}>{connectorForm.securityProtocol.startsWith("SASL") ? "SASL credential" : "No credential"}</option> : <><option value="bearer">Bearer token</option><option value="api_key">API key</option><option value="basic">Username/password</option></>}</select></label>
            {["basic", "api_key", "aws", "kafka_sasl_plain"].includes(connectorForm.credentialType) && <label><span>{connectorForm.credentialType === "basic" || connectorForm.credentialType === "kafka_sasl_plain" ? "Username" : connectorForm.credentialType === "aws" ? "Access key ID" : "Header name"}</span><input value={connectorForm.identity} onChange={(event) => setConnectorForm((current) => ({ ...current, identity: event.target.value }))} /></label>}
            {connectorForm.credentialType !== "none" && (connectorForm.credentialType === "sftp_private_key" ? <label className="connector-wide-field"><span>Private key (write only)</span><textarea value={connectorForm.secret} onChange={(event) => setConnectorForm((current) => ({ ...current, secret: event.target.value }))} placeholder="-----BEGIN OPENSSH PRIVATE KEY-----" /></label> : <label className="connector-wide-field"><span>{connectorForm.credentialType === "basic" || connectorForm.credentialType === "sftp_password" || connectorForm.credentialType === "kafka_sasl_plain" ? "Password" : connectorForm.credentialType === "aws" ? "Secret access key (write only)" : "Secret (write only)"}</span><input type="password" autoComplete="new-password" value={connectorForm.secret} onChange={(event) => setConnectorForm((current) => ({ ...current, secret: event.target.value }))} placeholder={credentials.some((item) => item.status === "ACTIVE") ? "Leave blank to keep active credential" : connectorForm.adapter === "s3" || connectorForm.adapter === "sftp" || connectorForm.credentialType === "kafka_sasl_plain" ? "Required for source access" : "Optional for public sources"} /></label>)}
            {connectorForm.credentialType === "aws" && <label className="connector-wide-field"><span>Session token (optional, write only)</span><input type="password" autoComplete="new-password" value={connectorForm.sessionToken} onChange={(event) => setConnectorForm((current) => ({ ...current, sessionToken: event.target.value }))} /></label>}
          </div>
          <div className="connector-runtime-summary"><StatusBadge value={activeSource?.status || "NOT_CONNECTED"} intent={intentOf(READINESS, activeSource?.status || "NOT_CONNECTED")} /><span>{activeSource ? `${activeSource.display_name} uses ${activeSource.source_type}` : "Configure a live source to test access and inspect records."}</span></div>
          {sourcePreview.length >= LIVE_PREVIEW_LIMIT ? <p className="table-truncated" role="note">Showing the first {LIVE_PREVIEW_LIMIT} records. The preview stops at {LIVE_PREVIEW_LIMIT}, and this source does not say how many it holds.</p> : null}
          <DataTable rows={sourcePreview} empty="No live records previewed." />
        </Panel>
        <Panel title="Stream Replay" action={<button onClick={replayStream}>Replay Sensor Stream</button>}>
          {streamReplay ? <KeyValueGrid data={{
            status: streamReplay.status,
            stream_id: streamReplay.stream_id,
            target_asset_id: streamReplay.target_asset_id,
            record_count: streamReplay.record_count,
          }} /> : <EmptyState inline>Replay stream data into a local dataset.</EmptyState>}
        </Panel>
      </div>
      <div className="two-col">
        <Panel title="Connector Adapters">
          <DataTable rows={(connectorCatalog.value?.adapters || []).map((adapter) => ({ adapter: adapter.id, status: adapter.available ? "AVAILABLE" : "PLUGIN_REQUIRED", modes: adapter.modes?.join(", ") || "-", reason: adapter.reason || "Installed" }))} empty="No connector adapters are registered." />
        </Panel>
        <Panel title="Fetch Evidence">
          {fetchAttemptTotal !== null && fetchAttemptTotal > fetchAttempts.length ? <p className="table-truncated" role="note">Loaded the latest {fetchAttempts.length.toLocaleString()} of {fetchAttemptTotal.toLocaleString()} fetch attempts</p> : null}
          <DataTable rows={fetchAttempts.map((attempt) => ({ status: attempt.status, adapter: attempt.adapter_id, operation: attempt.operation, records: attempt.records_read, bytes: attempt.bytes_read, duration_ms: attempt.duration_ms, error: attempt.error || "-" }))} empty="Run a live preview to create durable fetch evidence." />
        </Panel>
      </div>
      <Panel title="Sample Templates">
        <DataTable rows={importsUi.value?.templates || []} />
      </Panel>
      <Panel title="Recent Import Jobs">
        {(jobs.value?.total ?? 0) > (jobs.value?.jobs?.length ?? 0) ? <p className="table-truncated" role="note">Loaded the latest {(jobs.value?.jobs?.length ?? 0).toLocaleString()} of {(jobs.value?.total ?? 0).toLocaleString()} import jobs</p> : null}
        <DataTable rows={jobs.value?.jobs || []} />
      </Panel>
    </Page>
  );
}

function ValidationWorkspace() {
  const [refreshKey, setRefreshKey] = useState(0);
  const [statusFilter, setStatusFilter] = useState("ALL");
  const project = useAsyncState<{ status?: string; summary?: JsonObject; sections?: JsonObject }>(() => api("/project/validate"), [refreshKey]);
  const validationUi = useAsyncState<ValidationUiState>(getValidationState, [refreshKey]);
  const readiness = useAsyncState<ProjectReadiness>(getProjectReadiness, [refreshKey]);
  const summary = project.value?.summary || {};
  const rows = validationUi.value?.rows || [];
  const filteredRows = statusFilter === "ALL" ? rows : rows.filter((row) => row.status === statusFilter);
  return (
    <Page title="Validation and Trust" subtitle="Executable evidence for schema health, migrations, events, snapshots, and docs conformance.">
      <div className="button-row top-actions"><button onClick={() => setRefreshKey((key) => key + 1)}>Refresh</button></div>
      <ErrorBanner message={validationUi.error || readiness.error} />
      {(project.loading || validationUi.loading || readiness.loading) && <LoadingState label="Loading validation evidence..." />}
      <WarningList warnings={validationUi.value?.warnings} />
      <div className="grid metrics">
        <Metric label="Project" value={project.value?.status || "loading"} />
        <Metric label="Readiness" value={readiness.value?.status || "loading"} />
        <Metric label="Schema" value={summary.schema || "-"} />
        <Metric label="Events" value={summary.events || "-"} />
        <Metric label="Docs rows" value={validationUi.value?.summary.docs_row_count || 0} />
      </div>
      <SectionCards sections={validationUi.value?.sections} />
      <div className="two-col">
        <Panel title="Project Readiness">
          <DataTable rows={readiness.value?.checks || []} />
        </Panel>
        <Panel title="Docs Matrix" action={<select aria-label="Filter documentation status" value={statusFilter} onChange={(event) => setStatusFilter(event.target.value)}>
          <option value="ALL">All statuses</option>
          <option value="MATCH">Match</option>
          <option value="LOCAL_ANALOG">Local analog</option>
          <option value="INTENTIONAL_DIFFERENCE">Intentional difference</option>
          <option value="PARTIAL">Partial</option>
          <option value="MISSING">Missing</option>
        </select>}>
          <DataTable rows={filteredRows} />
        </Panel>
      </div>
      <DeveloperEvidence title="Developer evidence: UI endpoint inventory">
        <DataTable rows={ENDPOINT_INVENTORY} />
      </DeveloperEvidence>
    </Page>
  );
}

function ImportJobSummary({ job }: { job: ImportJob | null }) {
  if (!job) return <EmptyState inline>Create an import job to review schema, transform data, and generate ontology.</EmptyState>;
  const schema = job.schema || {};
  const summary: JsonObject = schema.transform_summary && typeof schema.transform_summary === "object" && !Array.isArray(schema.transform_summary)
    ? schema.transform_summary as JsonObject
    : {};
  const count = (value: unknown) => typeof value === "number" ? value : "Not transformed";
  // The job route returns `validation_errors`, a list of objects or strings. The
  // table read `validation.errors`, which the route never sends, so real errors
  // were shown as "No validation errors."
  const errorRows = Array.isArray(job.validation_errors)
    ? job.validation_errors.map((item) => item !== null && typeof item === "object" && !Array.isArray(item)
        ? item as TableRow
        : { error: String(item) })
    : asRows(job.validation?.errors);
  return (
    <div className="summary-list">
      <KeyValueGrid data={{
        id: job.id,
        status: job.status,
        target_dataset_id: job.target_dataset_id,
        rows_in: count(summary.input_records),
        rows_out: count(summary.output_records),
        duplicates_removed: count(summary.duplicates_removed),
        transform_warnings: count(summary.warnings)
      }} />
      <DataTable rows={errorRows} empty="No validation errors." />
    </div>
  );
}

/**
 * What a generated draft is, and what it is not. The ids are kept apart so the job
 * can still be acted on and the draft can be found and reviewed.
 */
function GeneratedDraftSummary({ result, onReview }: { result: GeneratedDraftResult; onReview: () => void }) {
  const draftId = asString(result.draft?.id);
  const objectTypeId = asString(result.draft?.object_type_id);
  const datasetId = asString(result.dataset?.id);
  return (
    <div className="summary-list generated-draft">
      <KeyValueGrid data={{
        status: result.status,
        job_id: asString(result.job?.id) || "not returned",
        dataset_id: datasetId || "not returned",
        draft_id: draftId || "not returned",
        object_type_id: objectTypeId || "not returned"
      }} />
      <p role="note">
        Draft <code>{draftId || "(no id)"}</code> is saved but not applied. Generating it did not create
        object type <code>{objectTypeId || "(no type)"}</code>; only Apply draft in Ontology Manager writes.
      </p>
      <button type="button" onClick={onReview}>Review draft in Ontology Manager</button>
    </div>
  );
}

function ProofTrail({ workflow }: { workflow: Pick<WorkflowState, "steps" | "evidence_links"> | Pick<IndustrialWorkflowState, "steps" | "evidence_links"> | null }) {
  const links = workflow?.evidence_links || [];
  return (
    <ol className="proof-trail">
      {(workflow?.steps || []).map((step) => (
        <li key={step.id}>
          <span>{step.label}</span>
          <strong>{step.evidence_id || step.status}</strong>
        </li>
      ))}
      {links.filter((link) => link.id).map((link) => (
        <li key={`${link.kind}-${link.id}`}>
          <span>{link.kind}</span>
          <a href={link.href}>{link.id}</a>
        </li>
      ))}
    </ol>
  );
}
