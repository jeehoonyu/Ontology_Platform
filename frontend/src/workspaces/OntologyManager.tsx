import {DocumentStudio} from "./DocumentStudio";
import "@xyflow/react/dist/style.css";
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import {
  Background,
  Controls,
  MiniMap,
  ReactFlow,
  applyNodeChanges,
  type Connection,
  type Edge,
  type Node,
  type NodeChange
} from "@xyflow/react";
import { DndContext, closestCenter, useDraggable, useDroppable } from "@dnd-kit/core";
import { SortableContext, arrayMove, useSortable, verticalListSortingStrategy } from "@dnd-kit/sortable";
import { DragHandle, slotAwareCollision, sortableStyle, useWorkspaceSensors } from "../components/dnd/DragKit";
import { PaneHost, usePaneLayout } from "../components/layout/Pane";
import type { PaneSpec } from "../lib/paneLayout";
import { api, isNotFound, postJson } from "../api";
import {
  addOntologyProperty,
  analyzeOntologyImpact,
  archiveOntologyProperty,
  getOntologyObjectType,
  getOntologySection,
  getOntologyState,
  getOntologyWalkthrough,
  indexObjectType,
  previewOntologyMapping,
  reorderOntologyProperties,
  saveOntologyDatasourceMapping,
  updateOntologyProperty,
  updateOntologyMetadata
} from "../api/workspaceState";
import { DataTable, EmptyState, KeyValueGrid, Panel, RelationshipStrip, StatusBadge, UnknownResource } from "../components/data/DataDisplay";
import { CHECK_RESULT, LIFECYCLE, intentOf } from "../components/data/intents";
import { useAsyncState } from "../hooks/useAsyncState";
import { asString, classNames, formatValue } from "../utils/format";
import { useRecordRecent } from "../lib/recents";
import { navigate, openResource, useRouteParams } from "../utils/navigation";
import { NEW_PACKAGE_FORM, OntologyPackagePanel, type PackageForm } from "./OntologyPackagePanel";
import { OntologyReleasePanel } from "./OntologyReleasePanel";
import { OntologyHealthPanel } from "./OntologyHealthPanel";
import { OntologyRegistryPanel } from "./OntologyRegistryPanel";
import type {
  JsonObject,
  OntologyFieldMapping,
  OntologyManagerState,
  OntologyMappingPreview,
  OntologyObjectSummary,
  OntologySectionState,
  OntologyUiState,
  OntologyWalkthrough,
  TableRow
} from "../types";

interface DataAssetsResponseItem extends TableRow {
  id: string;
  display_name?: string;
}

const BASE_TYPE_OPTIONS = ["string", "integer", "number", "boolean", "date", "timestamp", "json", "geometry", "geoshape", "array"];
const STATUS_OPTIONS = ["active", "experimental", "deprecated"];
// The Drafts panel opens on the drafts updated most recently, and says when there are more.
const RECENT_DRAFTS = 6;

/**
 * The ontology manager's panes. Second half of M7 of GOAL_PANES_2026-09-11: a
 * fixed grid of a 360px walkthrough rail, a 250px resource list and the object
 * type surface, none of which could be moved, resized or hidden.
 *
 * The walkthrough starts across the bottom, not in a side column. The first
 * version put it on the right, and at 1280px that left the object type surface
 * about half the width the old grid gave it -- which at that width had already
 * moved the walkthrough into a strip above the surface for exactly this reason.
 * The relationship designer inside the surface then clipped its third and fourth
 * object types, and a browser test that connects two of them failed. A person who
 * wants the walkthrough beside the surface has `Move to…`.
 */
const ONTOLOGY_PANES: PaneSpec[] = [
  { id: "resources", title: "Resources", slot: "left", width: 260 },
  { id: "surface", title: "Object type", slot: "center", anchored: true },
  { id: "walkthrough", title: "Walkthrough", slot: "bottom" }
];

// Ontology-wide pages (?page=), not sections of one type (decision U, assumed).
const ONTOLOGY_PAGES = ["health_center", "releases", "schema_registry"];

