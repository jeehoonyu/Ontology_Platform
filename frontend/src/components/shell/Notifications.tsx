import { lazy, Suspense, useCallback, useEffect, useState, type ComponentType } from "react";
import { Bell } from "lucide-react";
import { Tooltip } from "../layout/Tooltip";
import { countNotifications } from "../../api/inboxApi";
import { LoadingState } from "../data/DataDisplay";
import { ScreenBoundary } from "../layout/ScreenBoundary";
import { useInbox } from "../../lib/inbox";
import { useRowPopover } from "./popover";

type PanelProps = { onGo: (href: string) => void; onSettled: () => void };

// The list loads when first opened, as Quicksearch's body does; a chunk that will not load says so
// inside the popover, where a Try again could not help.
const NotificationsPanel = lazy<ComponentType<PanelProps>>(() => import("./NotificationsPanel").then(
  (module) => ({ default: module.NotificationsPanel }),
  (error: unknown) => ({
    default: () => (
      <p className="notifications-unloaded" role="alert">
        Notifications could not load ({error instanceof Error ? error.message : String(error)}). Reload the page to try again.
      </p>
    ),
  })));

/**
 * Notifications (GOAL_HOME H8): the sidebar row after Home, named with how many notifications are
 * unacknowledged and marked with UI_CONFIG's unread dot while any are, from one one-row request per
 * page load (decision AY kept every route that room). Its popover asks for the newest unacknowledged
 * when it opens. A session the inbox refuses has nothing behind the row, so there is none (AB).
 * `onMove` makes a move from the popover and returns what should take focus, when not this row: the
 * narrow menu's toggle, as the menu closes over it.
 */
export function Notifications({ view, onMove, rail }: { view: string; onMove: (href: string) => HTMLElement | null; rail: boolean }) {
  const [open, setOpen] = useState(false);
  // Beside the sidebar from 1101 up, level with the row; below it in the narrow menu.
  const { row, panel, panelId, leave } = useRowPopover(open, setOpen, view, ["right", "start"], ["bottom", "start"]);
  const inbox = useInbox();
  // Once per page load: the sidebar never remounts across moves. The store notes a refusal.
  useEffect(() => {
    countNotifications().catch(() => undefined);
  }, []);
  // After an acknowledge, focus that fell with its button goes to the panel, so Escape still reaches
  // it; focus the person has moved on stays where they put it.
  const settle = useCallback(() => {
    if (!document.activeElement || document.activeElement === document.body) panel.current?.focus({ preventScroll: true });
  }, [panel]);

  // Every hook above this line: a refused session draws nothing.
  if (inbox.refused) return null;
  const count = inbox.unacknowledged;
  // Its name says the count; in the sidebar's rail (GOAL_HOME H14) so does its tooltip.
  const name = count === null ? "Notifications" : `Notifications, ${count.toLocaleString()} unacknowledged`;

  function go(href: string) {
    setOpen(false);
    (onMove(href) ?? row.current)?.focus({ preventScroll: true });
  }

  return (
    <>
      <Tooltip content={name} placement="right" off={!rail || open}>
        <button ref={row} type="button" className="shell-item shell-notifications" aria-label={name}
                aria-expanded={open} aria-controls={open ? panelId : undefined}
                onClick={() => setOpen((value) => !value)} onBlur={leave}>
          <Bell size={16} aria-hidden="true" />
          <span className="shell-label">Notifications</span>
          {count ? <span className="shell-unread" aria-hidden="true" /> : null}
        </button>
      </Tooltip>
      {open ? (
        <div ref={panel} id={panelId} tabIndex={-1} className="notifications-popover" role="group" aria-label="Notifications" onBlur={leave}>
          {/* Outside every screen's boundary, so a bad answer here takes down only this. */}
          <ScreenBoundary screen="Notifications">
            <Suspense fallback={<LoadingState label="Loading notifications..." />}>
              <NotificationsPanel onGo={go} onSettled={settle} />
            </Suspense>
          </ScreenBoundary>
        </div>
      ) : null}
    </>
  );
}
