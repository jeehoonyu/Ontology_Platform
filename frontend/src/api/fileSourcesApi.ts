import { api, postJson } from "../api";

/**
 * Files another project writes, connected to a project and kept current (PLAN_FILE_SOURCES_2027-01-01).
 * The browser reads the chosen file and sends its content; the server never opens a path.
 */
export interface SyncCounts {
  created: number;
  updated: number;
  unchanged: number;
  retired: number;
  reactivated: number;
}

export interface FileSource {
  id: string;
  project_id: string;
  display_name: string;
  object_type_id: string;
  format: "csv" | "json" | "jsonl";
  key_fields: string[];
  key_inferred: boolean;
  records_path: string | null;
  id_prefix: string;
  location: string | null;
  parent_id: string | null;
  owns_type: boolean;
  row_count: number;
  last_status: "CREATED" | "SYNCED" | "UNCHANGED" | "FAILED";
  last_error: { error?: string; rows?: Array<{ row: number; error: unknown }> } | null;
  last_counts: Partial<SyncCounts>;
  last_synced_at: number | null;
  last_changed_at: number | null;
}

export interface SyncResult extends Partial<SyncCounts> {
  status: string;
  rows?: number;
  notes?: string[];
  columns_ignored?: string[];
  columns_added?: string[];
  columns_widened?: string[];
  error?: string;
  children?: Array<SyncResult & { id: string; records_path: string | null }>;
  /** The project's links between connected files after this load (PLAN_FILE_SOURCES_2027-01-02). */
  links?: { link_types: number; links: number; added: number; removed: number; switched_off?: boolean };
}

export function fileSourceFormat(name: string): FileSource["format"] {
  const lower = name.toLowerCase();
  if (lower.endsWith(".jsonl") || lower.endsWith(".ndjson")) return "jsonl";
  return lower.endsWith(".json") ? "json" : "csv";
}

/** A source id from a file's name, as the command line makes it: letters, digits and `_`, starting with a letter. */
export function fileSourceId(name: string): string {
  const stem = name.replace(/\.[^.]*$/, "");
  const safe = stem.replace(/[^A-Za-z0-9_]/g, "_").replace(/^_+|_+$/g, "") || "source";
  // An id is at most 100 characters; a longer name is cut, as text.
  return (/^[A-Za-z]/.test(safe) ? safe : `src_${safe}`).substring(0, 100);
}

export function listFileSources(projectId: string): Promise<{ project_id: string; sources: FileSource[] }> {
  return api(`/file-sources?project_id=${encodeURIComponent(projectId)}`);
}

/** A link type between two connected files (PLAN_FILE_SOURCES_2027-01-02). */
export interface FileSourceLink {
  id: string;
  display_name: string;
  source_object_type_id: string;
  target_object_type_id: string;
  cardinality: string;
  description: string;
  links: number;
}

export function listFileSourceLinks(projectId: string): Promise<{ project_id: string; link_types: FileSourceLink[] }> {
  return api(`/file-sources/links?project_id=${encodeURIComponent(projectId)}`);
}

export function connectFileSource(body: {
  id: string;
  project_id: string;
  content: string;
  format: FileSource["format"];
  key_fields?: string[];
  location?: string;
}): Promise<{ source: FileSource; sync: SyncResult }> {
  return postJson(`/file-sources`, body);
}

export function syncFileSource(sourceId: string, content: string): Promise<{ source: FileSource; sync: SyncResult }> {
  return postJson(`/file-sources/${encodeURIComponent(sourceId)}/sync`, { content });
}

export function disconnectFileSource(sourceId: string): Promise<{ id: string; retired: number; sources_deleted: string[] }> {
  return api(`/file-sources/${encodeURIComponent(sourceId)}`, { method: "DELETE" });
}