export function OntologyManager() {
  const [refreshKey, setRefreshKey] = useState(0);
  const [assetId, setAssetId] = useState("");
  // The type, its section and the ontology's page are the URL's (GOAL_FOUNDATIONS A6). With no
  // type named, the server's most recently updated, adopted and never written; with no section,
  // the overview.
  const route = useRouteParams("ontology");
  const [defaultTypeId, setDefaultTypeId] = useState("");
  const selectedId = route.type || defaultTypeId;
  const selectedSection = route.page || route.section;
  // The type whose manager answered 403 or 404.
  const [missingType, setMissingType] = useState("");
  const typeMissing = route.type !== "" && missingType === route.type;
  const pageUnknown = route.page !== "" && !ONTOLOGY_PAGES.includes(route.page);
  const releaseMode = route.page !== "" && ONTOLOGY_PAGES.includes(route.page) && !typeMissing;
  // Every answer shown names the type it answers, and the section its section, so Back,
  // Forward or a chosen row never leave one type's manager, walkthrough or section under
  // another's.
  const [loadedManager, setManager] = useState<OntologyManagerState | null>(null);
  const manager = loadedManager && loadedManager.object_type.id === selectedId && !typeMissing ? loadedManager : null;
  // The object type the URL names, once its manager has loaded, is a recent (GOAL_HOME H5).
  useRecordRecent("object_type", route.type && manager ? route.type : null, manager?.object_type.display_name || manager?.object_type.id);
  const [loadedWalkthrough, setWalkthrough] = useState<OntologyWalkthrough | null>(null);
  const walkthrough = loadedWalkthrough && loadedWalkthrough.object_type_id === selectedId && !typeMissing ? loadedWalkthrough : null;
  const [sectionState, setSectionState] = useState<OntologySectionState | null>(null);
  const shownSection = sectionState && sectionState.object_type_id === selectedId && sectionState.section_id === selectedSection ? sectionState : null;
  const sectionUnknown = !route.page && manager !== null && !manager.navigation.includes(route.section);
  // A user's choice of section or page, which writes the type too.
  const openSection = (item: string) => navigate("ontology", ONTOLOGY_PAGES.includes(item) ? { type: selectedId, page: item } : { type: selectedId, section: item });
  const [allDrafts, setAllDrafts] = useState(false);
  // A draft is reviewed before anything is written. Selecting a row used to post
  // `/apply` immediately, so one click could create an object type, actions and a
  // pipeline. The row now only chooses a draft; Apply draft is the one write.
  const [reviewDraftId, setReviewDraftId] = useState("");
  const [draftBusy, setDraftBusy] = useState(false);
  const [draftError, setDraftError] = useState("");
  // The package panel's choices and typing, held here and handed back in. The panel
  // sits in the Resources pane, and a pane moved to another slot is a new parent:
  // React remounts what it holds, and a typed version, a namespace and every select
  // in the panel went back to their defaults. V12 of GOAL_MOVEMENT_2026-09-12, the
  // fix V9 made for the pipeline node form.
  const [packageForm, setPackageForm] = useState<PackageForm>(NEW_PACKAGE_FORM);
  // What the top bar's search holds. It was an input with no value, no handler and
  // no form, under a placeholder that promised a search. V12.
  const [resourceQuery, setResourceQuery] = useState("");
  const state = useAsyncState<OntologyUiState>(getOntologyState, [refreshKey]);
  const assets = useAsyncState<DataAssetsResponseItem[]>(() => api<DataAssetsResponseItem[]>("/data-assets"), [refreshKey]);
  const drafts = useAsyncState<TableRow[]>(() => api<TableRow[]>("/ontology-generator/drafts"), [refreshKey]);
  // Every draft the server holds, newest first: the endpoint neither pages nor caps them.
  const draftList = drafts.value || [];
  const reviewedDraft = draftList.find((draft) => asString(draft.id) === reviewDraftId) || null;
  // Discover lists every object type this person can see, uncapped: the ontology's
  // resources, where Drafts holds generator drafts not yet applied and Resource
  // Navigation one type's sections. So the search narrows Discover, by name or id.
  const needle = resourceQuery.trim().toLowerCase();
  const allTypes = state.value?.object_types || [];
  const matchingTypes = needle
    ? allTypes.filter((objectType) => objectType.display_name.toLowerCase().includes(needle)
        || objectType.id.toLowerCase().includes(needle))
    : allTypes;
  // The pane grips' own context. The field-mapping and property-order drags keep
  // theirs, nested inside the surface: each is a self-contained list whose
  // draggables and droppables never cross a pane, which is the case M2 found
  // nesting safe for.
  const paneSensors = useWorkspaceSensors("slots");
  const paneState = usePaneLayout("ontology", ONTOLOGY_PANES);

  useEffect(() => {
    if (!selectedId && state.value?.selected_object_type?.object_type.id) {
      setDefaultTypeId(state.value.selected_object_type.object_type.id);
    }
  }, [state.value, selectedId]);

  useEffect(() => {
    if (!selectedId) return;
    let cancelled = false;
    const typeId = selectedId;
    // Another type's 404 is not this one's: a later visit waits for its own answer. Asked again,
    // the same missing type keeps its card.
    setMissingType((current) => (current === typeId ? current : ""));
    Promise.all([getOntologyObjectType(typeId), getOntologyWalkthrough(typeId)])
      .then(([nextManager, nextWalkthrough]) => {
        if (!cancelled) {
          setManager(nextManager);
          setWalkthrough(nextWalkthrough);
          setMissingType((current) => (current === typeId ? "" : current));
        }
      })
      .catch((error: unknown) => {
        if (!cancelled) {
          setManager(null);
          setWalkthrough(null);
          if (isNotFound(error)) setMissingType(typeId);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [selectedId, refreshKey]);

  useEffect(() => {
    if (!selectedId) return;
    if (route.page || ONTOLOGY_PAGES.includes(selectedSection)) {
      setSectionState(null);
      return;
    }
    let cancelled = false;
    getOntologySection(selectedId, selectedSection)
      .then((nextSection) => !cancelled && setSectionState(nextSection))
      .catch(() => !cancelled && setSectionState(null));
    return () => {
      cancelled = true;
    };
  }, [selectedId, selectedSection, route.page, refreshKey]);

  useEffect(() => {
    const workspace = document.querySelector<HTMLElement>(".workspace");
    workspace?.scrollTo({ top: 0, behavior: "auto" });
  }, [selectedId, selectedSection]);

  async function createDraft() {
    if (!assetId) return;
    const id = `${assetId}_react_draft`.replace(/[^a-zA-Z0-9_]/g, "_");
    const draft = await postJson<TableRow>("/ontology-generator/drafts", {
      id,
      asset_id: assetId,
      object_type_id: `${assetId}_object`.replace(/[^a-zA-Z0-9_]/g, "_"),
      include_actions: true,
      create_pipeline_graph: true
    });
    // A draft creates no object type until it is applied, so selecting it opens the
    // review card rather than a resource.
    setReviewDraftId(asString(draft.id));
    setDraftError("");
    setRefreshKey((key) => key + 1);
  }

  async function applyDraft(id: string) {
    if (draftBusy) return;
    setDraftBusy(true);
    setDraftError("");
    // Where the user was when they asked: if they have gone elsewhere by the time the type
    // exists, it is not opened over their choice.
    const askedAt = window.location.pathname + window.location.search;
    try {
      const result = await postJson<TableRow>(`/ontology-generator/drafts/${encodeURIComponent(id)}/apply`, {
        actor: "react",
        create_actions: true,
        create_pipeline_graph: true
      });
      const objectType = result.object_type;
      const appliedObjectTypeId = typeof objectType === "object" && objectType !== null && !Array.isArray(objectType)
        ? (objectType as JsonObject).id
        : undefined;
      setReviewDraftId((current) => current === id ? "" : current);
      if (window.location.pathname + window.location.search === askedAt) {
        openResource("object_type", asString(result.object_type_id || appliedObjectTypeId, selectedId));
      }
      setRefreshKey((key) => key + 1);
    } catch (error) {
      // The review stays open with its reason, so Apply can be tried again without
      // hunting for the draft.
      setDraftError(error instanceof Error ? error.message : "The draft could not be applied.");
    } finally {
      setDraftBusy(false);
    }
  }

  async function markIndexed() {
    if (!selectedId) return;
    setManager(await indexObjectType(selectedId));
    setRefreshKey((key) => key + 1);
  }

  async function saveMetadata(patch: JsonObject) {
    if (!selectedId) return;
    setManager(await updateOntologyMetadata(selectedId, patch));
    setRefreshKey((key) => key + 1);
  }

  async function addProperty(payload: JsonObject) {
    if (!selectedId) return;
    setManager(await addOntologyProperty(selectedId, payload));
    setRefreshKey((key) => key + 1);
  }

  async function updateProperty(propertyName: string, payload: JsonObject) {
    if (!selectedId) return;
    setManager(await updateOntologyProperty(selectedId, propertyName, payload));
    setRefreshKey((key) => key + 1);
  }

  async function archiveProperty(propertyName: string) {
    if (!selectedId) return;
    setManager(await archiveOntologyProperty(selectedId, propertyName));
    setRefreshKey((key) => key + 1);
  }

  async function reorderProperties(order: string[]) {
    if (!selectedId) return;
    setManager(await reorderOntologyProperties(selectedId, order));
    setRefreshKey((key) => key + 1);
  }

  return (
    <section className={classNames("workbench-page ontology-workbench-page", releaseMode && "release-mode")}>
      <header className="manager-topbar">
        <div>
          <strong>Ontology Manager</strong>
          <span>local deterministic ontology</span>
        </div>
        <input className="compact-input" aria-label="Search object types" placeholder="Search object types..." value={resourceQuery} onChange={(event) => setResourceQuery(event.target.value)} />
        <div className="button-row">
          <DocumentStudio open={id=>{setRefreshKey(k=>k+1);openResource("object_type",id)}} review={id=>{setReviewDraftId(id);setDraftError("");setRefreshKey(k=>k+1)}}/>
          <button onClick={markIndexed} disabled={!selectedId || typeMissing}>Index</button>
          <button onClick={() => navigate("pipeline")}>Open Pipeline</button>
        </div>
      </header>
      <div className="ontology-panes">
        <DndContext sensors={paneSensors} collisionDetection={slotAwareCollision} onDragEnd={(event) => { paneState.handleDragEnd(event); }}>
        <PaneHost state={paneState} render={(pane) => {
          if (pane === "walkthrough") return <WalkthroughRail walkthrough={walkthrough} />;
          if (pane === "resources") return (
        <div className="resource-nav manager-resource-nav">
          <Panel title="Discover">
            {needle && matchingTypes.length ? <p className="table-truncated" role="note">Showing {matchingTypes.length.toLocaleString()} of {allTypes.length.toLocaleString()} object types</p> : null}
            {matchingTypes.map((objectType) => (
              <button key={objectType.id} className={classNames("resource-row", selectedId === objectType.id && !typeMissing && "selected")} onClick={() => openResource("object_type", objectType.id)}>
                <strong>{objectType.display_name}</strong>
                <span>{objectType.property_count} properties</span>
              </button>
            ))}
            {needle && !matchingTypes.length ? <EmptyState inline>No object type matches "{resourceQuery.trim()}"</EmptyState> : null}
          </Panel>
          <Panel title="Resource Navigation">
            {Array.from(new Set([...(manager?.navigation || []), ...ONTOLOGY_PAGES])).map((item) => (
              <button key={item} className={classNames("resource-row", (route.page ? route.page === item : route.section === item && !ONTOLOGY_PAGES.includes(item)) && "selected")} onClick={() => openSection(item)}>
                <strong>{item.replace(/_/g, " ")}</strong>
              </button>
            ))}
          </Panel>
          <Panel title="Generate From Dataset" action={<button onClick={createDraft} disabled={!assetId}>Generate</button>}>
            <select aria-label="Dataset for ontology generation" value={assetId} onChange={(event) => setAssetId(event.target.value)}>
              <option value="">Choose dataset</option>
              {(assets.value || []).map((asset) => <option key={asset.id} value={asset.id}>{asset.display_name || asset.id}</option>)}
            </select>
          </Panel>
          <Panel title="Drafts">
            {/* This showed the six most recently updated drafts and nothing else, so a
                seventh could not be seen or applied from here, and nothing said it existed.
                It still opens on those six, says how many there are, and shows the rest on
                request. `audit_table_truncation` follows cuts into tables only; it never saw
                this one. */}
            {draftList.length > RECENT_DRAFTS && !allDrafts ? (
              <p className="table-truncated" role="note">Showing the {RECENT_DRAFTS} most recently updated of {draftList.length.toLocaleString()} drafts</p>
            ) : null}
            {(allDrafts ? draftList : draftList.slice(0, RECENT_DRAFTS)).map((draft) => (
              <button
                key={asString(draft.id)}
                className={classNames("resource-row", reviewDraftId === asString(draft.id) && "selected")}
                aria-pressed={reviewDraftId === asString(draft.id)}
                onClick={() => {
                  setReviewDraftId(asString(draft.id));
                  setDraftError("");
                }}
              >
                <strong>{formatValue(draft.id)}</strong>
                <span>{formatValue(draft.status)} · Select to review</span>
              </button>
            ))}
            {draftList.length > RECENT_DRAFTS ? (
              <button type="button" aria-expanded={allDrafts} onClick={() => setAllDrafts((shown) => !shown)}>
                {allDrafts ? `Show only the ${RECENT_DRAFTS} most recent` : `Show all ${draftList.length.toLocaleString()} drafts`}
              </button>
            ) : null}
            {reviewedDraft ? (
              <DraftReview
                draft={reviewedDraft}
                busy={draftBusy}
                error={draftError}
                onCancel={() => {
                  setReviewDraftId("");
                  setDraftError("");
                }}
                onApply={() => void applyDraft(asString(reviewedDraft.id))}
              />
            ) : null}
          </Panel>
          <OntologyPackagePanel objectTypeId={typeMissing ? "" : selectedId} objectTypeName={manager?.object_type.display_name || (typeMissing ? "" : selectedId) || "Ontology"} form={packageForm} onForm={setPackageForm} />
        </div>
          );
          return (
        <div className="manager-surface">
          {typeMissing ? (
            <UnknownResource noun="object type" id={route.type} />
          ) : pageUnknown ? (
            <UnknownResource scope="Ontology Manager" noun="page" id={route.page} />
          ) : sectionUnknown && manager ? (
            <UnknownResource scope={manager.object_type.display_name} noun="section" id={route.section} />
          ) : manager && route.page === "releases" ? (
            <OntologyReleasePanel objectTypeId={manager.object_type.id} onBack={() => openResource("object_type", selectedId)} />
          ) : manager && route.page === "health_center" ? (
            <OntologyHealthPanel objectTypeId={manager.object_type.id} onBack={() => openResource("object_type", selectedId)} />
          ) : manager && route.page === "schema_registry" ? (
            <OntologyRegistryPanel onBack={() => openResource("object_type", selectedId)} />
          ) : manager ? (
            <ManagerSurface
              manager={manager}
              objectTypes={state.value?.object_types || []}
              assets={assets.value || []}
              sectionState={shownSection}
              onIndex={markIndexed}
              onSaveMetadata={saveMetadata}
              onAddProperty={addProperty}
              onUpdateProperty={updateProperty}
              onArchiveProperty={archiveProperty}
              onReorderProperties={reorderProperties}
              onResourceMutation={() => setRefreshKey((key) => key + 1)}
            />
          ) : (
            <EmptyState inline>Generate or select an object type to inspect manager details.</EmptyState>
          )}
        </div>
          );
        }} />
        </DndContext>
      </div>
    </section>
  );
}

/**
 * A draft's read-only review. Selecting a draft used to apply it, which created an
 * object type, actions and a pipeline from one click. This card names what Apply
 * will create and keeps the draft selected if the write fails.
 */
function DraftReview({ draft, busy, error, onCancel, onApply }: {
  draft: TableRow;
  busy: boolean;
  error: string;
  onCancel: () => void;
  onApply: () => void;
}) {
  const id = asString(draft.id);
  const payload: JsonObject = draft.draft && typeof draft.draft === "object" && !Array.isArray(draft.draft)
    ? draft.draft as JsonObject
    : {};
  const properties = Array.isArray(payload.properties) ? payload.properties : [];
  const graph: JsonObject = payload.pipeline_graph && typeof payload.pipeline_graph === "object" && !Array.isArray(payload.pipeline_graph)
    ? payload.pipeline_graph as JsonObject
    : {};
  const graphNodes = Array.isArray(graph.nodes) ? graph.nodes : [];
  const objectTypeId = asString(draft.object_type_id);
  // The draft's stored validation is the last word the server gave. Apply validates
  // again against current data, so this is reported, not a verdict.
  const validation: JsonObject = draft.validation && typeof draft.validation === "object" && !Array.isArray(draft.validation)
    ? draft.validation as JsonObject
    : {};
  const errors = Array.isArray(validation.errors) ? validation.errors : [];
  const warnings = Array.isArray(validation.warnings) ? validation.warnings : [];
  const firstError = errors.length && typeof errors[0] === "object" && errors[0] !== null
    ? asString((errors[0] as JsonObject).message)
    : "";
  const applied = asString(draft.status).toUpperCase() === "APPLIED";
  const propertyCount = properties.length;
  return (
    <div className="draft-review" role="group" aria-label={`Review draft ${id}`}>
      <strong>Review draft</strong>
      <KeyValueGrid data={{
        draft_id: id,
        status: draft.status,
        asset_id: draft.asset_id,
        object_type_id: objectTypeId,
        property_count: propertyCount,
        pipeline_nodes: graphNodes.length,
        validation: validation.status,
        validation_errors: errors.length,
        validation_warnings: warnings.length
      }} />
      <p role="note">
        {applied ? (
          <>This draft was applied. Applying it again updates object type <code>{objectTypeId || "named by the draft"}</code>
            and rewrites its pipeline graph from the same draft.</>
        ) : (
          <>Applying writes to the ontology. It creates or updates object type <code>{objectTypeId || "named by the draft"}</code>,
            its properties, its actions, and its pipeline graph. Nothing has been written yet.</>
        )}
      </p>
      {errors.length ? (
        <p className="table-truncated" role="note">
          The last validation reported {errors.length} error{errors.length === 1 ? "" : "s"}
          {firstError ? `: ${firstError}` : ""}. Apply validates against current data again.
        </p>
      ) : null}
      {error ? <p className="inline-form-error" role="alert">{error}</p> : null}
      <div className="button-row">
        <button type="button" onClick={onCancel} disabled={busy}>Cancel</button>
        <button type="button" className="primary" onClick={onApply} disabled={busy}>
          {busy ? "Applying..." : applied ? "Apply again" : "Apply draft"}
        </button>
      </div>
    </div>
  );
}

function WalkthroughRail({ walkthrough }: { walkthrough: OntologyWalkthrough | null }) {
  return (
    <div className="walkthrough-panel">
      <h2>{walkthrough?.title || "Build ontology workflow"}</h2>
      <p>Guided evidence from pipeline output into object type review.</p>
      <ol>
        {(walkthrough?.steps || []).map((step, index) => (
          <li key={step.id} className={classNames(step.status === "active" && "active", step.status === "complete" && "complete")}>
            <span>{index + 1}</span>
            <div>
              <strong>{step.title}</strong>
              <small>{step.resource}</small>
            </div>
          </li>
        ))}
      </ol>
      <div className="walkthrough-links">
        {(walkthrough?.links || []).map((link) => <a key={link.path} href={link.path}>{link.label}</a>)}
      </div>
    </div>
  );
}

function ManagerSurface({
  manager,
  objectTypes,
  assets,
  sectionState,
  onIndex,
  onSaveMetadata,
  onAddProperty,
  onUpdateProperty,
  onArchiveProperty,
  onReorderProperties,
  onResourceMutation
}: {
  manager: OntologyManagerState;
  objectTypes: OntologyObjectSummary[];
  assets: DataAssetsResponseItem[];
  sectionState: OntologySectionState | null;
  onIndex: () => void;
  onSaveMetadata: (patch: JsonObject) => Promise<void>;
  onAddProperty: (payload: JsonObject) => Promise<void>;
  onUpdateProperty: (propertyName: string, payload: JsonObject) => Promise<void>;
  onArchiveProperty: (propertyName: string) => Promise<void>;
  onReorderProperties: (order: string[]) => Promise<void>;
  onResourceMutation: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [pluralName, setPluralName] = useState(manager.object_type.plural_name);
  const [description, setDescription] = useState(manager.object_type.description || "");

  useEffect(() => {
    setPluralName(manager.object_type.plural_name);
    setDescription(manager.object_type.description || "");
  }, [manager.object_type.id, manager.object_type.plural_name, manager.object_type.description]);

  async function save() {
    await onSaveMetadata({ plural_name: pluralName, description });
    setEditing(false);
  }

  return (
    <>
      <div className="manager-header-card">
        <div>
          <span className="object-icon">OT</span>
          <h2>{manager.object_type.display_name}</h2>
          <p>{manager.object_type.description || "No description"}</p>
          <div className="manager-chip-row">
            <StatusBadge value={manager.object_type.status} intent={intentOf(LIFECYCLE, manager.object_type.status)} />
            <StatusBadge value={manager.object_type.visibility} intent="neutral" />
            <StatusBadge value={manager.object_type.index_status} intent={intentOf(LIFECYCLE, manager.object_type.index_status)} />
          </div>
        </div>
        <div className="button-row">
          <button onClick={() => setEditing((value) => !value)}>{editing ? "Cancel edit" : "Edit metadata"}</button>
          <button onClick={onIndex}>Index</button>
        </div>
      </div>
      {editing ? (
        <Panel title="Edit Object Type Metadata">
          <div className="metadata-edit-grid">
            <label>
              <span>Plural name</span>
              <input value={pluralName} onChange={(event) => setPluralName(event.target.value)} />
            </label>
            <label>
              <span>Description</span>
              <textarea value={description} onChange={(event) => setDescription(event.target.value)} />
            </label>
            <div className="button-row">
              <button onClick={save}>Save metadata</button>
              <button onClick={() => setEditing(false)}>Cancel</button>
            </div>
          </div>
        </Panel>
      ) : null}
      <div className="manager-grid manager-meta-layout">
        <Panel title="Overview">
          <KeyValueGrid data={{
            plural_name: manager.object_type.plural_name,
            description: manager.object_type.description || "",
            aliases: manager.object_type.aliases.join(", "),
            point_of_contact: manager.object_type.point_of_contact,
            contributors: manager.object_type.contributors.join(", ") || "None",
            ontology: manager.object_type.ontology,
            api_name: manager.object_type.api_name,
            id: manager.object_type.id,
            rid: manager.object_type.rid
          }} />
        </Panel>
        <Panel title="Status">
          <KeyValueGrid data={{
            status: manager.object_type.status,
            visibility: manager.object_type.visibility,
            index_status: manager.object_type.index_status,
            edits: manager.object_type.edits
          }} />
        </Panel>
      </div>
      <OntologyRelationshipDesigner objectTypes={objectTypes} selectedObjectTypeId={manager.object_type.id} />
      <DatasetMappingPanel objectTypeId={manager.object_type.id} assets={assets} onSaved={onResourceMutation} />
      <div className="manager-grid">
        <PropertyEditor
          manager={manager}
          onAddProperty={onAddProperty}
          onUpdateProperty={onUpdateProperty}
          onArchiveProperty={onArchiveProperty}
          onReorderProperties={onReorderProperties}
          onAnalyzeImpact={(propertyName) => analyzeOntologyImpact(manager.object_type.id, [{ operation: "archive", property_name: propertyName }])}
        />
        <ActionTypeEditor objectTypeId={manager.object_type.id} rows={manager.cards.action_types.rows} onMutation={onResourceMutation} />
        <LinkTypeEditor rows={manager.cards.link_types.rows} fallback={manager.object_type.display_name} onMutation={onResourceMutation} />
        <Panel title={`Downstream Contracts ${manager.cards.contract_health.count}`} action={<StatusBadge value={manager.cards.contract_health.status} intent={intentOf(CHECK_RESULT, manager.cards.contract_health.status)} />}>
          <div className="manager-contract-counts">
            {Object.entries(manager.cards.contract_health.counts).map(([status, count]) => (
              <span key={status}><strong>{count}</strong>{status.replace(/_/g, " ")}</span>
            ))}
          </div>
          <DataTable rows={manager.cards.contract_health.rows} empty="No published consumer contracts reference this object type." />
        </Panel>
        <Panel title={`Dependents ${manager.cards.dependents.count}`}>
          <DataTable rows={manager.cards.dependents.rows} />
        </Panel>
        <Panel title={sectionState ? `${sectionState.title} Detail` : "Selected Section"}>
          <KeyValueGrid data={sectionState?.summary || {}} />
          <DataTable rows={sectionState?.rows || []} empty="No rows for this section." />
        </Panel>
        <Panel title="Datasources and Health">
          <DataTable rows={manager.cards.datasources.rows} />
          <KeyValueGrid data={manager.cards.observability} />
        </Panel>
      </div>
    </>
  );
}

function ActionTypeEditor({ objectTypeId, rows, onMutation }: { objectTypeId: string; rows: TableRow[]; onMutation: () => void }) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [message, setMessage] = useState("");

  async function createAction() {
    const displayName = name.trim();
    if (!displayName) return;
    const id = `${objectTypeId}_${displayName}`.toLowerCase().replace(/[^a-z0-9_]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 96);
    try {
      await postJson("/action-types", {
        id,
        display_name: displayName,
        description: description.trim() || `Governed action for ${objectTypeId}.`,
        parameters: {},
        rules: { object_type_id: objectTypeId, operations: [] }
      });
      setName("");
      setDescription("");
      setMessage("Action type created and audited.");
      onMutation();
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not create action type.");
    }
  }

  return (
    <Panel title={`Action Types ${rows.length}`} className="ontology-resource-editor">
      <div className="resource-create-row">
        <input aria-label="New action name" value={name} onChange={(event) => setName(event.target.value)} placeholder="Action name" />
        <input aria-label="New action description" value={description} onChange={(event) => setDescription(event.target.value)} placeholder="Description" />
        <button onClick={createAction} disabled={!name.trim()}>Add action</button>
      </div>
      {message ? <div className="operation-message" role="status">{message}<button aria-label="Dismiss message" onClick={() => setMessage("")}>×</button></div> : null}
      {rows.length ? rows.map((row) => <EditableOntologyResource key={asString(row.id)} kind="action" row={row} onMutation={onMutation} />) : <EmptyState inline>No action types use this object type.</EmptyState>}
    </Panel>
  );
}

function LinkTypeEditor({ rows, fallback, onMutation }: { rows: TableRow[]; fallback: string; onMutation: () => void }) {
  if (!rows.length) return <Panel title="Link Types 0"><RelationshipStrip rows={rows} fallback={fallback} /></Panel>;
  return (
    <Panel title={`Link Types ${rows.length}`} className="ontology-resource-editor">
      {rows.map((row) => <EditableOntologyResource key={asString(row.id)} kind="link" row={row} onMutation={onMutation} />)}
    </Panel>
  );
}

function EditableOntologyResource({ kind, row, onMutation }: { kind: "action" | "link"; row: TableRow; onMutation: () => void }) {
  const [displayName, setDisplayName] = useState(asString(row.display_name || row.id));
  const [description, setDescription] = useState(asString(row.description));
  const [cardinality, setCardinality] = useState(asString(row.cardinality, "MANY_TO_MANY"));
  const [message, setMessage] = useState("");

  async function save() {
    const body: JsonObject = { display_name: displayName, description };
    if (kind === "link") body.cardinality = cardinality;
    try {
      await api(`/${kind}-types/${encodeURIComponent(asString(row.id))}`, { method: "PATCH", body: JSON.stringify(body) });
      setMessage("Saved and audited.");
      onMutation();
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not save resource.");
    }
  }

  return (
    <article className="ontology-resource-row">
      <div>
        <strong>{asString(row.id)}</strong>
        {kind === "link" ? <small>{asString(row.source_object_type_id)} to {asString(row.target_object_type_id)}</small> : null}
      </div>
      <input aria-label={`${kind} display name`} value={displayName} onChange={(event) => setDisplayName(event.target.value)} />
      <input aria-label={`${kind} description`} value={description} onChange={(event) => setDescription(event.target.value)} placeholder="Description" />
      {kind === "link" ? (
        <select aria-label="Link cardinality" value={cardinality} onChange={(event) => setCardinality(event.target.value)}>
          <option value="ONE_TO_ONE">One to one</option>
          <option value="ONE_TO_MANY">One to many</option>
          <option value="MANY_TO_MANY">Many to many</option>
        </select>
      ) : null}
      <button onClick={save}>Save</button>
      {message ? <span className="resource-save-state" role="status">{message}</span> : null}
    </article>
  );
}

function DatasetMappingPanel({ objectTypeId, assets, onSaved }: { objectTypeId: string; assets: DataAssetsResponseItem[]; onSaved: () => void }) {
  const [assetId, setAssetId] = useState("");
  const [preview, setPreview] = useState<OntologyMappingPreview | null>(null);
  const [mappings, setMappings] = useState<OntologyFieldMapping[]>([]);
  const sensors = useWorkspaceSensors();
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);

  async function loadSuggestions(nextAssetId = assetId) {
    if (!nextAssetId) return;
    setBusy(true);
    setMessage("Generating field mapping suggestions...");
    try {
      const result = await previewOntologyMapping(nextAssetId, objectTypeId);
      setPreview(result);
      setMappings(result.mappings);
      setMessage(`Suggested ${result.mappings.length} compatible field mappings.`);
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not preview mapping.");
    } finally {
      setBusy(false);
    }
  }

  async function refreshPreview(nextMappings = mappings) {
    if (!assetId) return;
    setBusy(true);
    try {
      const result = await previewOntologyMapping(assetId, objectTypeId, nextMappings);
      setPreview(result);
      setMappings(result.mappings);
      setMessage(`Mapping validation: ${result.status}`);
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not validate mapping.");
    } finally {
      setBusy(false);
    }
  }

  function mapField(targetProperty: string, sourceField: string) {
    if (!sourceField) return;
    const next = [...mappings.filter((item) => item.target_property !== targetProperty && item.source_field !== sourceField), { source_field: sourceField, target_property: targetProperty }];
    setMappings(next);
    void refreshPreview(next);
  }

  async function save() {
    if (!assetId || !preview || preview.errors.length) return;
    setBusy(true);
    try {
      await saveOntologyDatasourceMapping(objectTypeId, assetId, mappings);
      setMessage("Datasource mapping saved and audited. It is ready for an ontology output node.");
      onSaved();
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not save mapping.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Panel title="Dataset to Ontology Mapping" className="ontology-mapping-panel" action={<StatusBadge value={preview?.status || "NOT_CONFIGURED"} intent={intentOf(CHECK_RESULT, preview?.status || "NOT_CONFIGURED")} />}>
      <div className="mapping-toolbar">
        <label>Source dataset<select value={assetId} onChange={(event) => { setAssetId(event.target.value); setPreview(null); setMappings([]); }}><option value="">Choose dataset</option>{assets.map((asset) => <option value={asset.id} key={asset.id}>{asset.display_name || asset.id}</option>)}</select></label>
        <button onClick={() => loadSuggestions()} disabled={!assetId || busy}>Suggest mappings</button>
        <button onClick={() => refreshPreview()} disabled={!assetId || busy}>Preview objects</button>
        <button className="primary-action" onClick={save} disabled={!preview || Boolean(preview.errors.length) || busy}>Save mapping</button>
      </div>
      {message ? <div className="workbench-status-strip" role="status">{message}</div> : null}
      {preview ? (
        <>
          <DndContext sensors={sensors} onDragEnd={(event) => {
            if (!event.over) return;
            mapField(String(event.over.id).replace("property:", ""),
                     String(event.active.id).replace("field:", ""));
          }}>
          <div className="ontology-mapping-grid">
            <section><h3>Dataset fields</h3><p>Drag a source field onto a target property, or pick it from that property's list.</p><div className="mapping-source-list">{preview.source_fields.map((field) => <SourceField key={field.name} name={field.name} inferredType={field.inferred_type} mapped={Boolean(field.mapped)} />)}</div></section>
            <section><h3>Object properties</h3><p>Required properties must be mapped before saving.</p><div className="mapping-target-list">{preview.target_properties.map((property) => {
              const source = mappings.find((item) => item.target_property === property.name)?.source_field;
              const compatibility = preview.compatibility.find((item) => item.target_property === property.name);
              return <MappingTarget key={property.name} property={property.name} className={classNames("mapping-target", source && "mapped", compatibility && !compatibility.compatible && "incompatible")}><span><strong>{property.name}</strong><small>{property.base_type || property.type}{property.required ? " · required" : ""}</small></span><select aria-label={`Map ${property.name}`} value={source || ""} onChange={(event) => mapField(property.name, event.target.value)}><option value="">Not mapped</option>{preview.source_fields.map((field) => <option value={field.name} key={field.name}>{field.name}</option>)}</select></MappingTarget>;
            })}</div></section>
          </div>
          </DndContext>
          {preview.errors.length || preview.warnings.length ? <DataTable rows={[...preview.errors, ...preview.warnings]} empty="Mapping is valid." /> : null}
          <details className="mapping-preview-drawer" open><summary>Hydrated object preview · {preview.asset.row_count > preview.hydrated_preview.length ? `the first ${preview.hydrated_preview.length.toLocaleString()} of ${preview.asset.row_count.toLocaleString()} rows` : `${preview.hydrated_preview.length.toLocaleString()} rows`}</summary><DataTable rows={preview.hydrated_preview} empty="No objects can be previewed." /></details>
        </>
      ) : <EmptyState inline>Choose a dataset to map fields and preview object hydration.</EmptyState>}
    </Panel>
  );
}

interface OntologyLinkType extends TableRow {
  id: string;
  display_name: string;
  source_object_type_id: string;
  target_object_type_id: string;
  cardinality: string;
}

// Where each object type sits in the relationship designer, in this browser. A
// personal arrangement, like a pane layout: never sent to the server, never part
// of a revision. V8 of GOAL_MOVEMENT_2026-09-12.
const DESIGNER_LAYOUT_KEY = "ontology.relationshipDesigner.layout";

function readDesignerLayout(): Record<string, { x: number; y: number }> {
  try {
    const stored = JSON.parse(window.localStorage.getItem(DESIGNER_LAYOUT_KEY) || "{}");
    return stored && typeof stored === "object" ? stored : {};
  } catch {
    return {};
  }
}

function OntologyRelationshipDesigner({ objectTypes, selectedObjectTypeId }: { objectTypes: OntologyObjectSummary[]; selectedObjectTypeId: string }) {
  const [refreshKey, setRefreshKey] = useState(0);
  const [cardinality, setCardinality] = useState("MANY_TO_MANY");
  const [message, setMessage] = useState("");
  const links = useAsyncState<OntologyLinkType[]>(() => api<OntologyLinkType[]>("/link-types"), [refreshKey]);
  const [nodes, setNodes] = useState<Node<JsonObject>[]>([]);

  // The panel invites arranging, and every arrangement used to be thrown away:
  // positions were rebuilt on a grid whenever the object types loaded *and*
  // whenever a different type was selected, so the designer forgot a person's
  // arrangement on reload and on every click in the resource list. A node keeps
  // the position it has, then the one this browser stored, then its grid slot.
  useEffect(() => {
    const saved = readDesignerLayout();
    setNodes((current) => objectTypes.map((objectType, index) => ({
      id: objectType.id,
      position: current.find((node) => node.id === objectType.id)?.position
        || saved[objectType.id]
        || { x: (index % 4) * 220, y: Math.floor(index / 4) * 130 },
      data: {
        label: objectType.display_name,
        property_count: objectType.property_count,
        selected: objectType.id === selectedObjectTypeId
      },
      className: objectType.id === selectedObjectTypeId ? "ontology-graph-node selected" : "ontology-graph-node",
      style: { borderColor: objectType.id === selectedObjectTypeId ? "#2386a8" : "#7c5aa6" }
    })));
  }, [objectTypes, selectedObjectTypeId]);

  const edges = useMemo<Edge[]>(() => (links.value || []).map((link) => ({
    id: link.id,
    source: link.source_object_type_id,
    target: link.target_object_type_id,
    label: `${link.display_name} · ${link.cardinality.replace(/_/g, " ").toLowerCase()}`,
    type: "smoothstep",
    markerEnd: { type: "arrowclosed" as const }
  })).filter((edge) => objectTypes.some((item) => item.id === edge.source) && objectTypes.some((item) => item.id === edge.target)), [links.value, objectTypes]);

  const onNodesChange = useCallback((changes: NodeChange<Node<JsonObject>>[]) => {
    setNodes((current) => applyNodeChanges(changes, current));
  }, []);

  function keepArrangement(_event: unknown, _node: unknown, dragged: Node<JsonObject>[]) {
    const saved = readDesignerLayout();
    for (const node of dragged) saved[node.id] = node.position;
    try {
      window.localStorage.setItem(DESIGNER_LAYOUT_KEY, JSON.stringify(saved));
    } catch {
      /* not being able to remember an arrangement must not break making one */
    }
  }

  async function createRelationship(connection: Connection) {
    if (!connection.source || !connection.target) return;
    const normalized = `${connection.source}_${connection.target}_link`.replace(/[^a-zA-Z0-9_]/g, "_").slice(0, 96);
    try {
      await postJson<OntologyLinkType>("/link-types", {
        id: normalized,
        display_name: `${connection.source.replace(/_/g, " ")} to ${connection.target.replace(/_/g, " ")}`,
        description: "Created in the visual ontology relationship designer.",
        source_object_type_id: connection.source,
        target_object_type_id: connection.target,
        cardinality
      });
      setMessage("Relationship created and audited.");
      setRefreshKey((key) => key + 1);
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not create relationship.");
    }
  }

  return (
    <Panel
      title="Object and Link Designer"
      className="ontology-relationship-designer"
      action={(
        <label className="inline-field">
          <span>New link cardinality</span>
          <select value={cardinality} onChange={(event) => setCardinality(event.target.value)}>
            <option value="ONE_TO_ONE">One to one</option>
            <option value="ONE_TO_MANY">One to many</option>
            <option value="MANY_TO_MANY">Many to many</option>
          </select>
        </label>
      )}
    >
      <p className="panel-description">Drag object types to arrange the ontology; the arrangement is kept in this browser. Connect node ports to create a governed link type.</p>
      {message ? <div className="workbench-status-strip" role="status">{message}</div> : null}
      <div className="ontology-relationship-canvas" aria-label="Visual ontology relationship designer">
        {nodes.length ? (
          <ReactFlow
            nodes={nodes}
            edges={edges}
            onNodesChange={onNodesChange}
            onNodeDragStop={keepArrangement}
            onConnect={createRelationship}
            nodesDraggable
            nodesConnectable
            defaultViewport={{ x: 20, y: 20, zoom: 0.75 }}
            minZoom={0.25}
          >
            <Background gap={22} color="#d6dde1" />
            <MiniMap pannable zoomable nodeColor={(node) => node.id === selectedObjectTypeId ? "#2386a8" : "#7c5aa6"} />
            <Controls showInteractive={false} />
          </ReactFlow>
        ) : <EmptyState inline>Apply an ontology draft to begin designing relationships.</EmptyState>}
      </div>
    </Panel>
  );
}

function rowName(row: TableRow) {
  return asString(row.name || row.api_name);
}

function rowEditState(row: TableRow): JsonObject {
  return {
    name: rowName(row),
    display_name: asString(row.display_name, rowName(row)),
    base_type: asString(row.base_type, "string"),
    status: asString(row.status, "active"),
    required: Boolean(row.required),
    indexed: Boolean(row.indexed),
    sensitive: Boolean(row.sensitive),
    unique: Boolean(row.unique),
    description: asString(row.description, ""),
    minimum: row.minimum ?? "",
    maximum: row.maximum ?? "",
    exclusive_minimum: row.exclusive_minimum ?? "",
    exclusive_maximum: row.exclusive_maximum ?? "",
    unit: asString(row.unit, ""),
    pattern: asString(row.pattern, ""),
    pattern_flags: asString(row.pattern_flags, ""),
    less_than: asString(row.less_than, ""),
    less_than_or_equals: asString(row.less_than_or_equals, ""),
    equals: asString(row.equals, ""),
    disjoint: asString(row.disjoint, ""),
    enum_text: Array.isArray(row.enum) ? row.enum.join(", ") : ""
  };
}

/** Rules against another property of the same object, as SHACL's property pair constraints (I33). */
const PAIR_RULES = [
  ["less_than", "Must be less than"],
  ["less_than_or_equals", "Must be at most"],
  ["equals", "Must equal"],
  ["disjoint", "Must share no value with"]
] as const;

function propertyPayload(draft: JsonObject): JsonObject {
  const payload = { ...draft };
  const enumText = asString(payload.enum_text).trim();
  payload.enum = enumText ? enumText.split(",").map((value) => value.trim()).filter(Boolean) : [];
  delete payload.enum_text;
  for (const field of ["minimum", "maximum", "exclusive_minimum", "exclusive_maximum"] as const) {
    if (payload[field] === "" || payload[field] === null || payload[field] === undefined) payload[field] = null;
    else payload[field] = Number(payload[field]);
  }
  // Text rules the editor shows empty are sent as cleared, so what it shows is what is saved.
  for (const field of ["pattern_flags", ...PAIR_RULES.map(([key]) => key)] as const) {
    if (payload[field] === "" || payload[field] === undefined) payload[field] = null;
  }
  return payload;
}

function PropertyEditor({
  manager,
  onAddProperty,
  onUpdateProperty,
  onArchiveProperty,
  onReorderProperties,
  onAnalyzeImpact
}: {
  manager: OntologyManagerState;
  onAddProperty: (payload: JsonObject) => Promise<void>;
  onUpdateProperty: (propertyName: string, payload: JsonObject) => Promise<void>;
  onArchiveProperty: (propertyName: string) => Promise<void>;
  onReorderProperties: (order: string[]) => Promise<void>;
  onAnalyzeImpact: (propertyName: string) => Promise<JsonObject>;
}) {
  const [editing, setEditing] = useState(false);
  const [drafts, setDrafts] = useState<Record<string, JsonObject>>({});
  const [newField, setNewField] = useState<JsonObject>({ name: "", display_name: "", base_type: "string", status: "active", required: false, indexed: false, sensitive: false, description: "", unit: "", minimum: "", maximum: "", enum_text: "" });
  const [confirmArchive, setConfirmArchive] = useState("");
  const sensors = useWorkspaceSensors("sortable");
  const [impactMessage, setImpactMessage] = useState("");
  const rows = manager.cards.properties.rows;

  useEffect(() => {
    setDrafts(Object.fromEntries(rows.map((row) => [rowName(row), rowEditState(row)])));
  }, [manager.object_type.id, rows.length]);

  function updateDraft(name: string, patch: JsonObject) {
    setDrafts((current) => ({ ...current, [name]: { ...(current[name] || {}), ...patch } }));
  }

  async function addField() {
    const name = asString(newField.name).trim();
    if (!name) return;
    await onAddProperty(propertyPayload(newField));
    setNewField({ name: "", display_name: "", base_type: "string", status: "active", required: false, indexed: false, sensitive: false, description: "", unit: "", minimum: "", maximum: "", enum_text: "" });
  }

  async function saveRow(originalName: string) {
    await onUpdateProperty(originalName, propertyPayload(drafts[originalName] || {}));
  }

  async function archiveRow(name: string) {
    if (confirmArchive !== name) {
      const impact = await onAnalyzeImpact(name);
      const summary = impact.summary as JsonObject | undefined;
      setImpactMessage(`${asString(impact.severity, "LOW")} impact: ${formatValue(summary?.objects || 0)} objects and ${formatValue(summary?.pipelines || 0)} pipelines may be affected. Confirm to archive; values remain recoverable.`);
      setConfirmArchive(name);
      return;
    }
    await onArchiveProperty(name);
    setConfirmArchive("");
    setImpactMessage("");
  }

  function orderedNames() {
    return rows.map(rowName).filter(Boolean);
  }

  async function moveByButton(name: string, delta: number) {
    const order = orderedNames();
    const index = order.indexOf(name);
    const nextIndex = index + delta;
    if (index < 0 || nextIndex < 0 || nextIndex >= order.length) return;
    const [item] = order.splice(index, 1);
    order.splice(nextIndex, 0, item);
    await onReorderProperties(order);
  }


  return (
    <Panel title={`Properties ${manager.cards.properties.count}`} className="property-panel" action={<button onClick={() => setEditing((value) => !value)}>{editing ? "Done" : "Edit fields"}</button>}>
      {editing ? (
        <div className="property-editor">
          {impactMessage ? <div className="ontology-impact-warning" role="alert">{impactMessage}</div> : null}
          <div className="property-add-row">
            <input value={asString(newField.name)} onChange={(event) => setNewField({ ...newField, name: event.target.value })} placeholder="newFieldName" />
            <select value={asString(newField.base_type, "string")} onChange={(event) => setNewField({ ...newField, base_type: event.target.value })}>
              {BASE_TYPE_OPTIONS.map((type) => <option key={type} value={type}>{type}</option>)}
            </select>
            <label>
              <input type="checkbox" checked={Boolean(newField.required)} onChange={(event) => setNewField({ ...newField, required: event.target.checked })} />
              Required
            </label>
            <input value={asString(newField.description)} onChange={(event) => setNewField({ ...newField, description: event.target.value })} placeholder="Description" />
            <button onClick={addField}>Add field</button>
            <details className="property-advanced">
              <summary>Constraints, indexing, and display</summary>
              <div className="property-advanced-grid">
                <label><span>Display name</span><input value={asString(newField.display_name)} onChange={(event) => setNewField({ ...newField, display_name: event.target.value })} placeholder="Human-readable label" /></label>
                <label><span>Unit</span><input value={asString(newField.unit)} onChange={(event) => setNewField({ ...newField, unit: event.target.value })} placeholder="psi, deg C, km/h" /></label>
                <label><span>Minimum</span><input type="number" value={asString(newField.minimum)} onChange={(event) => setNewField({ ...newField, minimum: event.target.value })} /></label>
                <label><span>Maximum</span><input type="number" value={asString(newField.maximum)} onChange={(event) => setNewField({ ...newField, maximum: event.target.value })} /></label>
                <label><span>Enum values</span><input value={asString(newField.enum_text)} onChange={(event) => setNewField({ ...newField, enum_text: event.target.value })} placeholder="RUNNING, DEGRADED, OFFLINE" /></label>
                <label className="checkbox-field"><input type="checkbox" checked={Boolean(newField.indexed)} onChange={(event) => setNewField({ ...newField, indexed: event.target.checked })} />Indexed</label>
                <label className="checkbox-field"><input type="checkbox" checked={Boolean(newField.sensitive)} onChange={(event) => setNewField({ ...newField, sensitive: event.target.checked })} />Sensitive / masked</label>
              </div>
            </details>
          </div>
          <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={(event) => {
            if (!event.over || event.active.id === event.over.id) return;
            const order = orderedNames();
            void onReorderProperties(arrayMove(
              order,
              order.indexOf(String(event.active.id)),
              order.indexOf(String(event.over.id))));
          }}>
          <SortableContext items={orderedNames()} strategy={verticalListSortingStrategy}>
          <div className="property-field-list">
            {rows.map((row) => {
              const name = rowName(row);
              const draft = drafts[name] || rowEditState(row);
              return (
                <SortablePropertyRow key={name} name={name}>
                  <input value={asString(draft.name)} onChange={(event) => updateDraft(name, { name: event.target.value })} />
                  <select value={asString(draft.base_type, "string")} onChange={(event) => updateDraft(name, { base_type: event.target.value })}>
                    {BASE_TYPE_OPTIONS.map((type) => <option key={type} value={type}>{type}</option>)}
                  </select>
                  <select value={asString(draft.status, "active")} onChange={(event) => updateDraft(name, { status: event.target.value })}>
                    {STATUS_OPTIONS.map((status) => <option key={status} value={status}>{status}</option>)}
                  </select>
                  <label>
                    <input type="checkbox" checked={Boolean(draft.required)} onChange={(event) => updateDraft(name, { required: event.target.checked })} />
                    Required
                  </label>
                  <input value={asString(draft.description)} onChange={(event) => updateDraft(name, { description: event.target.value })} placeholder="Description" />
                  <button onClick={() => saveRow(name)}>Save</button>
                  <button aria-label={`Move ${name} up`} onClick={() => moveByButton(name, -1)}>Up</button>
                  <button aria-label={`Move ${name} down`} onClick={() => moveByButton(name, 1)}>Down</button>
                  <button disabled={row.can_delete === false} onClick={() => archiveRow(name)}>
                    {confirmArchive === name ? "Confirm archive" : "Archive"}
                  </button>
                  <details className="property-advanced">
                    <summary>Constraints, indexing, and display</summary>
                    <div className="property-advanced-grid">
                      <label><span>Display name</span><input value={asString(draft.display_name)} onChange={(event) => updateDraft(name, { display_name: event.target.value })} /></label>
                      <label><span>Unit</span><input value={asString(draft.unit)} onChange={(event) => updateDraft(name, { unit: event.target.value })} placeholder="Optional unit" /></label>
                      <label><span>Minimum</span><input type="number" value={asString(draft.minimum)} onChange={(event) => updateDraft(name, { minimum: event.target.value })} /></label>
                      <label><span>Maximum</span><input type="number" value={asString(draft.maximum)} onChange={(event) => updateDraft(name, { maximum: event.target.value })} /></label>
                      <label><span>Enum values</span><input value={asString(draft.enum_text)} onChange={(event) => updateDraft(name, { enum_text: event.target.value })} placeholder="Comma-separated" /></label>
                      <label><span>Strict minimum</span><input type="number" value={asString(draft.exclusive_minimum)} onChange={(event) => updateDraft(name, { exclusive_minimum: event.target.value })} placeholder="Greater than" /></label>
                      <label><span>Strict maximum</span><input type="number" value={asString(draft.exclusive_maximum)} onChange={(event) => updateDraft(name, { exclusive_maximum: event.target.value })} placeholder="Less than" /></label>
                      <label><span>Pattern</span><input value={asString(draft.pattern)} onChange={(event) => updateDraft(name, { pattern: event.target.value })} placeholder="Optional regex" /></label>
                      <label><span>Pattern flags</span><input value={asString(draft.pattern_flags)} onChange={(event) => updateDraft(name, { pattern_flags: event.target.value })} placeholder="i, m, s or q" /></label>
                      {PAIR_RULES.map(([key, label]) => (
                        <label key={key}><span>{label}</span>
                          <select value={asString(draft[key])} onChange={(event) => updateDraft(name, { [key]: event.target.value })}>
                            <option value="">No rule</option>
                            {rows.map(rowName).filter((other) => other && other !== name).map((other) => <option key={other} value={other}>{other}</option>)}
                          </select>
                        </label>
                      ))}
                      <label className="checkbox-field"><input type="checkbox" checked={Boolean(draft.indexed)} onChange={(event) => updateDraft(name, { indexed: event.target.checked })} />Indexed</label>
                      <label className="checkbox-field"><input type="checkbox" checked={Boolean(draft.sensitive)} onChange={(event) => updateDraft(name, { sensitive: event.target.checked })} />Sensitive / masked</label>
                      <label className="checkbox-field"><input type="checkbox" checked={Boolean(draft.unique)} onChange={(event) => updateDraft(name, { unique: event.target.checked })} />Unique across objects</label>
                    </div>
                  </details>
                </SortablePropertyRow>
              );
            })}
          </div>
          </SortableContext>
          </DndContext>
        </div>
      ) : (
        <DataTable rows={rows} />
      )}
    </Panel>
  );
}


/** A dataset field, draggable onto a property and listed in every property's select. */
function SourceField({ name, inferredType, mapped }: {
  name: string;
  inferredType?: string;
  mapped: boolean;
}) {
  const draggable = useDraggable({ id: `field:${name}` });
  return (
    <button
      ref={draggable.setNodeRef}
      className={classNames(mapped && "mapped")}
      style={draggable.isDragging ? { opacity: 0.5 } : undefined}
      {...draggable.attributes}
      {...draggable.listeners}
    ><strong>{name}</strong><small>{inferredType}</small></button>
  );
}

/** A target property, and the region a source field can be dropped onto. */
function MappingTarget({ property, className, children }: {
  property: string;
  className: string;
  children: ReactNode;
}) {
  const droppable = useDroppable({ id: `property:${property}` });
  return (
    <div ref={droppable.setNodeRef} className={droppable.isOver ? `${className} drag-active` : className}>
      {children}
    </div>
  );
}

/**
 * A property row, reorderable by its grip.
 *
 * The row itself is not the drag target: it holds seven inputs and a details
 * disclosure, and making all of that draggable is why the native version fought
 * with text selection. The grip is a button, so this list is now reorderable
 * from the keyboard as well as by pointer — which `Up` and `Down` already did,
 * and the drag never could.
 */
function SortablePropertyRow({ name, children }: { name: string; children: ReactNode }) {
  const sortable = useSortable({ id: name });
  return (
    <article
      ref={sortable.setNodeRef}
      style={sortableStyle(sortable.transform, sortable.transition, sortable.isDragging)}
      className="property-field-row"
    >
      <DragHandle label={name} grip={sortable} className="drag-handle" />
      {children}
    </article>
  );
}
