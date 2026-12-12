import { useSyncExternalStore } from "react";

/**
 * The inbox's unacknowledged count (GOAL_HOME H8), fed by every GET /ops/inbox answer: the
 * Notifications row's once per page load, the popover's on each open and after each acknowledge,
 * and Operations' inbox's. So an acknowledge anywhere lowers the row with no request of its own.
 * Nothing polls: the count can grow stale in a page left open until one of those asks again
 * (decision DX). An answer never replaces one asked for later; an answer of any other shape is no
 * count at all, never a crash. Only the row's own count decides that nothing is behind the row: a
 * 401 or 403 there (decision AB), not on a list read while the popover is open.
 *
 * `acknowledged` moves each time the popover acknowledges one, so a list on screen, the popover's
 * or Operations' inbox, asks again rather than offering what is already acknowledged.
 */
export interface InboxState {
  unacknowledged: number | null;
  refused: boolean;
  acknowledged: number;
}

let state: InboxState = { unacknowledged: null, refused: false, acknowledged: 0 };
let asked = 0;
let shown = 0;
const listeners = new Set<() => void>();

function publish(next: Partial<InboxState>) {
  state = { ...state, ...next };
  listeners.forEach((listener) => listener());
}

export function noteInbox<T>(request: Promise<T>, decidesRefusal = false): Promise<T> {
  const turn = ++asked;
  return request.then((page) => {
    const count = (page as { unacknowledged?: unknown } | null)?.unacknowledged;
    if (turn > shown) {
      shown = turn;
      publish({ unacknowledged: typeof count === "number" && Number.isInteger(count) && count >= 0 ? count : null, refused: false });
    }
    return page;
  }, (error: unknown) => {
    if (decidesRefusal && turn > shown && /^(401|403) /.test(error instanceof Error ? error.message : "")) {
      shown = turn;
      publish({ unacknowledged: null, refused: true });
    }
    throw error;
  });
}

/** The popover acknowledged one: lists on screen ask again. */
export function noteAcknowledged() {
  publish({ acknowledged: state.acknowledged + 1 });
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export const useInbox = () => useSyncExternalStore(subscribe, () => state);
