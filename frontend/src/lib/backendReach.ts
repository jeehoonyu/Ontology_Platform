import { useSyncExternalStore } from "react";

/**
 * Whether the backend can be reached (GOAL_HOME H9), fed by every API request through
 * `request()` in `api.ts`. Offline is a request the network refused, or a 502, 503 or 504
 * that `/health/live` then confirms: the backend answers 502 and 503 itself for a failed
 * connector or a missing optional dependency, and only the probe tells that from a front
 * proxy with no backend behind it. Any other answer, a 401, a 404 or a 500 among them, is the
 * backend answering, and screens say what it said. Nothing polls: the next request, or the
 * banner's Retry now, finds out that it is back.
 */
export interface Reach {
  offline: boolean;
  /** When the backend was first found unreachable, in milliseconds; 0 while it answers. */
  since: number;
}

let reach: Reach = { offline: false, since: 0 };
const listeners = new Set<() => void>();
// A page being unloaded aborts its fetches, which is not the backend going away. Guarded, so
// the module imports outside a browser: a spec imports a helper from an API module that
// imports `api.ts`, which imports this.
let unloading = false;
if (typeof window !== "undefined") {
  window.addEventListener("pagehide", () => { unloading = true; });
  window.addEventListener("pageshow", () => { unloading = false; });
}

function publish(next: Reach) {
  if (next.offline === reach.offline) return;
  reach = next;
  listeners.forEach((listener) => listener());
}

const unreachable = () => {
  if (!unloading) publish({ offline: true, since: Date.now() });
};
const reachable = () => publish({ offline: false, since: 0 });

let probe: Promise<void> | null = null;

/** Asks `/health/live` once, with one probe in flight at a time. Not through `request()`. */
export function probeBackend(): Promise<void> {
  probe ??= fetch("/health/live", { cache: "no-store", credentials: "same-origin" })
    .then((response) => (response.ok ? reachable() : unreachable()), unreachable)
    .finally(() => { probe = null; });
  return probe;
}

export function noteNetworkFailure(error: unknown) {
  if (error instanceof DOMException && error.name === "AbortError") return;
  unreachable();
}

export function noteResponse(status: number) {
  if (status >= 502 && status <= 504) void probeBackend();
  else reachable();
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useBackendReach(): Reach {
  return useSyncExternalStore(subscribe, () => reach);
}
