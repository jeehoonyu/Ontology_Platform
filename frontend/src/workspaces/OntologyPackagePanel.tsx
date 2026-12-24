import { useEffect, useMemo, useState } from "react";
import {
  bootstrapTenancy,
  captureOntologyPackageVersion,
  createOntologyPackage,
  exportInstallationObjects,
  getOntologyPackage,
  importOntologyPackageFiles,
  importOntologyPackageVersion,
  installOntologyPackageVersion,
  listOntologyPackages,
  listPackageInstallations,
  listTenancyProjects,
  modelFileFormat,
  publishOntologyPackageVersion,
  type ImportNote,
  type ModelFile,
  type ModelFileFormat,
  type OntologyPackageInstallation,
  type OntologyPackageSummary,
  type OntologyPackageVersionSummary,
  type TenancyProject
} from "../api/ontologyPackageApi";
import { Panel, StatusBadge } from "../components/data/DataDisplay";
import { CHECK_RESULT, LIFECYCLE, intentOf } from "../components/data/intents";

/**
 * What a person has chosen and typed in this panel and not yet sent.
 *
 * Held by the screen and handed back in, because this panel sits in the ontology
 * manager's Resources pane: a pane moved to another slot is a new parent, React
 * remounts what it holds, and all of this went with it -- a typed version back to
 * `1.0.0`, a namespace back to `operations`, each select back to the first entry
 * the reload found. V12 of GOAL_MOVEMENT_2026-09-12; V9 did the same for the
 * pipeline node form.
 *
 * `selectedPackageId` is `null` until something is chosen. `Create a package` is
 * the empty string, a real choice, and a reload must not read it as none.
 */
export interface PackageForm {
  selectedPackageId: string | null;
  projectId: string;
  targetProjectId: string;
  version: string;
  namespace: string;
  /** A model file chosen to import as the new version (OWL, SHACL, RDF/XML or JSON Schema). */
  modelFileName: string;
  modelFileText: string;
  modelFormat: ModelFileFormat;
  /** Or the modules of a modular ontology, chosen together and imported as one version (I50). */
  modelFiles: ModelFile[];
  carryIndividuals: boolean;
}

export const NEW_PACKAGE_FORM: PackageForm = {
  selectedPackageId: null,
  projectId: "",
  targetProjectId: "",
  version: "1.0.0",
  namespace: "operations",
  modelFileName: "",
  modelFileText: "",
  modelFormat: "turtle",
  modelFiles: [],
  carryIndividuals: false
};

interface OntologyPackagePanelProps {
  objectTypeId: string;
  objectTypeName: string;
  form: PackageForm;
  onForm: (update: (current: PackageForm) => PackageForm) => void;
}

