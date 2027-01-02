import { useEffect, useMemo, useRef, useState } from "react";
import {
  connectFileSource,
  disconnectFileSource,
  fileSourceFormat,
  fileSourceId,
  listFileSourceLinks,
  listFileSources,
  syncFileSource,
  type FileSource,
  type FileSourceLink,
  type SyncResult
} from "../api/fileSourcesApi";
import { listTenancyProjects, type TenancyProject } from "../api/ontologyPackageApi";
import { Panel, StatusBadge } from "../components/data/DataDisplay";
import { FILE_SOURCE, intentOf } from "../components/data/intents";

/**
 * Connected files (PLAN_FILE_SOURCES_2027-01-01): another project's CSV, JSON or JSON Lines
 * output connected to a project in one step, each connected file's state, loading it again, and
 * disconnecting it. The browser sends the chosen file's content; it cannot watch a file, so the
 * panel names the command that keeps files current.
 */
export function FileSourcesPanel() {
  const [projects, setProjects] = useState<TenancyProject[]>([]);
  const [projectId, setProjectId] = useState("");
  const [sources, setSources] = useState<FileSource[]>([]);
  const [links, setLinks] = useState<FileSourceLink[]>([]);
  const [chosen, setChosen] = useState<{ name: string; text: string } | null>(null);
  const [keyText, setKeyText] = useState("");
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState("");
  const [confirming, setConfirming] = useState("");
  const syncInput = useRef<HTMLInputElement>(null);
  const [syncTarget, setSyncTarget] = useState("");

  useEffect(() => {
    listTenancyProjects()
      .then((rows) => {
        setProjects(rows);
        setProjectId((current) => current || rows[0]?.id || "");
      })
      .catch((error) => setStatus(readable(error)));
  }, []);

  async function reload(project = projectId) {
    if (!project) {
      setSources([]);
      setLinks([]);
      return;
    }
    const [listed, linked] = await Promise.all([listFileSources(project), listFileSourceLinks(project)]);
    setSources(listed.sources);
    setLinks(linked.link_types);
  }

  useEffect(() => {
    reload().catch((error) => setStatus(readable(error)));
  }, [projectId]);

  const ordered = useMemo(() => {
    // levels_2 before levels_10: ids are compared as people read them.
    const roots = sources.filter((source) => !source.parent_id)
      .sort((a, b) => a.id.localeCompare(b.id, undefined, { numeric: true }));
    const rows: Array<{ source: FileSource; child: boolean }> = [];
    for (const root of roots) {
      rows.push({ source: root, child: false });
      for (const child of sources.filter((source) => source.parent_id === root.id)) rows.push({ source: child, child: true });
    }
    // A child whose parent this list did not return still shows.
    for (const orphan of sources.filter((source) => source.parent_id && !roots.some((root) => root.id === source.parent_id))) {
      rows.push({ source: orphan, child: true });
    }
    return rows;
  }, [sources]);


  async function run(action: () => Promise<string>) {
    setBusy(true);
    setStatus("");
    try {
      setStatus(await action());
    } catch (error) {
      setStatus(readable(error));
    } finally {
      setBusy(false);
      await reload().catch(() => undefined);
    }
  }

  async function choose(list: FileList | null) {
    const file = list?.[0];
    if (!file) return;
    setChosen({ name: file.name, text: await file.text() });
  }

  async function syncFrom(list: FileList | null) {
    const file = list?.[0];
    const target = syncTarget;
    if (syncInput.current) syncInput.current.value = "";
    if (!file || !target) return;
    const text = await file.text();
    await run(async () => describe(target, (await syncFileSource(target, text)).sync));
  }

  const chosenId = chosen ? fileSourceId(chosen.name) : "";

  return (
    <Panel title="Connected files" className="file-sources-panel">
      <p className="file-sources-lede">
        Connect a file another project writes. Its columns become a type and each row an object; a list or table
        inside a JSON file becomes a source of its own. Loading it again updates changed rows and retires rows that are gone.
      </p>
      {projects.length ? (
        <label>Project<select value={projectId} onChange={(event) => setProjectId(event.target.value)}>
          {projects.map((item) => <option value={item.id} key={item.id}>{item.display_name}</option>)}
        </select></label>
      ) : <p>No project to connect files to yet.</p>}
      {projectId ? (
        <div className="file-source-connect">
          <label>File (CSV, JSON or JSON Lines)<input type="file" accept=".csv,.json,.jsonl,.ndjson"
            onChange={(event) => void choose(event.target.files)} /></label>
          <label>Key columns (optional)<input value={keyText} placeholder="found in the file"
            onChange={(event) => setKeyText(event.target.value)} /></label>
          <button disabled={busy || !chosen} onClick={() => chosen && run(async () => {
            const keys = keyText.split(",").map((name) => name.trim()).filter(Boolean);
            const result = await connectFileSource({
              id: chosenId, project_id: projectId, content: chosen.text, format: fileSourceFormat(chosen.name),
              ...(keys.length ? { key_fields: keys } : {})
            });
            setChosen(null);
            setKeyText("");
            return describe(result.source.id, result.sync);
          })}>{chosen ? `Connect ${chosen.name} as ${chosenId}` : "Connect a file"}</button>
        </div>
      ) : null}
      <input ref={syncInput} type="file" hidden aria-label="File to load again" accept=".csv,.json,.jsonl,.ndjson"
        onChange={(event) => void syncFrom(event.target.files)} />
      {ordered.length ? (
        <table className="file-sources-table" aria-label="Connected files">
          <colgroup><col className="file-sources-col-source" /><col className="file-sources-col-rows" /><col className="file-sources-col-key" /><col className="file-sources-col-load" /><col className="file-sources-col-actions" /></colgroup>
          <thead><tr><th>Source</th><th>Rows</th><th>Key</th><th>Last load</th><th>Actions</th></tr></thead>
          <tbody>
            {ordered.map(({ source, child }) => (
              <tr key={source.id} data-child={child || undefined}>
                <th scope="row">
                  <span className="file-source-name">{child ? `${source.records_path} in ${source.parent_id}` : source.display_name}</span>
                  <span className="muted"> type {source.object_type_id}</span>
                  {source.last_status === "FAILED" && source.last_error?.error ? <span className="file-source-error" role="note">{failure(source)}</span> : null}
                </th>
                <td>{source.row_count.toLocaleString()}</td>
                <td>{source.key_fields.length ? source.key_fields.join(", ") : "row position"}</td>
                <td><StatusBadge value={source.last_status} intent={intentOf(FILE_SOURCE, source.last_status)} /> <span>{counts(source)}</span>{source.last_synced_at ? <time dateTime={new Date(source.last_synced_at * 1000).toISOString()}> {new Date(source.last_synced_at * 1000).toLocaleString()}</time> : null}</td>
                <td><div className="file-source-actions">
                  {child ? <span className="muted">loads with {source.parent_id}</span> : confirming === source.id ? (
                    <>
                      <button disabled={busy} className="danger-button" onClick={() => run(async () => {
                        const gone = await disconnectFileSource(source.id);
                        setConfirming("");
                        return `Disconnected ${gone.sources_deleted.join(", ")}; ${gone.retired} objects retired (kept, not shown to agents).`;
                      })}>Disconnect and retire its objects</button>
                      <button disabled={busy} onClick={() => setConfirming("")}>Keep</button>
                    </>
                  ) : (
                    <>
                      <button disabled={busy} onClick={() => { setSyncTarget(source.id); syncInput.current?.click(); }}>Load again…</button>
                      <button disabled={busy} onClick={() => setConfirming(source.id)}>Disconnect…</button>
                    </>
                  )}
                </div></td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : projectId ? <p className="muted">No files connected to this project.</p> : null}
      {links.length ? (
        <div className="file-source-links">
          <h3>Links between files</h3>
          <p className="muted">Made where one file's column names the rows of another; agents follow them.</p>
          <ul aria-label="Links between files">
            {links.map((link) => (
              <li key={link.id}>
                <span className="file-source-name">{link.display_name}</span>{" "}
                <span className="muted">{link.links.toLocaleString()} {link.links === 1 ? "link" : "links"}, as {link.id}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {projectId ? (
        <p className="muted">
          To keep them current as the files change, run <code>python oms/ontology_cli.py watch --project {projectId}</code> on
          the machine that has the files.
        </p>
      ) : null}
      {status ? <div className="package-operation-status" role="status">{status}</div> : null}
    </Panel>
  );
}

/** The last load's refusal and the first row it names, so the list says which row to fix. */
function failure(source: FileSource): string {
  const first = source.last_error?.rows?.[0];
  const row = first ? `: row ${first.row}, ${typeof first.error === "string" ? first.error : JSON.stringify(first.error)}` : "";
  return `${source.last_error?.error ?? "failed"}${row}`;
}

function counts(source: FileSource): string {
  const last = source.last_counts || {};
  const parts = [
    last.created ? `${last.created} added` : "",
    last.updated ? `${last.updated} changed` : "",
    last.retired ? `${last.retired} retired` : "",
    last.reactivated ? `${last.reactivated} back` : ""
  ].filter(Boolean);
  return parts.length ? parts.join(", ") : "";
}

function describe(sourceId: string, sync: SyncResult): string {
  const parts = [`${sourceId}: ${sync.status === "UNCHANGED" ? "nothing changed" : `${sync.rows ?? 0} rows`}`];
  const changed = [
    sync.created ? `${sync.created} added` : "",
    sync.updated ? `${sync.updated} changed` : "",
    sync.retired ? `${sync.retired} retired` : "",
    sync.reactivated ? `${sync.reactivated} back` : ""
  ].filter(Boolean);
  if (changed.length) parts.push(changed.join(", "));
  for (const child of sync.children ?? []) {
    parts.push(child.status === "FAILED" ? `${child.id} failed: ${child.error ?? "see the list"}` : `${child.id}: ${child.rows ?? 0} rows`);
  }
  if (sync.columns_ignored?.length) parts.push(`columns left out: ${sync.columns_ignored.join(", ")}`);
  if (sync.links && !sync.links.switched_off && (sync.links.added || sync.links.removed)) {
    const moved = [sync.links.added ? `${sync.links.added} added` : "", sync.links.removed ? `${sync.links.removed} removed` : ""]
      .filter(Boolean).join(", ");
    parts.push(`links to other files: ${moved}; ${sync.links.link_types} link types in this project`);
  }
  for (const note of sync.notes ?? []) parts.push(note);
  return `${parts.join(". ")}.`;
}

/** The server's reason for a refusal, not the status line around it. */
function readable(error: unknown): string {
  const message = error instanceof Error ? error.message : String(error);
  const body = message.indexOf("{");
  if (body >= 0) {
    try {
      const detail = JSON.parse(message.substring(body)).detail;
      if (typeof detail === "string") return detail;
      if (detail?.error) {
        // The server names at most 20 rows and says how many had a problem.
        const rows = Array.isArray(detail.rows) ? detail.rows.map((row: { row: number; error: unknown }) => `row ${row.row}: ${typeof row.error === "string" ? row.error : JSON.stringify(row.error)}`) : [];
        const more = typeof detail.rows_with_problems === "number" && detail.rows_with_problems > rows.length
          ? [`${detail.rows_with_problems} rows in all`] : [];
        return [detail.error, ...rows, ...more].join("; ");
      }
    } catch {
      // A body cut at 400 characters is not JSON; the message as it came is still the reason.
    }
  }
  return message;
}
