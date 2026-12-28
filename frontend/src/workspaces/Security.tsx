import { useState, type ReactNode } from "react";
import { Tabs } from "../components/layout/Tabs";
import {
  DataTable,
  DeveloperEvidence,
  EmptyState,
  ErrorBanner,
  KeyValueGrid,
  LoadingState,
  Metric,
  Panel,
  StatusBadge
} from "../components/data/DataDisplay";
import { useAsyncState } from "../hooks/useAsyncState";
import { getAuthSession, isPlatformAdministrator } from "../api/authApi";
import { serverMessage } from "../lib/serverMessage";
import {
  assignResourceMarking,
  bootstrapMarkingManager,
  checkClassificationAccess,
  checkProjectAccess,
  cipherDecrypt,
  cipherEncrypt,
  cipherHash,
  createCipherChannel,
  grantCipherLicense,
  createClassification,
  createClearance,
  createMarking,
  createProject,
  createProjectGrant,
  createRole,
  createScheme,
  decideAccess,
  grantMarking,
  listCipherChannels,
  listClassifications,
  listMarkingGrants,
  listMarkings,
  listProjectGrants,
  listProjects,
  listRoles,
  listSchemes,
  MARKING_MANAGER_PERMISSIONS,
  revokeMarkingGrant,
  type AccessDecisionResult,
  type ClassificationCheckResult,
  type ClearanceResult,
  type DecryptResult,
  type EncryptResult,
  type HashResult,
  type Marking,
  type ProjectAccessCheckResult
} from "../api/securityApi";

const TABS = [
  { id: "markings", label: "Markings" },
  { id: "classification", label: "Classification / CBAC" },
  { id: "projects", label: "Projects & Roles" },
  { id: "cipher", label: "Cipher" }
] as const;

type TabId = (typeof TABS)[number]["id"];

// ---------------------------------------------------------------------------
// Shared helpers
// ---------------------------------------------------------------------------

function csv(value: string): string[] {
  return value
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
}

function parseGroups(text: string): string[][] {
  return text
    .split("\n")
    .map((line) => csv(line))
    .filter((group) => group.length > 0);
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label>
      <span>{label}</span>
      {children}
    </label>
  );
}

function DecisionBanner({ allowed, detail }: { allowed: boolean; detail: string }) {
  return (
    <div className="button-row" style={{ alignItems: "center", gap: 10 }}>
      <StatusBadge value={allowed ? "allowed" : "denied"} intent={allowed ? "success" : "danger"} />
      <strong>{allowed ? "ALLOWED" : "DENIED"}</strong>
      <span>{detail}</span>
    </div>
  );
}

export function Security() {
  const [tab, setTab] = useState<TabId>("markings");
  const [refreshKey, setRefreshKey] = useState(0);
  const bump = () => setRefreshKey((key) => key + 1);

  return (
    <section className="workbench-page">
      <header className="workspace-header">
        <div>
          <span>SG</span>
          <strong>Security &amp; Governance</strong>
        </div>
        <Tabs label="Security & Governance views" items={TABS} value={tab} onChange={setTab} />
        <div className="button-row">
          <button onClick={bump}>Refresh</button>
        </div>
      </header>
      {tab === "markings" && <MarkingsSection refreshKey={refreshKey} onChange={bump} />}
      {tab === "classification" && <ClassificationSection refreshKey={refreshKey} onChange={bump} />}
      {tab === "projects" && <ProjectsSection refreshKey={refreshKey} onChange={bump} />}
      {tab === "cipher" && <CipherSection refreshKey={refreshKey} onChange={bump} />}
    </section>
  );
}

interface SectionProps {
  refreshKey: number;
  onChange: () => void;
}

// ---------------------------------------------------------------------------
// Markings
// ---------------------------------------------------------------------------

