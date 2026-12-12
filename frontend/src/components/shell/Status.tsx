import { useState } from "react";
import { Activity } from "lucide-react";
import { getProjectReadiness } from "../../api/workspaceState";
import { getJobSummary } from "../../api/jobApi";
import { DataTable, DeveloperEvidence, ErrorBanner, LoadingState, StatusBadge } from "../data/DataDisplay";
import { intentOf, READINESS } from "../data/intents";
import { ScreenBoundary } from "../layout/ScreenBoundary";
import { Tooltip } from "../layout/Tooltip";
import { useAsyncState } from "../../hooks/useAsyncState";
import { probeBackend, useBackendReach } from "../../lib/backendReach";
import { useRowPopover } from "./popover";

/**
 * The backend's status (GOAL_HOME H9): a sidebar row above the account, whose popover asks for
 * readiness and the job counts when it opens, and a banner above the screen only while the
 * backend cannot be reached. Nothing above a screen but its header, and no request on every
 * page for a status nobody opened.
 */

const time = (milliseconds: number) => new Date(milliseconds).toLocaleTimeString();

/** `rail`: the sidebar is its rail (GOAL_HOME H14), where the row shows its name in a tooltip, shut while its popover is open. */
export function Status({ view, rail }: { view: string; rail: boolean }) {
  const [open, setOpen] = useState(false);
  // Beside the sidebar from 1101 up, its foot level with the row; above the row in the narrow
  // menu, or below it where there is no room above.
  const { row, panel, panelId, leave } = useRowPopover(open, setOpen, view, ["right", "end"], ["top", "start"]);

  return (
    <>
      <Tooltip content="Status" placement="right" off={!rail || open}>
        <button ref={row} type="button" className="shell-item shell-status" aria-label="Status" aria-expanded={open}
                aria-controls={open ? panelId : undefined} onClick={() => setOpen((value) => !value)} onBlur={leave}>
          <Activity size={16} aria-hidden="true" />
          <span className="shell-label">Status</span>
        </button>
      </Tooltip>
      {open ? (
        <div ref={panel} id={panelId} className="status-popover" role="group" aria-label="Backend status" onBlur={leave}>
          {/* Outside every screen's boundary, so a bad answer here takes down only this. */}
          <ScreenBoundary screen="Status"><StatusDetails /></ScreenBoundary>
        </div>
      ) : null}
    </>
  );
}

/** Readiness and the job counts, asked for on each open and on Check again. */
function StatusDetails() {
  const reach = useBackendReach();
  const [round, setRound] = useState(0);
  const readiness = useAsyncState(getProjectReadiness, [round]);
  const jobs = useAsyncState(getJobSummary, [round]);
  const summary = readiness.value?.summary;
  return (
    <>
      {reach.offline ? (
        <div className="status-popover-line">
          <StatusBadge value="OFFLINE" intent={intentOf(READINESS, "OFFLINE")} />
          <span>The backend has not answered since {time(reach.since)}.</span>
        </div>
      ) : null}
      <div className="status-popover-line">
        {readiness.error ? <ErrorBanner message={`Readiness could not be loaded: ${readiness.error}`} />
          : readiness.value ? (
            <>
              <StatusBadge value={readiness.value.status} intent={intentOf(READINESS, readiness.value.status)} />
              <span><strong>{String(summary?.pass_count ?? 0)}</strong> of <strong>{String(summary?.total_count ?? 0)}</strong> checks pass</span>
              <small>checked {time(readiness.value.checked_at * 1000)}</small>
            </>
          ) : <LoadingState label="Checking readiness..." />}
        <button type="button" onClick={() => setRound((value) => value + 1)}>Check again</button>
      </div>
      <div className="status-popover-line">
        {jobs.error ? <ErrorBanner message={`Job counts could not be loaded: ${jobs.error}`} />
          : jobs.value ? (
            <span>
              <strong>{jobs.value.counts.RUNNING || 0}</strong> running · <strong>{jobs.value.counts.QUEUED || 0}</strong> queued
              · <strong>{jobs.value.counts.FAILED || 0}</strong> failed, all time · <strong>{jobs.value.active_workers}</strong> busy workers
            </span>
          ) : <LoadingState label="Counting jobs..." />}
      </div>
      <DeveloperEvidence title="Developer evidence: readiness checks">
        {readiness.value ? (
          <>
            <DataTable rows={readiness.value.checks || []} />
            <DataTable rows={readiness.value.recommended_actions || []} empty="No recommended actions." />
          </>
        ) : <p>{readiness.error ? "The readiness checks could not be loaded." : "The readiness checks are loading."}</p>}
      </DeveloperEvidence>
    </>
  );
}

/** Above the screen, only while the backend cannot be reached. */
export function OfflineBanner() {
  const reach = useBackendReach();
  if (!reach.offline) return null;
  return (
    <div className="backend-offline" role="alert">
      <StatusBadge value="OFFLINE" intent={intentOf(READINESS, "OFFLINE")} />
      <span>The backend has not answered since {time(reach.since)}.</span>
      <button type="button" onClick={() => void probeBackend()}>Retry now</button>
    </div>
  );
}
