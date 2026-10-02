import { useEffect, useId, useLayoutEffect, useRef, useState, type FocusEvent } from "react";
import { Activity } from "lucide-react";
import { getProjectReadiness } from "../../api/workspaceState";
import { getJobSummary } from "../../api/jobApi";
import { DataTable, DeveloperEvidence, ErrorBanner, LoadingState, StatusBadge } from "../data/DataDisplay";
import { intentOf, READINESS } from "../data/intents";
import { ScreenBoundary } from "../layout/ScreenBoundary";
import { placeOverlay } from "../layout/placement";
import { useAsyncState } from "../../hooks/useAsyncState";
import { probeBackend, useBackendReach } from "../../lib/backendReach";

/**
 * The backend's status (GOAL_HOME H9): a sidebar row above the account, whose popover asks for
 * readiness and the job counts when it opens, and a banner above the screen only while the
 * backend cannot be reached. Nothing above a screen but its header, and no request on every
 * page for a status nobody opened.
 */

const time = (milliseconds: number) => new Date(milliseconds).toLocaleTimeString();

export function Status({ view }: { view: string }) {
  const [open, setOpen] = useState(false);
  const row = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const panelId = useId();

  // A move closes it, however it was made.
  useEffect(() => setOpen(false), [view]);

  useLayoutEffect(() => {
    const anchor = row.current;
    const node = panel.current;
    if (!open || !anchor || !node) return undefined;
    let frame = 0;
    let placedFor = "";
    const boxOf = (rect: DOMRect) => `${rect.left} ${rect.top} ${rect.width} ${rect.height} ${window.innerWidth} ${window.innerHeight}`;
    const inside = (target: Node | null) => Boolean(target && (anchor.contains(target) || node.contains(target)));
    const close = () => {
      if (node.contains(document.activeElement)) anchor.focus({ preventScroll: true });
      setOpen(false);
    };
    // Beside the sidebar from 1101 up, its foot level with the row; above the row in the
    // narrow menu, or below it where there is no room above.
    const place = () => {
      const rect = anchor.getBoundingClientRect();
      placedFor = boxOf(rect);
      // Measuring lets the panel grow to its whole height, and a box that stops overflowing
      // forgets how far it was scrolled; the scroll is put back after (Menu does the same).
      const scrolled = node.scrollTop;
      node.style.maxHeight = "";
      const wide = window.matchMedia("(min-width: 1101px)").matches;
      const spot = placeOverlay(rect, node, wide ? "right" : "top", wide ? "end" : "start");
      // Out of sight, under the narrow menu folding or a scroll box, the panel would point at nothing.
      const hit = spot && document.elementsFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2)
        .find((each) => !node.contains(each));
      if (!spot || !hit || !anchor.contains(hit)) {
        close();
        return false;
      }
      node.style.top = `${spot.top}px`;
      node.style.left = `${spot.left}px`;
      if (!wide) node.style.maxHeight = `${spot.room}px`;
      node.scrollTop = scrolled;
      return true;
    };
    if (!place()) return undefined;
    const follow = () => {
      if (boxOf(anchor.getBoundingClientRect()) !== placedFor && !place()) return;
      frame = requestAnimationFrame(follow);
    };
    frame = requestAnimationFrame(follow);
    // Escape closes the popover only, and before React sees it, so the narrow menu around the
    // row stays open: one Escape closes one thing.
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.isComposing || !inside(event.target as Node | null)) return;
      event.preventDefault();
      event.stopPropagation();
      setOpen(false);
      anchor.focus({ preventScroll: true });
    };
    const onPress = (event: PointerEvent) => {
      if (!inside(event.target as Node | null)) setOpen(false);
    };
    const resized = new ResizeObserver(() => place());
    resized.observe(node);
    window.addEventListener("keydown", onKey, true);
    document.addEventListener("pointerdown", onPress, true);
    return () => {
      cancelAnimationFrame(frame);
      resized.disconnect();
      window.removeEventListener("keydown", onKey, true);
      document.removeEventListener("pointerdown", onPress, true);
    };
  }, [open]);

  // Focus leaving for somewhere else closes it; focus going nowhere (a click on bare page is
  // the press handler's) keeps it.
  function leave(event: FocusEvent) {
    const next = event.relatedTarget as Node | null;
    if (next && !row.current?.contains(next) && !panel.current?.contains(next)) setOpen(false);
  }

  return (
    <>
      <button ref={row} type="button" className="shell-item shell-status" aria-expanded={open}
              aria-controls={open ? panelId : undefined} onClick={() => setOpen((value) => !value)} onBlur={leave}>
        <Activity size={16} aria-hidden="true" />
        <span className="shell-label">Status</span>
      </button>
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
