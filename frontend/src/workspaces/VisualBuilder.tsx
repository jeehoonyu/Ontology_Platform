import {api as researchApi} from "../api";
import { checkDashboard } from "./workshopFields";
import { DashboardEditor, sectionsFor } from "./DashboardEditor";
import { PublishedWorkshop, WorkshopPreview } from "./WorkshopPreview";
import { listProjectDatasets } from "../api/dataMediaApi";
import "@xyflow/react/dist/style.css";
import { SegmentedControl } from "../components/layout/Tabs";
import { Tooltip } from "../components/layout/Tooltip";
import { lazy, Suspense, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Background,
  Controls,
  MiniMap,
  ReactFlow,
  addEdge,
  applyEdgeChanges,
  applyNodeChanges,
  type Connection,
  type Edge,
  type EdgeChange,
  type Node,
  type NodeChange,
  type ReactFlowInstance
} from "@xyflow/react";
import {
  Archive,
  AlignHorizontalSpaceAround,
  Check,
  Copy,
  Eye,
  History,
  Plus,
  Redo2,
  Save,
  Search,
  Send,
  Trash2,
  Undo2
} from "lucide-react";
import { DndContext, closestCenter, useDraggable, useDroppable, type DragEndEvent } from "@dnd-kit/core";
import { SortableContext, arrayMove, verticalListSortingStrategy, useSortable } from "@dnd-kit/sortable";
import { DragHandle, dropPointOf, slotAwareCollision, sortableStyle, useWorkspaceSensors } from "../components/dnd/DragKit";
import { PaneHost, usePaneLayout } from "../components/layout/Pane";
import { Dialog } from "../components/layout/Dialog";
import type { PaneSpec } from "../lib/paneLayout";
import {
  acquireArtifactLease,
  applyArtifactCommands,
  applyCollaborativeCommands,
  artifactCollaborationWebSocketUrl,
  createArtifact,
  getArtifactCollaboration,
  getBuilderCatalog,
  heartbeatArtifactCollaboration,
  joinArtifactCollaboration,
  leaveArtifactCollaboration,
  listArtifacts,
  listArtifactVersions,
  publishArtifact,
  previewArtifact,
  restoreArtifactVersion,
  type ArtifactCollaborationEvent,
  type ArtifactCollaborationSession,
  type ArtifactLease,
  type ArtifactNodeData,
  type ArtifactPreview,
  type ArtifactState,
  type ArtifactType,
  type ArtifactVersion,
  type PlatformArtifact
} from "../api/artifactApi";
import { EmptyState, ErrorBanner, LoadingState, StatusBadge, UnknownResource } from "../components/data/DataDisplay";
import { useRecordRecent } from "../lib/recents";
import { hrefFor, navigate, openResource, useRouteParams, viewOf, type ResourceKind } from "../utils/navigation";
import { CHECK_RESULT, JOB_STATUS, LIFECYCLE, NODE_STATUS, intentOf } from "../components/data/intents";
import { ArtifactReviewPanel, NEW_REVIEW_DRAFT, type ReviewDraft } from "../components/workbench/ArtifactReviewPanel";
import { autoLayout, diffArtifactCommands, duplicateSelection, removeSelection, replaceStateCommand, selectedNodeIds } from "../lib/builderKernel";
import { readStored, writeStored } from "../lib/storage";
import { AgentRuntimePanel, NEW_AGENT_DRAFT, useAgentRun, type AgentDraft } from "./AgentRuntimePanel";

/**
 * The artifact canvases' panes. M7 of GOAL_PANES_2026-09-11: Workshop, AIP Logic,
 * Investigations and Entity Resolution were a fixed three-column grid -- a 238px
 * library, the canvas, a 310px inspector -- with the preview drawer under the
 * canvas, and not one region could be moved, resized or hidden. The widths are
 * the old tracks', so nothing gets narrower by becoming movable.
 */
const VISUAL_PANES: PaneSpec[] = [
  { id: "library", title: "Node library", slot: "left", width: 238 },
  { id: "canvas", title: "Canvas", slot: "center", anchored: true },
  { id: "inspector", title: "Inspector", slot: "right", width: 310 },
  // Not "Preview": the header already has a Preview action, and a pane named the
  // same gave four buttons that answer to it -- Preview, Collapse Preview, Hide
  // Preview, Reorder Preview -- which a screen reader lists without telling apart.
  { id: "drawer", title: "Run results", slot: "bottom" }
];

// The builders whose artifacts have a URL (GOAL_FOUNDATIONS A6): the compiler holds each one this
// screen serves to a row of routes.json.
type BuilderArtifactType = Extract<ArtifactType, ResourceKind>;

const WorkshopStudio = lazy(() => import("./WorkshopStudio"));

interface VisualBuilderProps {
  artifactType: BuilderArtifactType;
  title: string;
  subtitle: string;
}

const LIBRARIES: Record<ArtifactType, Array<{ type: string; label: string; description: string }>> = {
  pipeline: [],
  ontology: [],
  workshop: [
    ["object_table", "Object table", "Browse and select ontology objects"],
    ["metric", "Metric", "Show an operational KPI"],
    ["chart", "Chart", "Visualize grouped or time-series data"],
    ["map", "Map", "Display geometry and operational layers"],
    ["graph", "Graph", "Explore linked objects"],
    ["timeline", "Timeline", "Show temporal object activity"],
    ["filter", "Filter", "Control object or dataset filters"],
    ["form", "Form", "Collect typed user input"],
    ["action", "Action", "Run a governed ontology action"],
    ["risk", "Risk panel", "Explain decision score drivers"],
    ["aip_assist", "AIP Assist", "Provide contextual recommendations"]
  ].map(([type, label, description]) => ({ type, label, description })),
  aip_logic: [
    ["object_query", "Query objects", "Load ontology context"],
    ["function", "Function", "Run deterministic platform logic"],
    ["model", "Model", "Invoke a governed model deployment"],
    ["risk", "Score risk", "Evaluate a decision scorecard"],
    ["scenario", "Run scenario", "Compare before and after impact"],
    ["branch", "Branch", "Route execution from a condition"],
    ["alert", "Create alert", "Evaluate and stage an alert"],
    ["incident", "Create incident", "Open an operational incident"],
    ["runbook", "Run runbook", "Execute deterministic response steps"],
    ["approval", "Request approval", "Pause for human review"],
    ["action", "Propose action", "Stage a governed object mutation"]
  ].map(([type, label, description]) => ({ type, label, description })),
  investigation_graph: [
    ["entity", "Entity", "Pin an ontology object"],
    ["evidence", "Evidence", "Attach a source or observation"],
    ["hypothesis", "Hypothesis", "Track a testable explanation"],
    ["finding", "Finding", "Record a supported conclusion"],
    ["timeline", "Timeline", "Add a temporal evidence lane"],
    ["report", "Report", "Generate an investigation narrative"]
  ].map(([type, label, description]) => ({ type, label, description })),
  platform_graph: [
    ["dataset", "Dataset", "Data asset or import output"],
    ["pipeline", "Pipeline", "Transformation and delivery graph"],
    ["object_type", "Object type", "Ontology semantic type"],
    ["action", "Action", "Governed operational mutation"],
    ["incident", "Incident", "Operational response record"],
    ["model", "Model", "Model objective or deployment"],
    ["report", "Report", "Published evidence artifact"]
  ].map(([type, label, description]) => ({ type, label, description })),
  entity_resolution: [
    ["source", "Source entity", "Entity selected for resolution"],
    ["candidate", "Candidate", "Potential duplicate entity"],
    ["comparison", "Comparison", "Field-level similarity review"],
    ["confidence", "Confidence", "Explain matching score drivers"],
    ["review", "Review gate", "Accept or reject a candidate"],
    ["merge", "Merge", "Stage a governed merge"],
    ["split", "Split", "Restore a merged entity"]
  ].map(([type, label, description]) => ({ type, label, description }))
};

function stateNodes(artifact: PlatformArtifact | undefined): Node<ArtifactNodeData>[] {
  return (artifact?.state?.nodes || []) as Node<ArtifactNodeData>[];
}

