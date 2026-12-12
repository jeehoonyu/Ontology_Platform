import { useSyncExternalStore } from "react";

/** Whether a media query matches now, re-read when it changes (GOAL_HOME H12: where the walkthrough sits). */
export function useMediaQuery(query: string): boolean {
  return useSyncExternalStore(
    (listener) => {
      const list = window.matchMedia(query);
      list.addEventListener("change", listener);
      return () => list.removeEventListener("change", listener);
    },
    () => window.matchMedia(query).matches,
  );
}