export function OntologyPackagePanel({ objectTypeId, objectTypeName, form, onForm }: OntologyPackagePanelProps) {
  const [projects, setProjects] = useState<TenancyProject[]>([]);
  const [installations, setInstallations] = useState<OntologyPackageInstallation[]>([]);
  const [packages, setPackages] = useState<OntologyPackageSummary[]>([]);
  const [detail, setDetail] = useState<OntologyPackageSummary | null>(null);
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);
  const [importNotes, setImportNotes] = useState<ImportNote[]>([]);
  const { selectedPackageId, projectId, targetProjectId, version, namespace } = form;
  const setSelectedPackageId = (value: string) => onForm((current) => ({ ...current, selectedPackageId: value }));
  const setProjectId = (value: string) => onForm((current) => ({ ...current, projectId: value }));
  const setTargetProjectId = (value: string) => onForm((current) => ({ ...current, targetProjectId: value }));
  const setVersion = (value: string) => onForm((current) => ({ ...current, version: value }));
  const setNamespace = (value: string) => onForm((current) => ({ ...current, namespace: value }));
  const { modelFileName, modelFileText, modelFormat, carryIndividuals } = form;
  const modelFiles = form.modelFiles ?? [];

  async function chooseModelFiles(list: FileList | null) {
    const chosen = Array.from(list ?? []);
    if (!chosen.length) return;
    if (chosen.length === 1) {
      const [file] = chosen;
      const text = await file.text();
      onForm((current) => ({ ...current, modelFileName: file.name, modelFileText: text, modelFormat: modelFileFormat(file.name), modelFiles: [] }));
      return;
    }
    const read: ModelFile[] = [];
    for (const file of chosen) {
      const format = modelFileFormat(file.name);
      if (format === "jsonschema") {
        // Nothing stays chosen, so the button cannot import an earlier file by mistake.
        onForm((current) => ({ ...current, modelFileName: "", modelFileText: "", modelFiles: [] }));
        setStatus(`${file.name} is JSON Schema, which is imported one file at a time`);
        return;
      }
      read.push({ name: file.name, format, content: await file.text() });
    }
    onForm((current) => ({ ...current, modelFileName: `${read.length} files`, modelFileText: "", modelFiles: read }));
  }

  async function reload() {
    const nextProjects = await listTenancyProjects();
    const nextPackages = await listOntologyPackages();
    setProjects(nextProjects);
    setPackages(nextPackages);
    // A default only for what has not been chosen. A remount reloads as well, and by
    // then the person's choices are already in `form`.
    onForm((current) => ({
      ...current,
      projectId: current.projectId || nextProjects[0]?.id || "",
      targetProjectId: current.targetProjectId || nextProjects[0]?.id || "",
      selectedPackageId: current.selectedPackageId ?? (nextPackages[0]?.id || null)
    }));
  }

  useEffect(() => {
    reload().catch((error) => setStatus(error instanceof Error ? error.message : String(error)));
  }, []);

  // The packages installed in the target project, each of which can hand its data back out (I59).
  useEffect(() => {
    if (!targetProjectId) {
      setInstallations([]);
      return;
    }
    listPackageInstallations(targetProjectId)
      .then((rows) => setInstallations(rows.filter((row) => row.status === "ACTIVE")))
      .catch(() => setInstallations([]));
  }, [targetProjectId, status]);

  async function exportInstallation(installation: OntologyPackageInstallation) {
    const page = await exportInstallationObjects(installation.id);
    const url = URL.createObjectURL(new Blob([page.content], { type: "text/turtle" }));
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `${installation.package_id}-${installation.version}-${installation.namespace}.ttl`;
    anchor.click();
    URL.revokeObjectURL(url);
    const more = page.next_after ? " This is the first 50,000; the rest needs the route's next page." : "";
    setStatus(`Exported ${page.objects} objects and ${page.links} links.${more}`);
  }

  useEffect(() => {
    if (!selectedPackageId) {
      setDetail(null);
      return;
    }
    getOntologyPackage(selectedPackageId).then(setDetail).catch((error) => setStatus(error instanceof Error ? error.message : String(error)));
  }, [selectedPackageId]);

  const selectedProject = projects.find((project) => project.id === projectId);
  const latestDraft = useMemo(() => detail?.versions?.find((item) => item.status === "DRAFT"), [detail]);
  const publishedVersion = detail?.current_version;

  async function run(action: () => Promise<unknown>, message: string) {
    setBusy(true);
    setStatus("");
    try {
      await action();
      setStatus(message);
      await reload();
      if (selectedPackageId) setDetail(await getOntologyPackage(selectedPackageId));
    } catch (error) {
      setStatus(error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Panel title="Governed Packages">
      <div className="ontology-package-panel">
        {!projects.length ? (
          <div className="package-empty-state">
            <span>Create the organization and default project needed for governed package publishing.</span>
            <button disabled={busy} onClick={() => run(() => bootstrapTenancy(), "Package workspace initialized")}>Initialize workspace</button>
          </div>
        ) : (
          <>
            <label>Owning project<select value={projectId} onChange={(event) => setProjectId(event.target.value)}>{projects.map((project) => <option value={project.id} key={project.id}>{project.display_name}</option>)}</select></label>
            <label>Package<select value={selectedPackageId ?? ""} onChange={(event) => setSelectedPackageId(event.target.value)}><option value="">Create a package</option>{packages.map((item) => <option value={item.id} key={item.id}>{item.display_name}</option>)}</select></label>
            {!selectedPackageId ? <button disabled={busy || !selectedProject || !objectTypeId} onClick={() => {
              const packageId = `${objectTypeId}_package`.replace(/[^A-Za-z0-9_.-]/g, "_");
              run(async () => {
                const created = await createOntologyPackage(selectedProject!, packageId, `${objectTypeName} Package`);
                setSelectedPackageId(created.id);
              }, "Package created");
            }}>Create from selected type</button> : null}
            {selectedPackageId ? (
              <>
                <div className="package-summary-row"><StatusBadge value={detail?.status || "LOADING"} intent={intentOf(LIFECYCLE, detail?.status || "LOADING")} /><span>{detail?.version_count || 0} versions</span><span>{detail?.active_installations || 0} installs</span></div>
                <label>New version<input value={version} onChange={(event) => setVersion(event.target.value)} placeholder="1.0.0" /></label>
                <button disabled={busy || !objectTypeId} onClick={() => run(() => captureOntologyPackageVersion(selectedPackageId, version, objectTypeId), `Captured ${version}`)}>Capture selected type</button>
                <div className="package-import-form">
                  <label>Model file, or every module of one model<input type="file" multiple accept=".ttl,.jsonld,.rdf,.owl,.xml,.json" onChange={(event) => void chooseModelFiles(event.target.files)} /></label>
                  <label>Format<select value={modelFormat} disabled={modelFiles.length > 1} onChange={(event) => onForm((current) => ({ ...current, modelFormat: event.target.value as ModelFileFormat }))}>
                    <option value="turtle">Turtle (OWL, SHACL, SKOS)</option>
                    <option value="rdfxml">RDF/XML (.owl, .rdf)</option>
                    <option value="jsonld">JSON-LD</option>
                    <option value="jsonschema">JSON Schema</option>
                  </select></label>
                  <label className="checkbox-field"><input type="checkbox" checked={carryIndividuals} onChange={(event) => onForm((current) => ({ ...current, carryIndividuals: event.target.checked }))} />Bring the file's individuals as reference data</label>
                  <button disabled={busy || !(modelFileText || modelFiles.length) || !version} onClick={() => run(async () => {
                    const imported = modelFiles.length > 1
                      ? await importOntologyPackageFiles(selectedPackageId, version, modelFiles, carryIndividuals)
                      : await importOntologyPackageVersion(selectedPackageId, version, modelFormat, modelFileText, carryIndividuals);
                    setImportNotes(imported.import_report?.notes ?? []);
                  }, `Imported ${modelFileName || "the file"} as ${version}`)}>Import {modelFiles.length > 1 ? `${modelFiles.length} files` : "file"} as {version || "a version"}</button>
                  {importNotes.length ? (
                    <ul className="package-import-notes" aria-label="What the import reported">
                      {groupNotes(importNotes).map(([code, notes]) => (
                        <li key={code}><strong>{code}</strong> {notes.length > 1 ? `(${notes.length}) ` : ""}{notes[0].message}</li>
                      ))}
                    </ul>
                  ) : null}
                </div>
                {latestDraft ? <PackageVersionRow version={latestDraft} actionLabel="Publish" disabled={busy} onAction={() => run(() => publishOntologyPackageVersion(selectedPackageId, latestDraft), `Published ${latestDraft.version}`)} /> : null}
                {publishedVersion ? (
                  <div className="package-install-form">
                    <label>Target project<select value={targetProjectId} onChange={(event) => setTargetProjectId(event.target.value)}>{projects.map((project) => <option value={project.id} key={project.id}>{project.display_name}</option>)}</select></label>
                    <label>Namespace<input value={namespace} onChange={(event) => setNamespace(event.target.value.replace(/[^A-Za-z0-9_]/g, ""))} /></label>
                    <button disabled={busy || !targetProjectId || !namespace} onClick={() => run(() => installOntologyPackageVersion(selectedPackageId, publishedVersion, targetProjectId, namespace), `Installed ${publishedVersion}`)}>Install package</button>
                  </div>
                ) : null}
                {installations.length ? (
                  <ul className="package-installations" aria-label="Packages installed in the target project">
                    {installations.map((installation) => (
                      <li key={installation.id}>
                        <span>{installation.package_id} {installation.version} as {installation.namespace}</span>
                        <button disabled={busy} onClick={() => void exportInstallation(installation).catch((error) => setStatus(error instanceof Error ? error.message : String(error)))}>Export data as Turtle</button>
                      </li>
                    ))}
                  </ul>
                ) : null}
              </>
            ) : null}
          </>
        )}
        {status ? <div className="package-operation-status" role="status">{status}</div> : null}
      </div>
    </Panel>
  );
}

/** The import's notes by kind: one line per code, with how many there were and the first one's words. */
function groupNotes(notes: ImportNote[]): Array<[string, ImportNote[]]> {
  const grouped = new Map<string, ImportNote[]>();
  for (const item of notes) grouped.set(item.code, [...(grouped.get(item.code) ?? []), item]);
  return [...grouped.entries()];
}

function PackageVersionRow({ version, actionLabel, disabled, onAction }: { version: OntologyPackageVersionSummary; actionLabel: string; disabled: boolean; onAction: () => void }) {
  return <div className="package-version-row"><div><strong>{version.version}</strong><span title={version.checksum}>{version.checksum.slice(0, 10)}...</span></div><StatusBadge value={version.validation?.status || version.status} intent={version.validation?.status ? intentOf(CHECK_RESULT, version.validation.status) : intentOf(LIFECYCLE, version.status)} /><button disabled={disabled} onClick={onAction}>{actionLabel}</button></div>;
}