function stateEdges(artifact: PlatformArtifact | undefined): Edge[] {
  return (artifact?.state?.edges || []) as Edge[];
}

let pageClientId = "";

// One id per browser, kept across reloads; with storage blocked, one per page.
// `crypto.randomUUID` exists only in secure contexts.
function collaborationClientId(): string {
  const key = "ontology-platform-collaboration-client";
  const existing = readStored(key);
  if (existing) return existing;
  pageClientId ||= typeof crypto.randomUUID === "function"
    ? crypto.randomUUID()
    : `client-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  writeStored(key, pageClientId);
  return pageClientId;
}

type Breakpoint = "desktop" | "tablet" | "mobile";
const BREAKPOINTS: ReadonlyArray<{ id: Breakpoint; label: string }> = [
  { id: "desktop", label: "Desktop" }, { id: "tablet", label: "Tablet" }, { id: "mobile", label: "Mobile" },
];

export function VisualBuilder(props: VisualBuilderProps) {
  const route = useRouteParams(viewOf(props.artifactType));
  if (props.artifactType === "workshop" && route.published) return <PublishedWorkshop id={route.published} />;
  return <ArtifactEditor {...props} />;
}

function ArtifactEditor({ artifactType, title, subtitle }: VisualBuilderProps) {
  const queryClient = useQueryClient();
  const artifacts = useQuery({ queryKey: ["artifacts", artifactType], queryFn: () => listArtifacts(artifactType) });
  // The artifact is the URL's (GOAL_FOUNDATIONS A6). With none named, the newest, derived and
  // never written (evaluator.spec.ts asserts /workspace/entity-resolution$). A named id not in
  // the list is named, never swapped for the newest -- once the list has been asked again, since
  // it is cached for 15 s and an artifact made elsewhere may not be in it yet.
  const view = viewOf(artifactType);
  const requestedId = useRouteParams(view).artifact;
  const artifact = useMemo(() => (requestedId ? artifacts.data?.find((item) => item.id === requestedId) : artifacts.data?.[0]),
    [artifacts.data, requestedId]);
  const [recheckedFor, setRecheckedFor] = useState("");
  useEffect(() => {
    if (!requestedId || artifact || !artifacts.data || artifacts.isFetching || recheckedFor === requestedId) return;
    setRecheckedFor(requestedId);
    void artifacts.refetch();
  }, [requestedId, artifact, artifacts.data, artifacts.isFetching, recheckedFor]);
  const artifactUnknown = Boolean(requestedId) && !artifact && Boolean(artifacts.data)
    && recheckedFor === requestedId && !artifacts.isFetching;
  // The artifact the URL names, once listed, is a recent (GOAL_HOME H5).
  useRecordRecent(artifactType, requestedId && artifact ? requestedId : null, artifact?.display_name || artifact?.id);
  const [nodes, setNodes] = useState<Node<ArtifactNodeData>[]>([]);
  const [edges, setEdges] = useState<Edge[]>([]);
  const [selectedNodeId, setSelectedNodeId] = useState("");
  const [lease, setLease] = useState<ArtifactLease | null>(null);
  const [collaboration, setCollaboration] = useState<ArtifactCollaborationSession | null>(null);
  const [collaborationConflict, setCollaborationConflict] = useState("");
  const [dirty, setDirty] = useState(false);
  const edits = useRef(0);
  function markEdited() {
    edits.current++;
    setDirty(true);
  }
  const [message, setMessage] = useState("");
  const [search, setSearch] = useState("");
  // Typed into a pane and not yet sent, held here because a pane moved to another
  // slot is a new parent and React remounts what it holds: the review panel's comment
  // and proposal title, keyed by the artifact they were typed for, and the AIP Logic
  // agent runtime's choices, instruction and parameters. V12 of GOAL_MOVEMENT_2026-09-12.
  const [reviewDrafts, setReviewDrafts] = useState<Record<string, ReviewDraft>>({});
  const [agentDraft, setAgentDraft] = useState<AgentDraft>(NEW_AGENT_DRAFT);
  const agentRun = useAgentRun();
  // One context for the screen, as the pipeline builder has, because a pane grip
  // and a library entry now share it; "slots" jumps a pane between slots from the
  // keyboard and hands every other drag to dnd-kit's own default.
  const sensors = useWorkspaceSensors("slots");
  const paneState = usePaneLayout(`visual-${artifactType}`, VISUAL_PANES);
  const [instance, setInstance] = useState<ReactFlowInstance<Node<ArtifactNodeData>, Edge> | null>(null);
  // A preview answers the artifact it ran on, and shows under that one only.
  const [loadedPreview, setPreview] = useState<ArtifactPreview | null>(null);
  const preview = loadedPreview && loadedPreview.artifact_id === artifact?.id &&
    (artifactType !== "workshop" || (!dirty && loadedPreview.revision === artifact.current_revision)) ? loadedPreview : null;
  const workshop = artifactType === "workshop";
  // Only frame a graph on open. Changing fitView after the first save would
  // reframe the next drop and move the card away from the pointer.
  const fitOnOpen = useMemo(() => Boolean(artifact?.state.nodes.length), [artifact?.id]);
  const [dashboard, setDashboard] = useState<ArtifactState["dashboard"]>();
  const [studio, setStudio] = useState(false);
  const [arranging, setArranging] = useState(false);
  const [publishing, setPublishing] = useState(false);
  // Restoring a version replaces the draft on one click. The chosen version waits
  // here until the confirmation dialog names both revisions.
  const [pendingRestore, setPendingRestore] = useState<ArtifactVersion | null>(null);
  const [restoring, setRestoring] = useState(false);
  const [restoreError, setRestoreError] = useState("");
  const [live, setLive] = useState<PlatformArtifact | null>(null);
  const [ghost, setGhost] = useState<{ x: number; y: number; zoom: number; label: string } | null>(null);
  const [snap, setSnap] = useState(true);
  const [marquee, setMarquee] = useState(false);
  const datasets = useQuery({
    queryKey: ["workshop-datasets", artifact?.project_id],
    queryFn: () => listProjectDatasets(artifact!.project_id),
    enabled: workshop && !!artifact
  });
  const binding = String(nodes.find(node => node.data.workshopDataset)?.data.workshopDataset || "");
  const [breakpoint, setBreakpoint] = useState<Breakpoint>("desktop");
  const undoStack = useRef<Array<{ nodes: Node<ArtifactNodeData>[]; edges: Edge[]; dashboard?: ArtifactState["dashboard"] }>>([]);
  // The node and box the last Inspector edit changed, while edits to it keep coming. Any
  // other entry, an Undo or a Redo ends the run, so the next keystroke starts a new one.
  const editing = useRef("");
  const redoStack = useRef<Array<{ nodes: Node<ArtifactNodeData>[]; edges: Edge[]; dashboard?: ArtifactState["dashboard"] }>>([]);
  const hydratedArtifact = useRef("");
  const clipboard = useRef<{ nodes: Node<ArtifactNodeData>[]; edges: Edge[] } | null>(null);
  const dirtyRef = useRef(false);
  const selectionRef = useRef<string[]>([]);
  // The node drag in progress on the canvas, and everything needed to take it
  // back: the arrangement before it, the redo history its history entry cleared,
  // and whether the artifact had unsaved changes. V4 and V5 of GOAL_MOVEMENT.
  const nodeDrag = useRef<{
    nodes: Node<ArtifactNodeData>[];
    edges: Edge[];
    redo: Array<{ nodes: Node<ArtifactNodeData>[]; edges: Edge[]; dashboard?: ArtifactState["dashboard"] }>;
    dirty: boolean;
    cancelled: boolean;
  } | null>(null);
  const catalog = useQuery({
    queryKey: ["builder-catalog", artifactType],
    queryFn: () => getBuilderCatalog(artifactType),
    enabled: ["pipeline", "ontology", "workshop", "aip_logic"].includes(artifactType),
    retry: false
  });
  const catalogLibrary = catalog.data?.nodes || LIBRARIES[artifactType] || [];
  const library = catalogLibrary.filter((item) => item.label.toLowerCase().includes(search.toLowerCase()));

  const versions = useQuery({
    queryKey: ["artifact-versions", artifact?.id],
    queryFn: () => listArtifactVersions(artifact!.id),
    enabled: Boolean(artifact)
  });

  const collaborators = useQuery({
    queryKey: ["artifact-collaboration", artifact?.id],
    queryFn: () => getArtifactCollaboration(artifact!.id),
    enabled: Boolean(artifact && collaboration),
    refetchInterval: 4_000
  });

  useEffect(() => {
    dirtyRef.current = dirty;
  }, [dirty]);

  useEffect(() => {
    selectionRef.current = selectedNodeIds(nodes);
  }, [nodes]);

  useEffect(() => {
    if (!artifact || !collaborators.data || collaborators.data.lock_version <= artifact.lock_version) return;
    if (dirtyRef.current) {
      setCollaborationConflict("A newer shared revision is available while you have local changes.");
    } else {
      queryClient.invalidateQueries({ queryKey: ["artifacts", artifactType] });
      queryClient.invalidateQueries({ queryKey: ["artifact-versions", artifact.id] });
    }
  }, [artifact, artifactType, collaborators.data?.lock_version, queryClient]);

  useEffect(() => {
    if (!artifact || hydratedArtifact.current === `${artifact.id}:${artifact.current_revision}`) return;
    if (dirtyRef.current && hydratedArtifact.current.startsWith(`${artifact.id}:`)) {
      setCollaborationConflict("A newer shared revision is available. Reload it or finish resolving your local changes before saving.");
      return;
    }
    if (!hydratedArtifact.current.startsWith(`${artifact.id}:`)) {
      // Another artifact (the picker, Back or Forward: GOAL_FOUNDATIONS A6) starts with nothing
      // to undo. One artifact's history undone on another would write its graph there, and
      // autosave would send it.
      undoStack.current = [];
      redoStack.current = [];
      editing.current = "";
      nodeDrag.current = null;
      setStudio(false);
      setArranging(false);
      setLive(null);
      setMessage("");
    }
    setDashboard(artifact.state.dashboard);
    setNodes(stateNodes(artifact));
    setEdges(stateEdges(artifact));
    setDirty(false);
    setSelectedNodeId("");
    setCollaborationConflict("");
    hydratedArtifact.current = `${artifact.id}:${artifact.current_revision}`;
  }, [artifact]);

  useEffect(() => {
    if (!artifact) return;
    let active = true;
    setCollaboration(null);
    setLease(null);
    joinArtifactCollaboration(artifact.id, collaborationClientId())
      .then((session) => {
        if (active) setCollaboration(session);
      })
      .catch(async (collaborationError) => {
        try {
          const fallbackLease = await acquireArtifactLease(artifact.id);
          if (active) {
            setLease(fallbackLease);
            setMessage("Live collaboration is unavailable. Editing is using a temporary exclusive lease.");
          }
        } catch {
          if (active) setMessage(collaborationError instanceof Error ? collaborationError.message : String(collaborationError));
        }
      });
    return () => {
      active = false;
    };
  }, [artifact?.id]);

  useEffect(() => {
    if (!artifact || !collaboration) return;
    const heartbeat = () => heartbeatArtifactCollaboration(
      artifact.id,
      collaboration.participant_token,
      selectionRef.current
    ).then(() => queryClient.invalidateQueries({ queryKey: ["artifact-collaboration", artifact.id] })).catch(() => undefined);
    heartbeat();
    const timer = window.setInterval(heartbeat, 20_000);
    return () => {
      window.clearInterval(timer);
      leaveArtifactCollaboration(artifact.id, collaboration.participant_token).catch(() => undefined);
    };
  }, [artifact?.id, collaboration?.participant_token, queryClient]);

  // Tell the others what is selected as soon as it changes, not at the next
  // twenty-second heartbeat. M6 of GOAL_PANES_2026-09-11: a held-by badge that
  // arrives twenty seconds after someone picked a node up arrives after the
  // conflict it exists to prevent.
  const selectionKey = selectedNodeIds(nodes).join(",");
  useEffect(() => {
    if (!artifact || !collaboration) return;
    const timer = window.setTimeout(() => {
      heartbeatArtifactCollaboration(artifact.id, collaboration.participant_token, selectionRef.current)
        .then(() => queryClient.invalidateQueries({ queryKey: ["artifact-collaboration", artifact.id] }))
        .catch(() => undefined);
    }, 300);
    return () => window.clearTimeout(timer);
  }, [selectionKey, artifact?.id, collaboration?.participant_token, queryClient]);

  useEffect(() => {
    if (!artifact || !collaboration) return;
    let active = true;
    let socket: WebSocket | null = null;
    let reconnectTimer = 0;
    let reconnectAttempt = 0;
    let cursor = collaboration.event_cursor;
    const receive = (event: ArtifactCollaborationEvent) => {
      queryClient.invalidateQueries({ queryKey: ["artifact-collaboration", artifact.id] });
      if (event.event_type.startsWith("comment.")) queryClient.invalidateQueries({ queryKey: ["artifact-comments", artifact.id] });
      if (event.event_type.startsWith("proposal.")) queryClient.invalidateQueries({ queryKey: ["artifact-proposals", artifact.id] });
      if (event.participant_id === collaboration.participant.id) return;
      if (["artifact.commands", "artifact.revision", "artifact.published", "artifact.restored"].includes(event.event_type)) {
        if (dirtyRef.current) {
          setCollaborationConflict(`${event.actor} updated this artifact while you have local changes.`);
        } else {
          queryClient.invalidateQueries({ queryKey: ["artifacts", artifactType] });
          queryClient.invalidateQueries({ queryKey: ["artifact-versions", artifact.id] });
        }
      }
    };
    const connect = () => {
      if (!active) return;
      socket = new WebSocket(artifactCollaborationWebSocketUrl(artifact.id, cursor));
      socket.onopen = () => {
        reconnectAttempt = 0;
        setMessage("Live collaboration connected.");
      };
      socket.onmessage = (raw) => {
        const envelope = JSON.parse(String(raw.data)) as {
          type: string;
          cursor?: number;
          event?: ArtifactCollaborationEvent;
        };
        if (typeof envelope.cursor === "number") cursor = Math.max(cursor, envelope.cursor);
        if (envelope.type === "event" && envelope.event) receive(envelope.event);
      };
      socket.onerror = () => setMessage("Live updates disconnected. Reconnecting automatically...");
      socket.onclose = () => {
        if (!active) return;
        const delay = Math.min(5_000, 250 * (2 ** reconnectAttempt));
        reconnectAttempt += 1;
        reconnectTimer = window.setTimeout(connect, delay);
      };
    };
    connect();
    return () => {
      active = false;
      window.clearTimeout(reconnectTimer);
      socket?.close();
    };
  }, [artifact?.id, artifactType, collaboration?.participant.id, collaboration?.event_cursor, queryClient]);

  const createMutation = useMutation({
    mutationFn: () => createArtifact(artifactType, `${title} draft`),
    // Where the user was when they asked: if they have gone elsewhere by the time the draft
    // exists, it is not opened over their choice.
    onMutate: () => ({ askedAt: window.location.pathname + window.location.search }),
    onSuccess: async (created, _variables, context) => {
      // In the list before its URL, so a new draft is never read as unknown.
      queryClient.setQueryData<PlatformArtifact[]>(["artifacts", artifactType], (items = []) => [created, ...items.filter((item) => item.id !== created.id)]);
      if (window.location.pathname + window.location.search === context?.askedAt) openResource(artifactType, created.id);
      await queryClient.invalidateQueries({ queryKey: ["artifacts", artifactType] });
    }
  });

  const saveMutation = useMutation({
    mutationFn: async ({ reason }: { reason: string }) => {
      if (!artifact) throw new Error("Select an artifact before saving.");
      const replacement = replaceStateCommand(nodes, edges, workshop ? { ...artifact.state, dashboard } : artifact.state);
      if (collaboration) {
        const commands = workshop && JSON.stringify(dashboard) !== JSON.stringify(artifact.state.dashboard)
          ? [replacement] : diffArtifactCommands(artifact.state, nodes, edges);
        if (!commands.length) return artifact;
        return applyCollaborativeCommands(artifact, collaboration.participant_token, commands, reason);
      }
      if (!lease) throw new Error("The editor is not connected. Wait for collaboration or an editing lease.");
      return applyArtifactCommands(artifact, [replacement], lease.token, reason);
    },
    onMutate: () => edits.current,
    onSuccess: async (saved, _variables, atSave) => {
      if (hydratedArtifact.current.startsWith(`${saved.id}:`)) {
        setDirty(edits.current !== atSave);
        setMessage(`Saved revision ${saved.current_revision}`);
        setCollaborationConflict("");
        hydratedArtifact.current = `${saved.id}:${saved.current_revision}`;
      }
      queryClient.setQueryData<PlatformArtifact[]>(["artifacts", artifactType], (current = []) => current.map((item) => item.id === saved.id ? saved : item));
      await queryClient.invalidateQueries({ queryKey: ["artifact-versions", saved.id] });
    },
    onError: (error) => {
      const detail = error instanceof Error ? error.message : String(error);
      if (collaboration) setCollaborationConflict(`Your changes overlap a newer shared edit. ${detail}`);
      setMessage(detail);
    }
  });

  const previewMutation = useMutation({
    mutationFn: () => {
      if (!artifact) throw new Error("Select an artifact before previewing.");
      return previewArtifact(artifact.id);
    },
    onSuccess: (result) => {
      setPreview(result);
      // The endpoint returns a structural response without executing nodes. Say
      // that for Workshop; the real Preview above renders the page with data.
      setMessage(workshop
        ? `Structure check completed in ${result.metrics.duration_ms} ms. Nothing ran.`
        : `Preview completed in ${result.metrics.duration_ms} ms`);
    },
    onError: (error) => setMessage(error instanceof Error ? error.message : String(error))
  });

  useEffect(() => {
    if (!dirty || !artifact || (!collaboration && !lease) || collaborationConflict || saveMutation.isPending) return;
    const timer = window.setTimeout(() => saveMutation.mutate({ reason: "Autosaved visual edit" }), 1200);
    return () => window.clearTimeout(timer);
  }, [dirty, nodes, edges, artifact?.id, artifact?.lock_version, collaboration?.participant_token, lease?.token, collaborationConflict, saveMutation.isPending]);

  async function addResearch(){
    try{
      const {version}=await researchApi<{version:string}>("/financial/research");
      addMarketTemplate(version);
    }catch{setMessage("Publish a research snapshot before adding these widgets.")}
  }

  function addMarketTemplate(researchVersion?:string){
    const prefix=crypto.randomUUID();
    const kinds=researchVersion?["risk","position"]:["price","sentiment","coverage","forecast","news","graph"];
    const titles=researchVersion?["Portfolio risk","Position evidence"]:["Closing prices","Company sentiment","Archive coverage","Forecast comparison","Financial news","Company graph and earnings"];
    const top=Math.max(0,...nodes.map(n=>n.position.y+200));
    const added=kinds.map((kind,i)=>({id:prefix+"-"+kind,position:{x:80+300*(i%2),y:top+190*Math.floor(i/2)},
      data:{nodeType:"metric",marketKind:kind,researchVersion,label:titles[i]}}));
    const groups=(researchVersion?["Research"]:["Market signals","Evidence"]).map((name,index)=>{
      const items=added.filter((_,i)=>index===0?i<4:i>=4).map(n=>n.id);
      return {id:prefix+index,name,width:12,height:180,items,
        boxes:items.map((i,j)=>({i,x:index?0:6*(j%2),y:index?j*9:Math.floor(j/2)*9,w:index?12:6,h:index&&j?15:9}))};
    });
    snapshot();
    setNodes([...nodes,...added]);
    setDashboard([...(nodes.length?sectionsFor(nodes,dashboard):[]),...groups]);
    markEdited();
    setStudio(true);
  }

  function snapshot() {
    editing.current = "";
    undoStack.current.push({ nodes: structuredClone(nodes), edges: structuredClone(edges), dashboard });
    if (undoStack.current.length > 50) undoStack.current.shift();
    redoStack.current = [];
  }

  /**
   * A node move is one history entry, taken when the drag starts.
   *
   * V4 of `GOAL_MOVEMENT_2026-09-12.md`. This snapshotted on every `position`
   * change, and xyflow emits one for each grid step a drag crosses, so a single
   * move measured eight Undo presses to take back -- and six ordinary drags pushed
   * the oldest real edit out of a fifty-entry history. While a drag is live its
   * position changes are the drag itself, not edits of their own.
   *
   * A position change with no drag in progress -- a node nudged from the
   * keyboard -- is still an edit, and still records one entry.
   */
  function changeNodes(changes: NodeChange<Node<ArtifactNodeData>>[]) {
    const drag = nodeDrag.current;
    // After Escape, xyflow keeps reporting the drag it still believes in until
    // the pointer is released. Those moves are discarded, not applied.
    const kept = drag?.cancelled ? changes.filter((change) => change.type !== "position") : changes;
    const persistent = kept.some((change) => change.type === "add" || change.type === "remove"
      || (change.type === "position" && !drag));
    if (persistent) snapshot();
    if (kept.length) setNodes((current) => applyNodeChanges(kept, current));
    if (persistent) markEdited();
  }

  function startNodeDrag() {
    nodeDrag.current = {
      nodes: structuredClone(nodes),
      edges: structuredClone(edges),
      redo: [...redoStack.current],
      dirty,
      cancelled: false
    };
    snapshot();
  }

  function stopNodeDrag() {
    const drag = nodeDrag.current;
    nodeDrag.current = null;
    if (drag && !drag.cancelled) markEdited();
  }

  /**
   * Escape during a node drag puts everything back and records nothing.
   *
   * V5 of `GOAL_MOVEMENT_2026-09-12.md`. xyflow has no cancel of its own: measured
   * (120, 100) -> (192, 128) during a live drag, and it stayed there after Escape,
   * where the autosave would have written it into a revision. The canvas is
   * controlled, so restoring the nodes is enough to move them back; the history
   * entry the drag took is removed and the redo history it cleared is returned.
   */
  function cancelNodeDrag() {
    const drag = nodeDrag.current;
    if (!drag || drag.cancelled) return false;
    drag.cancelled = true;
    undoStack.current.pop();
    redoStack.current = drag.redo;
    setNodes(drag.nodes);
    setEdges(drag.edges);
    setDirty(drag.dirty);
    return true;
  }

  function changeEdges(changes: EdgeChange<Edge>[]) {
    const persistent = changes.some((change) => change.type === "add" || change.type === "remove" || change.type === "replace");
    if (persistent) snapshot();
    setEdges((current) => applyEdgeChanges(changes, current));
    if (persistent) markEdited();
  }

  function connect(connection: Connection) {
    snapshot();
    setEdges((current) => addEdge({ ...connection, id: crypto.randomUUID() }, current));
    markEdited();
  }

  function addNode(nodeType: string, position?: { x: number; y: number }) {
    const item = catalogLibrary.find((entry) => entry.type === nodeType);
    if (!item) return;
    snapshot();
    const id = `${nodeType}_${crypto.randomUUID().slice(0, 8)}`;
    type FieldDefinition = { label?: string; type?: string; required?: boolean; options?: string[]; default?: unknown };
    const schema = ("configuration_schema" in item ? item.configuration_schema : undefined) as { properties?: Record<string, FieldDefinition> } | undefined;
    const properties = schema?.properties || {};
    setNodes((current) => [...current, {
      id,
      position: position || { x: 120 + current.length * 28, y: 100 + current.length * 28 },
      data: {
        ...(workshop && binding ? { workshopDataset: binding } : {}),
        label: item.label,
        description: item.description,
        nodeType,
        configurationSchemaVersion: 1,
        fields: Object.entries(properties).map(([name, definition]) => ({
          id: crypto.randomUUID(), name, label: definition.label || name.replace(/_/g, " "),
          value: definition.default == null ? "" : String(definition.default), type: definition.type || "string",
          required: Boolean(definition.required), options: definition.options
        }))
      },
      className: `visual-node visual-node-${nodeType}`
    }]);
    setSelectedNodeId(id);
    markEdited();
  }

  function dropLibraryNode(event: DragEndEvent) {
    const nodeType = String(event.active.id).replace("library:", "");
    if (event.over?.id !== "visual-canvas" || !instance) return;
    const point = dropPointOf(event);
    if (!point) return;
    const position = instance.screenToFlowPosition(point);
    addNode(nodeType, workshop ? { x: position.x - 95, y: position.y - 32 } : position);
  }

  function undo() {
    editing.current = "";
    const previous = undoStack.current.pop();
    if (!previous) return;
    redoStack.current.push({ nodes: structuredClone(nodes), edges: structuredClone(edges), dashboard });
    setDashboard(previous.dashboard);
    setNodes(previous.nodes);
    setEdges(previous.edges);
    markEdited();
  }

  function redo() {
    editing.current = "";
    const next = redoStack.current.pop();
    if (!next) return;
    undoStack.current.push({ nodes: structuredClone(nodes), edges: structuredClone(edges), dashboard });
    setDashboard(next.dashboard);
    setNodes(next.nodes);
    setEdges(next.edges);
    markEdited();
  }

  function updateSelected(data: ArtifactNodeData) {
    // One entry for a run of edits to one box. Each keystroke used to take its own, so typing
    // a twelve-letter name took twelve presses of Undo to take back, and a fifty-entry history
    // held the last fifty letters typed rather than the last fifty edits.
    const box = editedBox(nodes.find((node) => node.id === selectedNodeId)?.data, data);
    const run = box ? `${selectedNodeId}:${box}` : "";
    if (!run || run !== editing.current) snapshot();
    editing.current = run;
    setNodes((current) => current.map((node) => node.id === selectedNodeId ? { ...node, data } : node));
    markEdited();
  }

  function duplicateNodes(ids = selectedNodeIds(nodes).length ? selectedNodeIds(nodes) : selectedNodeId ? [selectedNodeId] : []) {
    if (!ids.length) return;
    snapshot();
    const next = duplicateSelection({ nodes, edges }, ids);
    setNodes(next.nodes);
    setEdges(next.edges);
    setSelectedNodeId(next.nodes.find((node) => node.selected)?.id || "");
    markEdited();
  }

  function deleteSelection() {
    const nodeIds = selectedNodeIds(nodes).length ? selectedNodeIds(nodes) : selectedNodeId ? [selectedNodeId] : [];
    const edgeIds = edges.filter((edge) => edge.selected).map((edge) => edge.id);
    if (!nodeIds.length && !edgeIds.length) return;
    snapshot();
    const next = removeSelection({ nodes, edges }, nodeIds, edgeIds);
    setNodes(next.nodes);
    setEdges(next.edges);
    setSelectedNodeId("");
    markEdited();
  }

  function copySelection() {
    const ids = new Set(selectedNodeIds(nodes).length ? selectedNodeIds(nodes) : selectedNodeId ? [selectedNodeId] : []);
    if (!ids.size) return;
    clipboard.current = {
      nodes: structuredClone(nodes.filter((node) => ids.has(node.id))),
      edges: structuredClone(edges.filter((edge) => ids.has(edge.source) && ids.has(edge.target)))
    };
    setMessage(`${ids.size} node${ids.size === 1 ? "" : "s"} copied`);
  }

  function pasteSelection() {
    if (!clipboard.current) return;
    const source = clipboard.current;
    const idMap = new Map<string, string>();
    const pastedNodes = source.nodes.map((node) => {
      const id = `${node.data.nodeType}_${crypto.randomUUID().slice(0, 8)}`;
      idMap.set(node.id, id);
      return { ...structuredClone(node), id, selected: true, position: { x: node.position.x + 48, y: node.position.y + 48 } };
    });
    const pastedEdges = source.edges.map((edge) => ({
      ...structuredClone(edge), id: `edge_${crypto.randomUUID().slice(0, 10)}`,
      source: idMap.get(edge.source)!, target: idMap.get(edge.target)!, selected: false
    }));
    setNodes((current) => [...current.map((node) => ({ ...node, selected: false })), ...pastedNodes]);
    setEdges((current) => [...current, ...pastedEdges]);
    setSelectedNodeId(pastedNodes[0]?.id || "");
    markEdited();
  }

  function layoutNodes() {
    snapshot();
    setNodes((current) => autoLayout(current));
    markEdited();
    window.setTimeout(() => instance?.fitView({ padding: 0.2, duration: 300 }), 0);
  }

  useEffect(() => {
    function handleKeyboard(event: KeyboardEvent) {
      if (event.key === "Escape" && cancelNodeDrag()) {
        event.preventDefault();
        return;
      }
      const target = event.target as HTMLElement | null;
      if (target?.closest("input, textarea, select, [contenteditable='true']")) return;
      // A key pressed in a dialog over the canvas (Quicksearch's rows, a chip) is the dialog's.
      if (target?.closest('[role="dialog"][aria-modal="true"]')) return;
      const modifier = event.ctrlKey || event.metaKey;
      if (modifier && event.key.toLowerCase() === "z") {
        event.preventDefault();
        event.shiftKey ? redo() : undo();
      } else if (modifier && event.key.toLowerCase() === "y") {
        event.preventDefault();
        redo();
      } else if (modifier && event.key.toLowerCase() === "c") {
        event.preventDefault();
        copySelection();
      } else if (modifier && event.key.toLowerCase() === "v") {
        event.preventDefault();
        snapshot();
        pasteSelection();
      } else if (modifier && event.key.toLowerCase() === "d") {
        event.preventDefault();
        duplicateNodes();
      } else if (event.key === "Delete" || event.key === "Backspace") {
        event.preventDefault();
        deleteSelection();
      }
    }
    window.addEventListener("keydown", handleKeyboard);
    return () => window.removeEventListener("keydown", handleKeyboard);
  }, [nodes, edges, selectedNodeId]);

  const selectedNode = nodes.find((node) => node.id === selectedNodeId);

  // Who else is holding each node, from their heartbeat selection. M6 of
  // GOAL_PANES_2026-09-11: collaboration rebases non-overlapping edits and returns
  // 409 on overlap, and nothing showed that someone else had a node until the
  // 409 arrived. No lock: this only makes the overlap visible before it happens.
  const heldBy = useMemo(() => {
    const names = new Map<string, string[]>();
    for (const participant of collaborators.data?.participants || []) {
      if (participant.id === collaboration?.participant.id) continue;
      for (const id of participant.selection || []) names.set(id, [...(names.get(id) || []), participant.display_name]);
    }
    return names;
  }, [collaborators.data?.participants, collaboration?.participant.id]);
  // What the canvas draws. The badge lives on this copy only, so it never reaches
  // the artifact's state, its command diff, or a saved revision.
  const flowNodes = useMemo(() => heldBy.size ? nodes.map((node) => {
    const holders = heldBy.get(node.id);
    if (!holders) return node;
    return {
      ...node,
      className: `${node.className || ""} held-by-other`,
      domAttributes: { title: `Selected by ${holders.join(", ")}`, "data-held-by": holders.join(", ") } as Node["domAttributes"]
    };
  }) : nodes, [nodes, heldBy]);
  const pendingCommands = !artifact ? [] : workshop && JSON.stringify(dashboard) !== JSON.stringify(artifact.state.dashboard)
    ? [replaceStateCommand(nodes, edges, { ...artifact.state, dashboard })]
    : diffArtifactCommands(artifact.state, nodes, edges);

  if (artifacts.isLoading) return <LoadingState label={`Loading ${title} artifacts...`} />;
  if (artifacts.error) return <ErrorBanner message={artifacts.error instanceof Error ? artifacts.error.message : String(artifacts.error)} />;
  if (requestedId && !artifact) return artifactUnknown ? (
    <section className="visual-builder-empty">
      <UnknownResource noun={`${title} artifact`} id={requestedId}
        action={<button type="button" onClick={() => navigate(view)}>Open the newest</button>} />
    </section>
  ) : <LoadingState label={`Loading ${title} artifacts...`} />;
  if (!artifact) return (
    <section className="visual-builder-empty">
      <EmptyState title={`No ${title} artifact`} description="Create a versioned draft to start building visually." />
      <button onClick={() => createMutation.mutate()} disabled={createMutation.isPending}><Plus size={16} /> Create draft</button>
    </section>
  );

  return (
    <section className="visual-builder-shell">
      {workshop && studio && <Suspense fallback={<p>Opening studio…</p>}>
        <WorkshopStudio key={artifact.id} artifact={{ ...artifact, state: { ...artifact.state, nodes, dashboard } }}
          assets={datasets.data || []} close={() => setStudio(false)} apply={(sections,bindings) => {
            snapshot();
            setNodes(old=>old.map(n=>n.id in bindings?{...n,data:{...n.data,marketSymbol:bindings[n.id]}}:n));
            setDashboard(sections);
            markEdited();
            setStudio(false);
          }} />
      </Suspense>}
      {workshop && arranging && <DashboardEditor nodes={nodes} sections={dashboard} assets={datasets.data || []}
        close={() => setArranging(false)} apply={(sections, settings) => {
          snapshot();
          setDashboard(sections);
          setNodes(current => current.map(node => ({ ...node, data: { ...node.data, ...settings[node.id] } })));
          markEdited();
          setArranging(false);
        }} />}
      {workshop && live?.id === artifact.id && <WorkshopPreview artifact={live} close={() => setLive(null)} />}
      <header className="visual-builder-header">
        <div>
          <span className="eyebrow">Visual builder</span>
          <h1>{title}</h1>
          <p>{subtitle}</p>
        </div>
        <div className="visual-builder-actions">
          <select aria-label={`${title} artifact`} value={artifact.id} onChange={(event) => openResource(artifactType, event.target.value)}>
            {(artifacts.data || []).map((item) => <option value={item.id} key={item.id}>{item.display_name}</option>)}
          </select>
          <div className="collaboration-presence" aria-label={`${collaborators.data?.participants.length || 0} active editors`}>
            {(collaborators.data?.participants || []).map((participant) => (
              <span
                className="collaboration-avatar"
                style={{ backgroundColor: participant.color }}
                title={`${participant.display_name}${participant.id === collaboration?.participant.id ? " (you)" : ""}`}
                key={participant.id}
              >{participant.display_name.slice(0, 1).toUpperCase()}</span>
            ))}
            <small>{collaboration ? `${collaborators.data?.participants.length || 1} editing` : lease ? "Exclusive edit" : "Connecting"}</small>
          </div>
          <StatusBadge value={dirty ? "UNSAVED" : saveMutation.isPending ? "SAVING" : artifact.status} intent={intentOf(LIFECYCLE, dirty ? "UNSAVED" : saveMutation.isPending ? "SAVING" : artifact.status)} />
          <button title="Undo" aria-label="Undo" onClick={undo} disabled={!undoStack.current.length}><Undo2 size={16} /></button>
          <button title="Redo" aria-label="Redo" onClick={redo} disabled={!redoStack.current.length}><Redo2 size={16} /></button>
          <Tooltip content="Auto-layout nodes" placement="bottom"><button onClick={layoutNodes}><AlignHorizontalSpaceAround size={16} /> Layout</button></Tooltip>
          {artifactType === "workshop" ? <SegmentedControl className="builder-breakpoint-control" label="Workshop breakpoint" value={breakpoint} onChange={setBreakpoint} options={BREAKPOINTS} /> : null}
          {workshop && <>
            <button onClick={() => setArranging(true)}>Dashboard</button>
            <button onClick={() => setStudio(true)}>Live Studio</button>
            <button onClick={()=>addMarketTemplate()}>Add financial template</button>
            <button onClick={()=>void addResearch()}>Add research widgets</button>
            {artifact.published_revision && <a className="ws-open" href={hrefFor(view, { published: artifact.id })} target="_blank" rel="noreferrer">Open published</a>}
            <select aria-label="Bind data" value={binding} disabled={!nodes.some(n=>!n.data.marketKind) || datasets.isError}
              onChange={event => {
                const workshopDataset = event.target.value;
                snapshot();
                setNodes(current => current.map(node => node.data.marketKind?node:({ ...node, data: { ...node.data, workshopDataset } })));
                markEdited();
              }}>
              <option value="">{datasets.isError ? "Cannot load datasets" : !nodes.length ? "Add a widget first" : "Bind data"}</option>
              {datasets.data?.map(asset => <option key={asset.id} value={asset.id}>{asset.display_name}</option>)}
            </select>
            <button title={marquee ? "Switch to panning" : "Switch to rectangle selection"}
              onClick={() => setMarquee(!marquee)}>{marquee ? "Select" : "Pan"}</button>
            <button aria-pressed={snap} onClick={() => setSnap(!snap)}>Snap</button>
            <button disabled={saveMutation.isPending || !!collaborationConflict} onClick={async () => {
              try {
                const before = edits.current;
                const saved = dirty ? await saveMutation.mutateAsync({ reason: "Save before preview" }) : artifact;
                if (before === edits.current) setLive(saved);
                else setMessage("The draft changed while saving. Preview again to include your edits.");
              } catch { /* saveMutation displays the error */ }
            }}><Eye size={16} /> Preview</button>
          </>}
          <button onClick={() => previewMutation.mutate()} disabled={previewMutation.isPending || (workshop && (dirty || saveMutation.isPending))}><Eye size={16} /> {previewMutation.isPending ? "Running" : workshop ? "Validate graph" : "Preview"}</button>
          <button onClick={() => saveMutation.mutate({ reason: "Manual save" })} disabled={!dirty || saveMutation.isPending}><Save size={16} /> Save</button>
          <button className="primary-action" disabled={publishing || saveMutation.isPending || !!collaborationConflict}
            onClick={async () => {
              setPublishing(true);
              try {
                const before = edits.current;
                const current = dirty ? await saveMutation.mutateAsync({ reason: "Save before publish" }) : artifact;
                if (before !== edits.current) throw new Error("Draft changed while saving. Review and publish again.");
                if (workshop) {
                  const assets = current.state.nodes.some(n=>!n.data.marketKind) ? await listProjectDatasets(current.project_id) : [];
                  checkDashboard(current.state, assets);
                  if (before !== edits.current) throw new Error("Draft changed during validation. Review and publish again.");
                }
                const published = await publishArtifact(current);
                queryClient.setQueryData<PlatformArtifact[]>(["artifacts", artifactType], (items = []) => items.map((item) => item.id === published.id ? published : item));
                void queryClient.invalidateQueries({ queryKey: ["artifact-versions", published.id] });
                setMessage(`Published revision ${published.published_revision}`);
              } catch (error) {
                setMessage(error instanceof Error ? error.message : String(error));
              } finally {
                setPublishing(false);
              }
            }}><Send size={16} /> {publishing ? "Publishing…" : "Publish"}</button>
        </div>
      </header>
      {message ? <div className="operation-message" role="status">{message}<button aria-label="Dismiss message" onClick={() => setMessage("")}>×</button></div> : null}
      {pendingRestore ? (
        <Dialog
          className="restore-confirm"
          label={`Restore revision ${pendingRestore.revision}?`}
          onClose={() => { if (!restoring) { setPendingRestore(null); setRestoreError(""); } }}
        >
          <header className="restore-confirm-header">
            <StatusBadge value="RESTORE" intent="warning" />
            <h2>Restore revision {pendingRestore.revision}?</h2>
          </header>
          <p>
            The draft currently holds revision {artifact.current_revision}. Restoring replaces it with
            the state saved in revision {pendingRestore.revision}
            {pendingRestore.message ? ` (“${pendingRestore.message}”)` : ""}. The current revision stays in history.
          </p>
          {restoreError ? <p className="inline-form-error" role="alert">{restoreError}</p> : null}
          <div className="button-row">
            <button type="button" onClick={() => { setPendingRestore(null); setRestoreError(""); }} disabled={restoring}>Cancel</button>
            <button
              type="button"
              className="primary"
              disabled={restoring}
              onClick={async () => {
                setRestoring(true);
                setRestoreError("");
                try {
                  const restored = await restoreArtifactVersion(artifact.id, pendingRestore.revision);
                  queryClient.setQueryData<PlatformArtifact[]>(["artifacts", artifactType], (items = []) => items.map((item) => item.id === restored.id ? restored : item));
                  await queryClient.invalidateQueries({ queryKey: ["artifact-versions", artifact.id] });
                  setMessage(`Restored revision ${pendingRestore.revision}.`);
                  setPendingRestore(null);
                } catch (error) {
                  // The dialog stays open with the reason; the draft and the version
                  // list are unchanged until the server confirms.
                  setRestoreError(error instanceof Error ? error.message : String(error));
                } finally {
                  setRestoring(false);
                }
              }}
            >
              {restoring ? "Restoring..." : `Restore revision ${pendingRestore.revision}`}
            </button>
          </div>
        </Dialog>
      ) : null}
      {collaborationConflict ? (
        <div className="collaboration-conflict" role="alert">
          <div><strong>Shared edit needs review</strong><span>{collaborationConflict}</span></div>
          <button onClick={async () => {
            setDirty(false);
            dirtyRef.current = false;
            setCollaborationConflict("");
            hydratedArtifact.current = "";
            await queryClient.invalidateQueries({ queryKey: ["artifacts", artifactType] });
          }}>Reload shared revision</button>
        </div>
      ) : null}
      <div className="visual-builder-panes">
        <DndContext sensors={sensors} collisionDetection={slotAwareCollision}
          onDragMove={event => {
            if (!workshop || !instance || !String(event.active.id).startsWith("library:")) return;
            const point = dropPointOf(event);
            const target = event.over;
            if (!point || target?.id !== "visual-canvas") return setGhost(null);
            const center = instance.flowToScreenPosition(instance.screenToFlowPosition(point));
            const zoom = instance.getZoom();
            setGhost({ x: center.x - target.rect.left - 95 * zoom, y: center.y - target.rect.top - 32 * zoom,
              zoom, label: String(event.active.id).slice(8).replaceAll("_", " ") });
          }}
          onDragCancel={() => setGhost(null)}
          onDragEnd={(event) => {
          setGhost(null);
          // A pane move stops here; anything else is a library node onto the canvas.
          if (paneState.handleDragEnd(event)) return;
          dropLibraryNode(event);
        }}>
        <PaneHost state={paneState} render={(pane) => {
          if (pane === "library") return (
        <div className="visual-library">
          <div className="search-field"><Search size={15} /><input aria-label="Search node library" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search tools" /></div>
          <div className="node-library-list">
            {library.map((item) => (
              <LibraryEntry
                key={item.type}
                type={item.type}
                label={item.label}
                detail={`${"category" in item ? `${item.category} · ` : ""}${item.description}`}
                onAdd={() => addNode(item.type)}
              />
            ))}
          </div>
        </div>
          );
          if (pane === "canvas") return (
          <BuilderCanvas breakpoint={breakpoint}>
            {ghost && <div aria-hidden="true" className="canvas-drop-ghost"
              style={{ left: ghost.x, top: ghost.y, width: 190 * ghost.zoom, height: 64 * ghost.zoom }}>{ghost.label}</div>}
            <ReactFlow<Node<ArtifactNodeData>, Edge>
              nodes={flowNodes}
              edges={edges}
              onInit={setInstance}
              onNodesChange={changeNodes}
              onNodeDragStart={startNodeDrag}
              onNodeDragStop={stopNodeDrag}
              onSelectionDragStart={startNodeDrag}
              onSelectionDragStop={stopNodeDrag}
              onEdgesChange={changeEdges}
              onConnect={connect}
              onNodeClick={(_, node) => setSelectedNodeId(node.id)}
              onPaneClick={() => setSelectedNodeId("")}
              fitView={!workshop || fitOnOpen}
              maxZoom={workshop ? 1.5 : 2}
              snapToGrid={!workshop || snap}
              snapGrid={[16, 16]}
              deleteKeyCode={null}
              multiSelectionKeyCode={["Control", "Meta"]}
              selectionOnDrag={!workshop || marquee}
              panOnDrag={workshop && !marquee ? true : [1, 2]}
            >
              <Background gap={16} size={1} />
              <MiniMap pannable zoomable />
              <Controls showInteractive />
            </ReactFlow>
          </BuilderCanvas>
          );
          // No "Preview / Validation / Evidence" strip: the three words were drawn
          // as tabs and switched nothing. The pane's own header names the drawer.
          if (pane === "drawer") return (
          <div className="builder-execution-drawer">
            <div className="builder-drawer-content">
              {preview ? (
                <>
                  <div className="preview-metrics">
                    <span><strong>{preview.metrics.node_count}</strong> nodes</span>
                    <span><strong>{preview.metrics.edge_count}</strong> edges</span>
                    {workshop ? (
                      <>
                        <span><strong>{preview.warnings.length}</strong> warnings</span>
                        <StatusBadge value={preview.warnings.length ? "REVIEW" : "STRUCTURE_OK"} intent={preview.warnings.length ? "warning" : "neutral"} />
                      </>
                    ) : (
                      <>
                        <span><strong>{preview.metrics.duration_ms} ms</strong> duration</span>
                        <StatusBadge value={preview.status} intent={intentOf(JOB_STATUS, preview.status)} />
                      </>
                    )}
                  </div>
                  {workshop ? (
                    <p className="table-truncated" role="note">
                      Structure check only: this validates the saved graph and its declarations. Nothing ran.
                      Use Preview above to render the page with data.
                    </p>
                  ) : null}
                  {preview.metrics.node_count > preview.sample_output.length && <small>Showing {preview.sample_output.length} of {preview.metrics.node_count} {workshop ? "declared" : ""} nodes</small>}
                  <div className="preview-row-list">{preview.sample_output.map((row) => <span key={row.node_id}><strong>{row.label}</strong><small>{row.node_type}</small><StatusBadge value={workshop ? "NOT_EXECUTED" : row.status} intent={workshop ? "neutral" : intentOf(NODE_STATUS, row.status)} /></span>)}</div>
                </>
              ) : (
                <p>Select {workshop ? "Validate graph" : "Preview"} to check the saved revision.</p>
              )}
            </div>
            {artifactType === "aip_logic" ? <AgentRuntimePanel draft={agentDraft} onDraft={setAgentDraft} run={agentRun} /> : null}
          </div>
          );
          return (
        <div className="visual-inspector">
          {selectedNode ? (
            <NodeInspector
              node={selectedNode}
              onChange={updateSelected}
              onDuplicate={() => duplicateNodes([selectedNode.id])}
              onDelete={deleteSelection}
            />
          ) : (
            <div className="inspector-empty"><Archive size={22} /><strong>Select a node</strong><p>Configure fields, bindings, behavior, and validation from this panel.</p></div>
          )}
          <ArtifactReviewPanel
            artifact={artifact}
            selectedNodeId={selectedNodeId}
            pendingCommands={pendingCommands}
            draft={reviewDrafts[artifact.id] ?? NEW_REVIEW_DRAFT}
            onDraft={(update) => setReviewDrafts((current) => ({ ...current, [artifact.id]: update(current[artifact.id] ?? NEW_REVIEW_DRAFT) }))}
            onApplied={async (appliedArtifact) => {
              setDirty(false);
              dirtyRef.current = false;
              setCollaborationConflict("");
              hydratedArtifact.current = `${appliedArtifact.id}:${appliedArtifact.current_revision}`;
              setNodes(stateNodes(appliedArtifact));
              setEdges(stateEdges(appliedArtifact));
              queryClient.setQueryData<PlatformArtifact[]>(["artifacts", artifactType], (items = []) => items.map((item) => item.id === appliedArtifact.id ? appliedArtifact : item));
              await queryClient.invalidateQueries({ queryKey: ["artifact-versions", appliedArtifact.id] });
              setMessage(`Applied reviewed proposal as revision ${appliedArtifact.current_revision}`);
            }}
          />
          <details className="version-history">
            <summary><History size={15} /> Version history</summary>
            {(versions.data || []).map((version) => (
              <div key={version.revision} className="version-row">
                <span><strong>Revision {version.revision}</strong><small>{version.message || "Saved revision"}</small></span>
                {version.published ? <Check size={15} /> : <button title={`Restore revision ${version.revision}`} onClick={() => { setPendingRestore(version); setRestoreError(""); }}>Restore</button>}
              </div>
            ))}
          </details>
          <details className="version-history" open={Boolean(artifact.validation_targets?.length)}>
            <summary>Validation targets <StatusBadge value={artifact.validation?.status || "UNKNOWN"} intent={intentOf(CHECK_RESULT, artifact.validation?.status || "UNKNOWN")} /></summary>
            {(artifact.validation_targets || []).length ? artifact.validation_targets.map((target, index) => (
              <div className="version-row" key={`${target.path}-${index}`}><span><strong>{target.severity}</strong><small>{target.message}</small></span></div>
            )) : <div className="version-row"><span><strong>Ready</strong><small>No targeted validation issues.</small></span></div>}
          </details>
          <details className="version-history">
            <summary>Evidence</summary>
            {(artifact.evidence_links || []).map((link) => <a className="builder-evidence-link" href={link.href} key={link.href}>{link.label}</a>)}
          </details>
        </div>
          );
        }} />
        </DndContext>
      </div>
    </section>
  );
}

function NodeInspector({ node, onChange, onDuplicate, onDelete }: { node: Node<ArtifactNodeData>; onChange: (data: ArtifactNodeData) => void; onDuplicate: () => void; onDelete: () => void }) {
  const fields = node.data.fields || [];
  const sensors = useWorkspaceSensors("sortable");
  function reorder(event: DragEndEvent) {
    if (!event.over || event.active.id === event.over.id) return;
    const from = fields.findIndex((field) => field.id === event.active.id);
    const to = fields.findIndex((field) => field.id === event.over?.id);
    onChange({ ...node.data, fields: arrayMove(fields, from, to) });
  }
  return (
    <div className="node-inspector-form">
      <div className="inspector-heading"><div><span className="eyebrow">{node.data.nodeType}</span><h2>Node settings</h2></div><div><Tooltip content="Duplicate node" placement="bottom"><button aria-label="Duplicate node" onClick={onDuplicate}><Copy size={15} /></button></Tooltip><Tooltip content="Delete node" placement="bottom"><button aria-label="Delete node" onClick={onDelete}><Trash2 size={15} /></button></Tooltip></div></div>
      <label>Name<input value={node.data.label} onChange={(event) => onChange({ ...node.data, label: event.target.value })} /></label>
      <label>Description<textarea rows={3} value={node.data.description || ""} onChange={(event) => onChange({ ...node.data, description: event.target.value })} /></label>
      <div className="field-list-heading"><strong>Configuration fields</strong><button onClick={() => onChange({ ...node.data, fields: [...fields, { id: crypto.randomUUID(), name: "field", label: "Custom field", value: "", type: "string" }] })}><Plus size={14} /> Add</button></div>
      <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={reorder}>
        <SortableContext items={fields.map((field) => field.id)} strategy={verticalListSortingStrategy}>
          <div className="config-field-list">
            {fields.map((field) => <SortableField key={field.id} field={field} onChange={(next) => onChange({ ...node.data, fields: fields.map((item) => item.id === field.id ? next : item) })} onDelete={() => onChange({ ...node.data, fields: fields.filter((item) => item.id !== field.id) })} />)}
          </div>
        </SortableContext>
      </DndContext>
    </div>
  );
}

type InspectorField = NonNullable<ArtifactNodeData["fields"]>[number];

/**
 * The one box an Inspector edit changed -- `label`, `description`, or one field by id -- or
 * "" when it changed anything else: a field added, removed or reordered, or more than one box
 * at once. Only an edit to one box joins the run before it.
 */
function editedBox(before: ArtifactNodeData | undefined, after: ArtifactNodeData): string {
  if (!before) return "";
  const changed = [...new Set([...Object.keys(before), ...Object.keys(after)])]
    .filter((key) => JSON.stringify(before[key]) !== JSON.stringify(after[key]));
  if (changed.length !== 1) return "";
  const [key] = changed;
  if (key !== "fields") return key;
  const was = before.fields || [];
  const now = after.fields || [];
  if (was.length !== now.length || was.some((field, index) => field.id !== now[index].id)) return "";
  const edited = now.filter((field, index) => JSON.stringify(field) !== JSON.stringify(was[index]));
  return edited.length === 1 ? `fields.${edited[0].id}` : "";
}

function SortableField({ field, onChange, onDelete }: { field: InspectorField; onChange: (field: InspectorField) => void; onDelete: () => void }) {
  const sortable = useSortable({ id: field.id });
  return (
    <div
      ref={sortable.setNodeRef}
      style={sortableStyle(sortable.transform, sortable.transition, sortable.isDragging)}
      className="config-field-row"
    >
      <DragHandle label={field.name} grip={sortable} />
      <span className="config-field-label"><strong>{field.label || field.name}</strong><small>{field.required ? "Required" : field.type || "string"}</small></span>
      {field.type === "select" ? (
        <select aria-label={field.label || field.name} value={field.value} onChange={(event) => onChange({ ...field, value: event.target.value })}><option value="">Choose...</option>{(field.options || []).map((option) => <option value={option} key={option}>{option.replace(/_/g, " ")}</option>)}</select>
      ) : field.type === "boolean" ? (
        <label className="config-boolean"><input type="checkbox" checked={field.value === "true"} onChange={(event) => onChange({ ...field, value: String(event.target.checked) })} /> Enabled</label>
      ) : field.type === "textarea" ? (
        <textarea aria-label={field.label || field.name} rows={3} value={field.value} onChange={(event) => onChange({ ...field, value: event.target.value })} />
      ) : (
        <input aria-label={field.label || field.name} type={["integer", "number"].includes(field.type || "") ? "number" : "text"} placeholder={field.type === "field_list" ? "value_a, value_b" : undefined} value={field.value} onChange={(event) => onChange({ ...field, value: event.target.value })} />
      )}
      <button aria-label={`Delete ${field.name}`} onClick={onDelete}><Trash2 size={14} /></button>
    </div>
  );
}


/**
 * A node type in the library: a button that adds it, and a drag that places it.
 *
 * Both, deliberately. The drag is how a mouse user chooses *where*; the click is
 * how everyone else adds it at all, and `useWorkspaceSensors` keeps an 8px
 * activation distance so one does not eat the other.
 */
function LibraryEntry({ type, label, detail, onAdd }: {
  type: string;
  label: string;
  detail: string;
  onAdd: () => void;
}) {
  const draggable = useDraggable({ id: `library:${type}` });
  return (
    <button
      ref={draggable.setNodeRef}
      onClick={onAdd}
      style={draggable.isDragging ? { opacity: 0.5 } : undefined}
      {...draggable.attributes}
      {...draggable.listeners}
    >
      <Plus size={14} /><span><strong>{label}</strong><small>{detail}</small></span>
    </button>
  );
}

/** The artifact canvas, and the region a library node can be dropped onto. */
function BuilderCanvas({ breakpoint, children }: { breakpoint: string; children: ReactNode }) {
  const droppable = useDroppable({ id: "visual-canvas" });
  useLayoutEffect(() => {
    const canvas = droppable.node.current;
    const shell = canvas?.closest(".visual-builder-shell");
    if (!canvas || !shell) return;
    const measure = () => {
      // Ignore page scroll when measuring the toolbar and pane controls above the canvas.
      const top = canvas.getBoundingClientRect().top - shell.getBoundingClientRect().top;
      canvas.style.setProperty("--builder-canvas-top", top + "px");
    };
    measure();
    const observer = new ResizeObserver(measure);
    for (const element of shell.querySelectorAll(".visual-builder-header, .pane-host-bar")) observer.observe(element);
    window.addEventListener("resize", measure);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", measure);
    };
  }, [droppable.node]);
  return (
    <div
      ref={droppable.setNodeRef}
      className={`visual-flow-canvas visual-breakpoint-${breakpoint}${droppable.isOver ? " drag-active" : ""}`}
    >{children}</div>
  );
}
