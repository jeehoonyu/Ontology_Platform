import { api, postJson } from "../api";

export interface TenancyProject {
  id: string;
  organization_id: string;
  display_name: string;
  description?: string | null;
  permissions: string[];
}

export interface OntologyPackageVersionSummary {
  id: string;
  package_id: string;
  version: string;
  status: string;
  checksum: string;
  validation: { status?: string; summary?: Record<string, number> };
  created_at: number;
  published_at?: number | null;
}

export interface OntologyPackageSummary {
  id: string;
  organization_id: string;
  owning_project_id: string;
  display_name: string;
  description?: string | null;
  status: string;
  current_version?: string | null;
  version_count: number;
  active_installations: number;
  permissions: string[];
  versions?: OntologyPackageVersionSummary[];
}

export interface OntologyPackageInstallation {
  id: string;
  package_id: string;
  version: string;
  target_project_id: string;
  namespace: string;
  status: string;
  installed_resources: Array<{ resource_type: string; resource_id: string }>;
}

export function listPackageInstallations(projectId: string): Promise<OntologyPackageInstallation[]> {
  return api<OntologyPackageInstallation[]>(`/ontology-package-installations?project_id=${encodeURIComponent(projectId)}`);
}

export interface InstallationExport {
  content: string;
  objects: number;
  links: number;
  next_after?: string | null;
  links_cut?: boolean;
}

/** One page of an installation's objects and links as RDF in the package's vocabulary (I59). */
export function exportInstallationObjects(installationId: string, after = ""): Promise<InstallationExport> {
  const query = new URLSearchParams({ format: "turtle", limit: "50000" });
  if (after) query.set("after", after);
  return api<InstallationExport>(`/ontology-package-installations/${encodeURIComponent(installationId)}/export/rdf?${query}`);
}

export function listTenancyProjects(): Promise<TenancyProject[]> {
  return api<TenancyProject[]>("/tenancy/projects");
}

export function bootstrapTenancy(): Promise<{ status: string }> {
  return postJson<{ status: string }>("/tenancy/bootstrap", {});
}

export function listOntologyPackages(projectId?: string): Promise<OntologyPackageSummary[]> {
  const query = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
  return api<OntologyPackageSummary[]>(`/ontology-packages${query}`);
}

export function getOntologyPackage(packageId: string): Promise<OntologyPackageSummary> {
  return api<OntologyPackageSummary>(`/ontology-packages/${encodeURIComponent(packageId)}`);
}

export function createOntologyPackage(project: TenancyProject, packageId: string, displayName: string): Promise<OntologyPackageSummary> {
  return postJson<OntologyPackageSummary>("/ontology-packages", {
    id: packageId,
    organization_id: project.organization_id,
    owning_project_id: project.id,
    display_name: displayName,
    description: `Governed ontology package for ${displayName}`
  });
}

export function captureOntologyPackageVersion(packageId: string, version: string, objectTypeId: string): Promise<OntologyPackageVersionSummary> {
  return postJson<OntologyPackageVersionSummary>(`/ontology-packages/${encodeURIComponent(packageId)}/versions/capture`, {
    version,
    object_type_ids: [objectTypeId],
    action_type_ids: []
  });
}

export function publishOntologyPackageVersion(packageId: string, version: OntologyPackageVersionSummary): Promise<OntologyPackageVersionSummary> {
  return postJson<OntologyPackageVersionSummary>(`/ontology-packages/${encodeURIComponent(packageId)}/versions/${encodeURIComponent(version.version)}/publish`, {
    expected_checksum: version.checksum
  });
}

export function installOntologyPackageVersion(packageId: string, version: string, targetProjectId: string, namespace: string): Promise<OntologyPackageInstallation> {
  return postJson<OntologyPackageInstallation>(`/ontology-packages/${encodeURIComponent(packageId)}/versions/${encodeURIComponent(version)}/install`, {
    target_project_id: targetProjectId,
    namespace
  });
}

export type ModelFileFormat = "turtle" | "jsonld" | "rdfxml" | "jsonschema";

export interface ImportNote {
  code: string;
  subject?: string;
  message: string;
}

export interface ImportedVersion extends OntologyPackageVersionSummary {
  import_report?: { notes?: ImportNote[]; object_types?: number; link_types?: number; reference_rows?: number };
}

/** The format a model file's name suggests, as the CLI reads it (I25). */
export function modelFileFormat(fileName: string): ModelFileFormat {
  const lower = fileName.toLowerCase();
  if (lower.endsWith(".rdf") || lower.endsWith(".owl") || lower.endsWith(".xml")) return "rdfxml";
  if (lower.endsWith(".schema.json")) return "jsonschema";
  if (lower.endsWith(".jsonld") || lower.endsWith(".json")) return "jsonld";
  return "turtle";
}

/** One module of a modular ontology, imported with the others as one version (I50). */
export interface ModelFile {
  name: string;
  format: Exclude<ModelFileFormat, "jsonschema">;
  content: string;
}

export function importOntologyPackageFiles(packageId: string, version: string, files: ModelFile[],
                                           individuals: boolean): Promise<ImportedVersion> {
  return postJson<ImportedVersion>(`/ontology-packages/${encodeURIComponent(packageId)}/versions/import-rdf`, {
    version,
    files: files.map(({ format, content }) => ({ format, content })),
    individuals_as_reference_data: individuals
  });
}

export function importOntologyPackageVersion(packageId: string, version: string, format: ModelFileFormat, content: string,
                                             individuals: boolean): Promise<ImportedVersion> {
  return postJson<ImportedVersion>(`/ontology-packages/${encodeURIComponent(packageId)}/versions/import-rdf`, {
    version,
    format,
    content,
    individuals_as_reference_data: individuals
  });
}
