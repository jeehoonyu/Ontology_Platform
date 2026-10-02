import { useEffect, useSyncExternalStore } from "react";
import { APPS } from "./apps";
import { readStored, readStoredJson, removeStored, writeStored } from "./storage";
import { hrefForResource, RESOURCE_KINDS, viewOf, type ResourceKind, type RouteParams } from "../utils/navigation";

/**
 * What this browser opened, newest first (GOAL_HOME H5). A resource is recorded when its
 * screen resolves the one the URL names (GOAL_FOUNDATIONS A6), so a default or automatic
 * selection, an unknown id and a failed load are never recorded; an app is recorded when its
 * view opens naming none. Kept in this browser's storage and labelled so, 20 at most, and
 * nothing here is needed to render: storage that throws leaves the list in this page only
 * (GOAL_FOUNDATIONS A2), and a stored value of any other shape is read as no entries.
 */
export type RecentKind = ResourceKind | "app";

export interface Recent {
  kind: RecentKind;
  id: string;
  label: string;
  href: string;
}

const KEY = "ontology.recents";
/** Before H5 the sidebar kept up to five view ids here. Read once into the new list, then dropped. */
const OLD_KEY = "ontology.recentViews";
export const RECENTS_KEPT = 20;

export const RECENT_KIND_LABEL: Record<RecentKind, string> = {
  app: "App",
  dataset: "Dataset",
  pipeline_graph: "Pipeline",
  workshop: "Workshop module",
  aip_logic: "AIP Logic",
  investigation_graph: "Investigation",
  entity_resolution: "Entity resolution",
  object: "Object",
  object_type: "Object type",
};

const KINDS = new Set<string>(["app", ...RESOURCE_KINDS]);
const APP_LABEL = new Map(APPS.map((app) => [app.id, app.label]));

/** An entry opens what it names: an app is one the registry lists, at its view; a resource, at its kind's view. */
function isRecent(value: unknown): value is Recent {
  if (!value || typeof value !== "object") return false;
  const entry = value as Record<string, unknown>;
  if (typeof entry.kind !== "string" || !KINDS.has(entry.kind) || typeof entry.id !== "string" || entry.id === ""
      || typeof entry.label !== "string" || entry.label === "" || typeof entry.href !== "string") return false;
  if (entry.kind === "app") return APP_LABEL.has(entry.id) && entry.href === `/workspace/${entry.id}`;
  return entry.href.startsWith(`/workspace/${viewOf(entry.kind as ResourceKind)}?`);
}

const isList = (value: unknown): value is unknown[] => Array.isArray(value);

function appRecent(view: string): Recent | null {
  const label = APP_LABEL.get(view);
  return label ? { kind: "app", id: view, label, href: `/workspace/${view}` } : null;
}

/** The newest of each place, twenty at most: every list this module keeps passes through here. */
function kept(entries: Recent[]): Recent[] {
  const seen = new Set<string>();
  const unique = entries.filter((entry) => !seen.has(entry.href) && Boolean(seen.add(entry.href)));
  return unique.slice(0, RECENTS_KEPT);
}

function load(): Recent[] {
  if (readStored(OLD_KEY) !== null) {
    // Carried over only while there are no recents yet; dropped either way.
    if (readStored(KEY) === null) {
      const carried = kept(readStoredJson(OLD_KEY, isList, [])
        .map((view) => (typeof view === "string" ? appRecent(view) : null))
        .filter((entry): entry is Recent => entry !== null));
      if (carried.length) writeStored(KEY, JSON.stringify(carried));
    }
    removeStored(OLD_KEY);
  }
  return kept(readStoredJson(KEY, isList, []).filter(isRecent));
}

let current: Recent[] | null = null;
const listeners = new Set<() => void>();
const snapshot = (): Recent[] => (current ??= load());
const notify = () => listeners.forEach((listener) => listener());

/** Another tab of this browser wrote the list: read it again. */
function onStorage(event: StorageEvent) {
  if (event.key !== KEY && event.key !== null) return;
  current = load();
  notify();
}

function subscribe(listener: () => void) {
  if (!listeners.size) window.addEventListener("storage", onStorage);
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
    if (!listeners.size) window.removeEventListener("storage", onStorage);
  };
}

/** Puts an entry first, keyed by its href, so reopening a place moves it rather than repeating it. */
export function recordRecent(entry: Recent): void {
  const list = snapshot();
  const first = list[0];
  if (first && first.href === entry.href && first.label === entry.label && first.kind === entry.kind) return;
  current = kept([entry, ...list]);
  writeStored(KEY, JSON.stringify(current));
  notify();
}

export function recordApp(view: string): void {
  const entry = appRecent(view);
  if (entry) recordRecent(entry);
}

export function useRecents(): Recent[] {
  return useSyncExternalStore(subscribe, snapshot);
}

/** A URL its kind cannot build (a required param missing) is no recent, rather than a thrown render. */
function hrefOf(kind: ResourceKind, id: string, context: RouteParams): string {
  try {
    return hrefForResource(kind, id, context);
  } catch {
    return "";
  }
}

/**
 * Records the resource a screen has resolved: call it with the URL's id and the resource's
 * name once both are known, and with neither while it is unresolved.
 */
export function useRecordRecent(kind: ResourceKind, id: string | null | undefined, label: string | null | undefined,
                                context: RouteParams = {}): void {
  const href = id ? hrefOf(kind, id, context) : "";
  useEffect(() => {
    if (id && label && href) recordRecent({ kind, id, label, href });
  }, [kind, id, label, href]);
}