function MarkingsSection({ refreshKey, onChange }: SectionProps) {
  const markings = useAsyncState(listMarkings, [refreshKey]);
  const [error, setError] = useState("");

  const [newMarking, setNewMarking] = useState({ display_name: "", category: "PII", description: "" });
  const [grant, setGrant] = useState({ marking_id: "", principal: "" });
  const [resource, setResource] = useState({ resource_id: "", marking_id: "" });
  const [decision, setDecision] = useState({ principal: "", resource_id: "" });
  const [decisionResult, setDecisionResult] = useState<AccessDecisionResult | null>(null);

  const markingOptions = markings.value || [];

  async function run(fn: () => Promise<void>) {
    setError("");
    try {
      await fn();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  return (
    <>
      <ErrorBanner message={error || markings.error} />
      {markings.loading && <LoadingState label="Loading markings..." />}
      <div className="grid metrics">
        <Metric label="Markings" value={markingOptions.length} />
      </div>
      <div className="two-col">
        <Panel title="Markings">
          <DataTable rows={markingOptions} empty="No markings yet." />
        </Panel>
        <Panel title="Create Marking">
          <div className="metadata-edit-grid">
            <Field label="Display name">
              <input
                value={newMarking.display_name}
                onChange={(event) => setNewMarking({ ...newMarking, display_name: event.target.value })}
                placeholder="Personally Identifiable Information"
              />
            </Field>
            <Field label="Category">
              <input
                value={newMarking.category}
                onChange={(event) => setNewMarking({ ...newMarking, category: event.target.value })}
                placeholder="PII / PHI / SECRET / CUI"
              />
            </Field>
            <Field label="Description">
              <input
                value={newMarking.description}
                onChange={(event) => setNewMarking({ ...newMarking, description: event.target.value })}
              />
            </Field>
            <div className="button-row">
              <button
                disabled={!newMarking.display_name || !newMarking.category}
                onClick={() =>
                  run(async () => {
                    await createMarking({
                      display_name: newMarking.display_name,
                      category: newMarking.category,
                      description: newMarking.description || undefined
                    });
                    setNewMarking({ display_name: "", category: "PII", description: "" });
                    onChange();
                  })
                }
              >
                Create marking
              </button>
            </div>
          </div>
        </Panel>
      </div>
      <div className="two-col">
        <Panel title="Grant Marking to Principal">
          <div className="metadata-edit-grid">
            <Field label="Marking">
              <select value={grant.marking_id} onChange={(event) => setGrant({ ...grant, marking_id: event.target.value })}>
                <option value="">Choose marking</option>
                {markingOptions.map((marking) => (
                  <option key={marking.id} value={marking.id}>
                    {marking.display_name} ({marking.id})
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Principal">
              <input
                value={grant.principal}
                onChange={(event) => setGrant({ ...grant, principal: event.target.value })}
                placeholder="user:alice or group:analysts"
              />
            </Field>
            <div className="button-row">
              <button
                disabled={!grant.marking_id || !grant.principal}
                onClick={() =>
                  run(async () => {
                    await grantMarking(grant.marking_id, grant.principal);
                    setGrant({ marking_id: "", principal: "" });
                    onChange();
                  })
                }
              >
                Grant marking
              </button>
            </div>
          </div>
        </Panel>
        <Panel title="Assign Marking to Resource">
          <div className="metadata-edit-grid">
            <Field label="Resource id">
              <input
                value={resource.resource_id}
                onChange={(event) => setResource({ ...resource, resource_id: event.target.value })}
                placeholder="dataset id"
              />
            </Field>
            <Field label="Marking">
              <select value={resource.marking_id} onChange={(event) => setResource({ ...resource, marking_id: event.target.value })}>
                <option value="">Choose marking</option>
                {markingOptions.map((marking) => (
                  <option key={marking.id} value={marking.id}>
                    {marking.display_name} ({marking.id})
                  </option>
                ))}
              </select>
            </Field>
            <div className="button-row">
              <button
                disabled={!resource.resource_id || !resource.marking_id}
                onClick={() =>
                  run(async () => {
                    await assignResourceMarking({
                      resource_id: resource.resource_id,
                      marking_id: resource.marking_id
                    });
                    setResource({ resource_id: "", marking_id: "" });
                    onChange();
                  })
                }
              >
                Assign marking
              </button>
            </div>
          </div>
        </Panel>
      </div>
      <MarkingGrantsPanel markings={markingOptions} refreshKey={refreshKey} onChange={onChange} />
      <Panel title="Access Decision (resource markings vs. principal grants)">
        <div className="metadata-edit-grid">
          <Field label="Principal">
            <input
              value={decision.principal}
              onChange={(event) => setDecision({ ...decision, principal: event.target.value })}
              placeholder="user:alice"
            />
          </Field>
          <Field label="Resource id">
            <input
              value={decision.resource_id}
              onChange={(event) => setDecision({ ...decision, resource_id: event.target.value })}
              placeholder="dataset id"
            />
          </Field>
          <div className="button-row">
            <button
              disabled={!decision.principal || !decision.resource_id}
              onClick={() =>
                run(async () => {
                  setDecisionResult(
                    await decideAccess({ principal: decision.principal, resource_id: decision.resource_id })
                  );
                })
              }
            >
              Evaluate access
            </button>
          </div>
        </div>
        {decisionResult ? (
          <>
            <DecisionBanner
              allowed={decisionResult.allowed}
              detail={
                decisionResult.missing_markings.length
                  ? `missing: ${decisionResult.missing_markings.join(", ")}`
                  : "principal holds every required marking"
              }
            />
            <KeyValueGrid
              data={{
                required_markings: decisionResult.required_markings.join(", ") || "none",
                held_markings: decisionResult.held_markings.join(", ") || "none",
                missing_markings: decisionResult.missing_markings.join(", ") || "none"
              }}
            />
          </>
        ) : null}
      </Panel>
    </>
  );
}

/**
 * Who holds what on one marking, with a Revoke on each grant (N6 of PLAN_EVALS_ROUND_2026-12-28). The
 * server refuses to revoke a marking's last manager grant (409) and refuses anyone without `manage` on
 * it (403); either way its sentence is shown. A marking with no manager -- one made before creators
 * became its managers -- offers "Name a first manager", which only a platform-wide administrator may
 * use: hidden when the session says the caller is not one, shown (and the server's 403 with it) when
 * the session could not be read.
 */
function MarkingGrantsPanel({ markings, refreshKey, onChange }: { markings: Marking[]; refreshKey: number; onChange: () => void }) {
  const [chosen, setChosen] = useState("");
  const [version, setVersion] = useState(0);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [manager, setManager] = useState("");
  const markingId = markings.some((marking) => marking.id === chosen) ? chosen : markings[0]?.id || "";
  const marking = markings.find((item) => item.id === markingId);
  const grants = useAsyncState(
    () => (markingId ? listMarkingGrants(markingId) : Promise.resolve([])),
    [markingId, refreshKey, version]
  );
  const session = useAsyncState(getAuthSession, []);
  const rows = grants.value || [];
  const managed = rows.some((grant) => MARKING_MANAGER_PERMISSIONS.includes(grant.permission));
  // Unknown when the session could not be read: the control stays, and the server decides.
  const mayBootstrap = session.value ? isPlatformAdministrator(session.value) : !session.loading;
  const label = marking ? marking.display_name || marking.id : markingId;

  async function act(name: string, operation: () => Promise<string>) {
    setBusy(name); setError(""); setNotice("");
    try {
      setNotice(await operation());
      setVersion((value) => value + 1);
      onChange();
    } catch (cause) {
      setError(serverMessage(cause));
    } finally {
      setBusy("");
    }
  }

  return (
    <Panel title="Marking Grants">
      <div className="metadata-edit-grid">
        <Field label="Marking">
          <select aria-label="Marking whose grants are shown" value={markingId} onChange={(event) => { setChosen(event.target.value); setError(""); setNotice(""); }}>
            {!markings.length ? <option value="">No markings</option> : null}
            {markings.map((item) => (
              <option key={item.id} value={item.id}>
                {item.display_name} ({item.id})
              </option>
            ))}
          </select>
        </Field>
      </div>
      <ErrorBanner message={error || grants.error} />
      <div className="inline-success" role="status">{notice}</div>
      {grants.loading ? <LoadingState label="Loading grants..." /> : null}
      {markingId && !grants.loading && !grants.error ? (
        rows.length ? (
          <div className="table-wrap" tabIndex={0} role="region" aria-label="Scrollable grants table">
            <table aria-label={`Grants on ${label}`}>
              <thead>
                <tr><th>Principal</th><th>Permission</th><th>Granted</th><th>Revoke</th></tr>
              </thead>
              <tbody>
                {rows.map((grant) => (
                  <tr key={grant.id}>
                    <td>{grant.principal}</td>
                    <td>{grant.permission === "*" ? "full (*)" : grant.permission}</td>
                    <td>{grant.created_at ? new Date(grant.created_at * 1000).toLocaleString() : "not recorded"}</td>
                    <td>
                      <button
                        aria-label={`Revoke ${grant.permission === "*" ? "full" : grant.permission} grant of ${grant.principal}`}
                        disabled={!!busy}
                        onClick={() => void act("revoke", async () => {
                          await revokeMarkingGrant(markingId, grant.id);
                          return `Revoked ${grant.principal}'s ${grant.permission === "*" ? "full" : grant.permission} grant on ${label}`;
                        })}
                      >
                        Revoke
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <EmptyState inline>No grants on {label}.</EmptyState>
        )
      ) : null}
      {markingId && grants.value && !grants.loading && !grants.error && !managed ? (
        <div className="metadata-edit-grid">
          <p role="note">No one manages {label}, so no one can grant or revoke on it.{mayBootstrap ? "" : " Only a platform-wide administrator can name its first manager."}</p>
          {mayBootstrap ? (
            <>
              <Field label="First manager">
                <input aria-label="First manager" value={manager} onChange={(event) => setManager(event.target.value)} placeholder="user:alice (blank: you)" />
              </Field>
              <div className="button-row">
                <button
                  disabled={!!busy}
                  onClick={() => void act("bootstrap", async () => {
                    const grant = await bootstrapMarkingManager(markingId, manager);
                    setManager("");
                    return `${grant.principal} now manages ${label}`;
                  })}
                >
                  Name a first manager
                </button>
              </div>
            </>
          ) : null}
        </div>
      ) : null}
    </Panel>
  );
}

// ---------------------------------------------------------------------------
// Classification / CBAC
// ---------------------------------------------------------------------------

function ClassificationSection({ refreshKey, onChange }: SectionProps) {
  const schemes = useAsyncState(listSchemes, [refreshKey]);
  const classifications = useAsyncState(listClassifications, [refreshKey]);
  const [error, setError] = useState("");

  const [newScheme, setNewScheme] = useState({ display_name: "", levels: "unclassified, confidential, secret, top_secret", groups: "" });
  const [newClassification, setNewClassification] = useState({ scheme_id: "", kind: "data", level: "", categories: "" });
  const [newClearance, setNewClearance] = useState({ principal_id: "", scheme_id: "", max_level: "", categories: "" });
  const [clearanceResult, setClearanceResult] = useState<ClearanceResult | null>(null);
  const [check, setCheck] = useState({ principal_id: "", classification_id: "" });
  const [checkResult, setCheckResult] = useState<ClassificationCheckResult | null>(null);

  const schemeOptions = schemes.value || [];
  const classificationOptions = classifications.value || [];
  const selectedScheme = schemeOptions.find((scheme) => scheme.id === newClassification.scheme_id);

  async function run(fn: () => Promise<void>) {
    setError("");
    try {
      await fn();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  return (
    <>
      <ErrorBanner message={error || schemes.error || classifications.error} />
      {(schemes.loading || classifications.loading) && <LoadingState label="Loading classification model..." />}
      <div className="grid metrics">
        <Metric label="Schemes" value={schemeOptions.length} />
        <Metric label="Classifications" value={classificationOptions.length} />
      </div>
      <div className="two-col">
        <Panel title="Classification Schemes">
          <DataTable rows={schemeOptions} empty="No schemes yet." />
        </Panel>
        <Panel title="Create Scheme">
          <div className="metadata-edit-grid">
            <Field label="Display name">
              <input
                value={newScheme.display_name}
                onChange={(event) => setNewScheme({ ...newScheme, display_name: event.target.value })}
              />
            </Field>
            <Field label="Levels (low to high, comma separated)">
              <input value={newScheme.levels} onChange={(event) => setNewScheme({ ...newScheme, levels: event.target.value })} />
            </Field>
            <Field label="Category groups (one OR-group per line, comma separated)">
              <textarea
                value={newScheme.groups}
                onChange={(event) => setNewScheme({ ...newScheme, groups: event.target.value })}
                placeholder={"NATO, FVEY\nNOFORN"}
              />
            </Field>
            <div className="button-row">
              <button
                disabled={!newScheme.display_name || csv(newScheme.levels).length === 0}
                onClick={() =>
                  run(async () => {
                    await createScheme({
                      display_name: newScheme.display_name,
                      levels: csv(newScheme.levels),
                      category_groups: parseGroups(newScheme.groups)
                    });
                    setNewScheme({ display_name: "", levels: "", groups: "" });
                    onChange();
                  })
                }
              >
                Create scheme
              </button>
            </div>
          </div>
        </Panel>
      </div>
      <div className="two-col">
        <Panel title="Classifications">
          <DataTable rows={classificationOptions} empty="No classifications yet." />
        </Panel>
        <Panel title="Apply Classification">
          <div className="metadata-edit-grid">
            <Field label="Scheme">
              <select
                value={newClassification.scheme_id}
                onChange={(event) => setNewClassification({ ...newClassification, scheme_id: event.target.value, level: "" })}
              >
                <option value="">Choose scheme</option>
                {schemeOptions.map((scheme) => (
                  <option key={scheme.id} value={scheme.id}>
                    {scheme.display_name} ({scheme.id})
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Kind">
              <select
                value={newClassification.kind}
                onChange={(event) => setNewClassification({ ...newClassification, kind: event.target.value })}
              >
                <option value="file">file</option>
                <option value="data">data</option>
                <option value="project">project</option>
              </select>
            </Field>
            <Field label="Level">
              <select
                value={newClassification.level}
                onChange={(event) => setNewClassification({ ...newClassification, level: event.target.value })}
                disabled={!selectedScheme}
              >
                <option value="">Choose level</option>
                {(selectedScheme?.levels || []).map((level) => (
                  <option key={level} value={level}>
                    {level}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Categories (comma separated)">
              <input
                value={newClassification.categories}
                onChange={(event) => setNewClassification({ ...newClassification, categories: event.target.value })}
              />
            </Field>
            <div className="button-row">
              <button
                disabled={!newClassification.scheme_id || !newClassification.level}
                onClick={() =>
                  run(async () => {
                    await createClassification({
                      scheme_id: newClassification.scheme_id,
                      kind: newClassification.kind,
                      level: newClassification.level,
                      categories: csv(newClassification.categories)
                    });
                    setNewClassification({ scheme_id: "", kind: "data", level: "", categories: "" });
                    onChange();
                  })
                }
              >
                Apply classification
              </button>
            </div>
          </div>
        </Panel>
      </div>
      <div className="two-col">
        <Panel title="Grant Clearance">
          <div className="metadata-edit-grid">
            <Field label="Principal id">
              <input
                value={newClearance.principal_id}
                onChange={(event) => setNewClearance({ ...newClearance, principal_id: event.target.value })}
              />
            </Field>
            <Field label="Scheme">
              <select
                value={newClearance.scheme_id}
                onChange={(event) => setNewClearance({ ...newClearance, scheme_id: event.target.value, max_level: "" })}
              >
                <option value="">Choose scheme</option>
                {schemeOptions.map((scheme) => (
                  <option key={scheme.id} value={scheme.id}>
                    {scheme.display_name} ({scheme.id})
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Max level">
              <select
                value={newClearance.max_level}
                onChange={(event) => setNewClearance({ ...newClearance, max_level: event.target.value })}
                disabled={!newClearance.scheme_id}
              >
                <option value="">Choose level</option>
                {(schemeOptions.find((scheme) => scheme.id === newClearance.scheme_id)?.levels || []).map((level) => (
                  <option key={level} value={level}>
                    {level}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Categories (comma separated)">
              <input
                value={newClearance.categories}
                onChange={(event) => setNewClearance({ ...newClearance, categories: event.target.value })}
              />
            </Field>
            <div className="button-row">
              <button
                disabled={!newClearance.principal_id || !newClearance.scheme_id || !newClearance.max_level}
                onClick={() =>
                  run(async () => {
                    setClearanceResult(
                      await createClearance({
                        principal_id: newClearance.principal_id,
                        scheme_id: newClearance.scheme_id,
                        max_level: newClearance.max_level,
                        categories: csv(newClearance.categories)
                      })
                    );
                    onChange();
                  })
                }
              >
                Grant clearance
              </button>
            </div>
          </div>
          {clearanceResult ? <KeyValueGrid data={{ id: clearanceResult.id, principal_id: clearanceResult.principal_id, max_level: clearanceResult.max_level }} /> : null}
        </Panel>
        <Panel title="Check Access (CBAC)">
          <div className="metadata-edit-grid">
            <Field label="Principal id">
              <input value={check.principal_id} onChange={(event) => setCheck({ ...check, principal_id: event.target.value })} />
            </Field>
            <Field label="Classification">
              <select value={check.classification_id} onChange={(event) => setCheck({ ...check, classification_id: event.target.value })}>
                <option value="">Choose classification</option>
                {classificationOptions.map((cls) => (
                  <option key={cls.id} value={cls.id}>
                    {cls.kind}:{cls.level} ({cls.id})
                  </option>
                ))}
              </select>
            </Field>
            <div className="button-row">
              <button
                disabled={!check.principal_id || !check.classification_id}
                onClick={() =>
                  run(async () => {
                    setCheckResult(
                      await checkClassificationAccess({ principal_id: check.principal_id, classification_id: check.classification_id })
                    );
                  })
                }
              >
                Check access
              </button>
            </div>
          </div>
          {checkResult ? (
            <>
              <DecisionBanner allowed={checkResult.allowed} detail={checkResult.reason} />
              <KeyValueGrid
                data={{
                  reason: checkResult.reason,
                  level_ok: checkResult.level_ok,
                  required_level: checkResult.required_level ?? "n/a",
                  clearance_level: checkResult.clearance_level ?? "n/a",
                  category_failures: checkResult.category_failures.join("; ") || "none"
                }}
              />
            </>
          ) : null}
        </Panel>
      </div>
    </>
  );
}

// ---------------------------------------------------------------------------
// Projects & Roles
// ---------------------------------------------------------------------------

function ProjectsSection({ refreshKey, onChange }: SectionProps) {
  const projects = useAsyncState(listProjects, [refreshKey]);
  const roles = useAsyncState(listRoles, [refreshKey]);
  const [error, setError] = useState("");

  const [selectedProject, setSelectedProject] = useState("");
  const grants = useAsyncState(
    () => (selectedProject ? listProjectGrants(selectedProject) : Promise.resolve([])),
    [selectedProject, refreshKey]
  );

  const [newProject, setNewProject] = useState({ display_name: "", description: "", organization: "default" });
  const [newRole, setNewRole] = useState({ display_name: "", permissions: "viewer, editor, owner" });
  const [newGrant, setNewGrant] = useState({ principal: "", role_id: "" });
  const [accessCheck, setAccessCheck] = useState({ project_id: "", principal: "", permission: "" });
  const [accessResult, setAccessResult] = useState<ProjectAccessCheckResult | null>(null);

  const projectOptions = projects.value || [];
  const roleOptions = roles.value || [];

  async function run(fn: () => Promise<void>) {
    setError("");
    try {
      await fn();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  return (
    <>
      <ErrorBanner message={error || projects.error || roles.error || grants.error} />
      {(projects.loading || roles.loading) && <LoadingState label="Loading projects and roles..." />}
      <div className="grid metrics">
        <Metric label="Projects" value={projectOptions.length} />
        <Metric label="Roles" value={roleOptions.length} />
      </div>
      <div className="two-col">
        <Panel title="Projects">
          <DataTable rows={projectOptions} empty="No projects yet." />
        </Panel>
        <Panel title="Create Project">
          <div className="metadata-edit-grid">
            <Field label="Display name">
              <input value={newProject.display_name} onChange={(event) => setNewProject({ ...newProject, display_name: event.target.value })} />
            </Field>
            <Field label="Description">
              <input value={newProject.description} onChange={(event) => setNewProject({ ...newProject, description: event.target.value })} />
            </Field>
            <Field label="Organization">
              <input value={newProject.organization} onChange={(event) => setNewProject({ ...newProject, organization: event.target.value })} />
            </Field>
            <div className="button-row">
              <button
                disabled={!newProject.display_name}
                onClick={() =>
                  run(async () => {
                    await createProject({
                      display_name: newProject.display_name,
                      description: newProject.description || undefined,
                      organization: newProject.organization || undefined
                    });
                    setNewProject({ display_name: "", description: "", organization: "default" });
                    onChange();
                  })
                }
              >
                Create project
              </button>
            </div>
          </div>
        </Panel>
      </div>
      <div className="two-col">
        <Panel title="Roles">
          <DataTable rows={roleOptions} empty="No roles yet." />
        </Panel>
        <Panel title="Create Role">
          <div className="metadata-edit-grid">
            <Field label="Display name">
              <input value={newRole.display_name} onChange={(event) => setNewRole({ ...newRole, display_name: event.target.value })} />
            </Field>
            <Field label="Permissions (comma separated)">
              <input value={newRole.permissions} onChange={(event) => setNewRole({ ...newRole, permissions: event.target.value })} />
            </Field>
            <div className="button-row">
              <button
                disabled={!newRole.display_name}
                onClick={() =>
                  run(async () => {
                    await createRole({ display_name: newRole.display_name, permissions: csv(newRole.permissions) });
                    setNewRole({ display_name: "", permissions: "" });
                    onChange();
                  })
                }
              >
                Create role
              </button>
            </div>
          </div>
        </Panel>
      </div>
      <div className="two-col">
        <Panel
          title="Project Role Grants"
          action={
            <select aria-label="Project for role grants" value={selectedProject} onChange={(event) => setSelectedProject(event.target.value)}>
              <option value="">Choose project</option>
              {projectOptions.map((project) => (
                <option key={project.id} value={project.id}>
                  {project.display_name} ({project.id})
                </option>
              ))}
            </select>
          }
        >
          {/* GOAL_FOUNDATIONS A4: these grants are recorded, and answer the access check
              below, but no data read consults them; tenancy memberships do (decision O). */}
          <p className="panel-description" role="note">
            These grants do not govern data access. Reads are scoped by project memberships, so a
            grant here lets no one read a project's data.
          </p>
          {selectedProject ? (
            <>
              <DataTable rows={grants.value || []} empty="No grants on this project yet." />
              <div className="metadata-edit-grid">
                <Field label="Principal">
                  <input value={newGrant.principal} onChange={(event) => setNewGrant({ ...newGrant, principal: event.target.value })} />
                </Field>
                <Field label="Role">
                  <select value={newGrant.role_id} onChange={(event) => setNewGrant({ ...newGrant, role_id: event.target.value })}>
                    <option value="">Choose role</option>
                    {roleOptions.map((role) => (
                      <option key={role.id} value={role.id}>
                        {role.display_name} ({role.id})
                      </option>
                    ))}
                  </select>
                </Field>
                <div className="button-row">
                  <button
                    disabled={!newGrant.principal || !newGrant.role_id}
                    onClick={() =>
                      run(async () => {
                        await createProjectGrant(selectedProject, { principal: newGrant.principal, role_id: newGrant.role_id });
                        setNewGrant({ principal: "", role_id: "" });
                        onChange();
                      })
                    }
                  >
                    Grant role
                  </button>
                </div>
              </div>
            </>
          ) : (
            <EmptyState inline>Choose a project to view and manage its role grants.</EmptyState>
          )}
        </Panel>
        <Panel title="Access Check (project permission)">
          <div className="metadata-edit-grid">
            <Field label="Project">
              <select value={accessCheck.project_id} onChange={(event) => setAccessCheck({ ...accessCheck, project_id: event.target.value })}>
                <option value="">Choose project</option>
                {projectOptions.map((project) => (
                  <option key={project.id} value={project.id}>
                    {project.display_name} ({project.id})
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Principal">
              <input value={accessCheck.principal} onChange={(event) => setAccessCheck({ ...accessCheck, principal: event.target.value })} />
            </Field>
            <Field label="Permission">
              <input
                value={accessCheck.permission}
                onChange={(event) => setAccessCheck({ ...accessCheck, permission: event.target.value })}
                placeholder="viewer / editor / owner"
              />
            </Field>
            <div className="button-row">
              <button
                disabled={!accessCheck.project_id || !accessCheck.principal || !accessCheck.permission}
                onClick={() =>
                  run(async () => {
                    setAccessResult(
                      await checkProjectAccess({
                        project_id: accessCheck.project_id,
                        principal: accessCheck.principal,
                        permission: accessCheck.permission
                      })
                    );
                  })
                }
              >
                Check access
              </button>
            </div>
          </div>
          {accessResult ? (
            <>
              <DecisionBanner
                allowed={accessResult.allowed}
                detail={
                  accessResult.matched_roles.length
                    ? `matched roles: ${accessResult.matched_roles.join(", ")}`
                    : "no role grants matched this permission"
                }
              />
              <KeyValueGrid
                data={{
                  project_id: accessResult.project_id,
                  principal: accessResult.principal,
                  permission: accessResult.permission,
                  matched_roles: accessResult.matched_roles.join(", ") || "none"
                }}
              />
            </>
          ) : null}
        </Panel>
      </div>
    </>
  );
}

// ---------------------------------------------------------------------------
// Cipher
// ---------------------------------------------------------------------------

function CipherSection({ refreshKey, onChange }: SectionProps) {
  const channels = useAsyncState(listCipherChannels, [refreshKey]);
  const [error, setError] = useState("");

  const [newChannel, setNewChannel] = useState({
    display_name: "",
    mode: "encrypt",
    key_ref: "",
    algorithm: "AES-GCM",
    require_justification: true
  });
  // Every operation runs as the signed-in caller, against a licence the caller holds on the
  // channel. The forms took a principal to act as, which let a caller borrow anyone's licence,
  // and an encrypt or hash that named nobody checked none (R15).
  const session = useAsyncState(getAuthSession, []);
  const me = session.value?.principal_id || "";
  const [grant, setGrant] = useState({ channel_id: "", principal: "", license_type: "operational_user" });
  const [granted, setGranted] = useState("");
  const [encrypt, setEncrypt] = useState({ channel_id: "", value: "" });
  const [encryptResult, setEncryptResult] = useState<EncryptResult | null>(null);
  const [decrypt, setDecrypt] = useState({ channel_id: "", ciphertext: "", justification: "" });
  const [decryptResult, setDecryptResult] = useState<DecryptResult | null>(null);
  const [hash, setHash] = useState({ channel_id: "", value: "", algorithm: "sha256" });
  const [hashResult, setHashResult] = useState<HashResult | null>(null);

  const channelOptions = channels.value || [];
  const encryptChannels = channelOptions.filter((channel) => channel.mode === "encrypt");

  async function run(fn: () => Promise<void>) {
    setError("");
    try {
      await fn();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  return (
    <>
      <ErrorBanner message={error || channels.error} />
      {channels.loading && <LoadingState label="Loading cipher channels..." />}
      <div className="grid metrics">
        <Metric label="Channels" value={channelOptions.length} />
      </div>
      <div className="two-col">
        <Panel title="Cipher Channels">
          <DataTable rows={channelOptions} empty="No channels yet." />
        </Panel>
        <Panel title="Create Channel">
          <div className="metadata-edit-grid">
            <Field label="Display name">
              <input value={newChannel.display_name} onChange={(event) => setNewChannel({ ...newChannel, display_name: event.target.value })} />
            </Field>
            <Field label="Mode">
              <select value={newChannel.mode} onChange={(event) => setNewChannel({ ...newChannel, mode: event.target.value })}>
                <option value="encrypt">encrypt</option>
                <option value="tokenize">tokenize</option>
              </select>
            </Field>
            <Field label="Key ref">
              <input
                value={newChannel.key_ref}
                onChange={(event) => setNewChannel({ ...newChannel, key_ref: event.target.value })}
                placeholder="kms:key/pii"
              />
            </Field>
            <Field label="Algorithm">
              <input value={newChannel.algorithm} onChange={(event) => setNewChannel({ ...newChannel, algorithm: event.target.value })} />
            </Field>
            <label className="button-row" style={{ alignItems: "center", gap: 8 }}>
              <input
                type="checkbox"
                checked={newChannel.require_justification}
                onChange={(event) => setNewChannel({ ...newChannel, require_justification: event.target.checked })}
              />
              <span>Require justification on decrypt</span>
            </label>
            <div className="button-row">
              <button
                disabled={!newChannel.display_name || !newChannel.key_ref}
                onClick={() =>
                  run(async () => {
                    await createCipherChannel({
                      display_name: newChannel.display_name,
                      mode: newChannel.mode,
                      key_ref: newChannel.key_ref,
                      algorithm: newChannel.algorithm || undefined,
                      require_justification: newChannel.require_justification
                    });
                    setNewChannel({ display_name: "", mode: "encrypt", key_ref: "", algorithm: "AES-GCM", require_justification: true });
                    onChange();
                  })
                }
              >
                Create channel
              </button>
            </div>
          </div>
        </Panel>
      </div>
      <Panel title="Grant a Licence">
        <p className="panel-description">
          Encrypt, hash and decrypt run as you{me ? <> (<strong>{me}</strong>)</> : null}, against a licence you hold on the
          channel. Granting one needs the administer permission.
        </p>
        <div className="metadata-edit-grid">
          <Field label="Channel">
            <select aria-label="Licence channel" value={grant.channel_id} onChange={(event) => setGrant({ ...grant, channel_id: event.target.value })}>
              <option value="">Choose channel</option>
              {channelOptions.map((channel) => (
                <option key={channel.id} value={channel.id}>
                  {channel.display_name} ({channel.id})
                </option>
              ))}
            </select>
          </Field>
          <Field label="Principal">
            <input aria-label="Licence principal" value={grant.principal} placeholder={me} onChange={(event) => setGrant({ ...grant, principal: event.target.value })} />
          </Field>
          <Field label="Licence type">
            <select aria-label="Licence type" value={grant.license_type} onChange={(event) => setGrant({ ...grant, license_type: event.target.value })}>
              <option value="operational_user">operational_user (decrypt, hash)</option>
              <option value="data_manager">data_manager (encrypt, tokenize, decrypt, hash)</option>
              <option value="admin">admin (every operation)</option>
            </select>
          </Field>
          <div className="button-row">
            <button
              disabled={!grant.channel_id || !(grant.principal || me)}
              onClick={() =>
                run(async () => {
                  const licence = await grantCipherLicense(grant.channel_id, { principal: grant.principal || me, license_type: grant.license_type });
                  setGranted(`Granted ${licence.license_type} on ${licence.channel_id} to ${licence.principal}`);
                })
              }
            >
              Grant licence
            </button>
          </div>
        </div>
        {granted ? <p role="status">{granted}</p> : null}
      </Panel>
      <div className="two-col">
        <Panel title="Encrypt">
          <div className="metadata-edit-grid">
            <Field label="Channel (encrypt mode)">
              <select value={encrypt.channel_id} onChange={(event) => setEncrypt({ ...encrypt, channel_id: event.target.value })}>
                <option value="">Choose channel</option>
                {encryptChannels.map((channel) => (
                  <option key={channel.id} value={channel.id}>
                    {channel.display_name} ({channel.id})
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Plaintext value">
              <input value={encrypt.value} onChange={(event) => setEncrypt({ ...encrypt, value: event.target.value })} />
            </Field>
            <div className="button-row">
              <button
                disabled={!encrypt.channel_id || !encrypt.value}
                onClick={() =>
                  run(async () => {
                    setEncryptResult(
                      await cipherEncrypt({
                        channel_id: encrypt.channel_id,
                        value: encrypt.value
                      })
                    );
                  })
                }
              >
                Encrypt
              </button>
              {encryptResult ? (
                <button onClick={() => setDecrypt({ ...decrypt, channel_id: encrypt.channel_id, ciphertext: encryptResult.ciphertext })}>
                  Send to decrypt
                </button>
              ) : null}
            </div>
          </div>
          {encryptResult ? <KeyValueGrid data={{ ciphertext: encryptResult.ciphertext }} /> : null}
        </Panel>
        <Panel title="Decrypt (justification audited)">
          <div className="metadata-edit-grid">
            <Field label="Channel (encrypt mode)">
              <select value={decrypt.channel_id} onChange={(event) => setDecrypt({ ...decrypt, channel_id: event.target.value })}>
                <option value="">Choose channel</option>
                {encryptChannels.map((channel) => (
                  <option key={channel.id} value={channel.id}>
                    {channel.display_name} ({channel.id})
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Ciphertext">
              <input value={decrypt.ciphertext} onChange={(event) => setDecrypt({ ...decrypt, ciphertext: event.target.value })} />
            </Field>
            <Field label="Justification">
              <input value={decrypt.justification} onChange={(event) => setDecrypt({ ...decrypt, justification: event.target.value })} />
            </Field>
            <div className="button-row">
              <button
                disabled={!decrypt.channel_id || !decrypt.ciphertext}
                onClick={() =>
                  run(async () => {
                    setDecryptResult(
                      await cipherDecrypt({
                        channel_id: decrypt.channel_id,
                        ciphertext: decrypt.ciphertext,
                        justification: decrypt.justification || undefined
                      })
                    );
                  })
                }
              >
                Decrypt
              </button>
            </div>
          </div>
          {decryptResult ? <KeyValueGrid data={{ plaintext: decryptResult.value }} /> : null}
        </Panel>
      </div>
      <Panel title="Hash">
        <div className="metadata-edit-grid">
          <Field label="Channel">
            <select value={hash.channel_id} onChange={(event) => setHash({ ...hash, channel_id: event.target.value })}>
              <option value="">Choose channel</option>
              {channelOptions.map((channel) => (
                <option key={channel.id} value={channel.id}>
                  {channel.display_name} ({channel.id})
                </option>
              ))}
            </select>
          </Field>
          <Field label="Value">
            <input value={hash.value} onChange={(event) => setHash({ ...hash, value: event.target.value })} />
          </Field>
          <Field label="Algorithm">
            <select value={hash.algorithm} onChange={(event) => setHash({ ...hash, algorithm: event.target.value })}>
              <option value="sha256">sha256</option>
              <option value="sha512">sha512</option>
            </select>
          </Field>
          <div className="button-row">
            <button
              disabled={!hash.channel_id || !hash.value}
              onClick={() =>
                run(async () => {
                  setHashResult(
                    await cipherHash({
                      channel_id: hash.channel_id,
                      value: hash.value,
                      algorithm: hash.algorithm
                    })
                  );
                })
              }
            >
              Hash
            </button>
          </div>
        </div>
        {hashResult ? <KeyValueGrid data={{ algorithm: hashResult.algorithm, digest: hashResult.digest }} /> : null}
      </Panel>
      <DeveloperEvidence title="Developer evidence: Cipher governance">
        <KeyValueGrid
          data={{
            note: "every operation runs as the signed-in caller, with the execute permission and a licence the caller holds on the channel: encrypt and tokenize need data_manager or admin; decrypt needs a can_decrypt licence and, when the channel demands it, a justification; hashing accepts any licence type. Granting a licence needs administer.",
            license_endpoint: "POST /cipher/channels/{id}/licenses"
          }}
        />
      </DeveloperEvidence>
    </>
  );
}
