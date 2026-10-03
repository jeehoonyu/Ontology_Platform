import { useMemo, useSyncExternalStore, type MouseEvent } from "react";
import table from "../routes.json";
import { APPS, SHELL_VIEWS } from "../lib/apps";

// GOAL_FOUNDATIONS A6: each workspace place has one URL, /workspace/<view>?<params>. The server
// matches one path segment (main.py serve_workspace_view), so an id always travels in the query.
// routes.json is the one table; oms/app/workspace_routes.py is the server's copy and
// oms/test_workspace_routes.py holds them equal. This rides in the entry chunk because App.tsx
// imports it: a module only lazy screens import gets a chunk of its own and a request on open
// (vite.config.ts: DragKit, graphLayout, Tabs).
interface ViewRoute { params: string[]; defaults?: Record<string, string>; filters?: string[] }
interface KindRoute { view: string; param: string; requires?: string[] }
const VIEWS: Record<string, ViewRoute | undefined> = table.views;
const KINDS: Record<string, KindRoute> = table.kinds;
export type RouteParams = Record<string, string | null | undefined>;
export type ResourceKind = keyof typeof table.kinds;

// Bare /workspace, and a view the shell does not draw (the legacy UI's files and applications),
// open Home (GOAL_HOME H4, decision Z).
const HOME = "home";
export function currentWorkspaceView(allowedViews: Set<string>, fallback = HOME): string {
  const match = window.location.pathname.match(/\/workspace\/([^/?#]+)/);
  const view = match?.[1] || fallback;
  return allowedViews.has(view) ? view : fallback;
}

const here = () => window.location.pathname + window.location.search;
// The views the shell draws: the registry's apps and its shell views (GOAL_FOUNDATIONS A9, GOAL_HOME H3).
const DRAWN = new Set([...APPS, ...SHELL_VIEWS].map((entry) => entry.id));
/**
 * The view the URL draws: bare /workspace, and a view the shell does not draw (the legacy UI's
 * files), draw Home, so the Home row there, marked current, adds no entry.
 */
function openView(): string | undefined {
  const path = window.location.pathname;
  if (/^\/workspace\/?$/.test(path)) return HOME;
  const view = path.match(/^\/workspace\/([^/]+)$/)?.[1];
  return view && !DRAWN.has(view) ? HOME : view;
}
const readSearch = () => window.location.search;
function onLocationChange(listener: () => void) {
  window.addEventListener("popstate", listener);
  return () => window.removeEventListener("popstate", listener);
}
function paramsOf(view: string, search: string): Record<string, string> {
  const route = VIEWS[view];
  const query = new URLSearchParams(search);
  return Object.fromEntries((route?.params ?? []).map((name) => [name, query.get(name) || route?.defaults?.[name] || ""]));
}

/**
 * The params `view` declares, each its default or "" when the URL names none. Re-read on every
 * navigate(), Back and Forward, not only at mount: ScreenBoundary is keyed by view, so a history
 * step that changes only the query reaches a screen that stays mounted.
 */
export function useRouteParams(view: string): Readonly<Record<string, string>> {
  const search = useSyncExternalStore(onLocationChange, readSearch);
  return useMemo(() => paramsOf(view, search), [view, search]);
}

/**
 * A place's one spelling: declared params only, in the table's order, empty values and defaults
 * left out, no bare "?". Exported for a link to a view: the search page's kinds and Quicksearch's
 * All results (GOAL_HOME H3).
 */
export function hrefFor(view: string, params: RouteParams = {}): string {
  const route = VIEWS[view];
  const query = new URLSearchParams();
  for (const name of route?.params ?? []) {
    const value = params[name];
    if (value && value !== route?.defaults?.[name]) query.set(name, value);
  }
  const search = query.toString();
  return search ? `/workspace/${view}?${search}` : `/workspace/${view}`;
}

/**
 * Opens a place in this page: pushState, then popstate for App and every reader. The place
 * already open adds no entry, and the last view's query never carries: the href is built from
 * `params` alone. A change to the view's filters alone (routes.json) narrows the place open and
 * replaces its entry, so Back leaves the place rather than each search typed. Only event
 * handlers call it, never effects: a default or automatic selection never writes the URL
 * (main.tsx runs StrictMode, which would run an effect's write twice).
 */
export function navigate(view: string, params: RouteParams = {}): void {
  if (isOpen(view, params)) return;
  const href = hrefFor(view, params);
  const open = openView();
  const route = VIEWS[view];
  const before = open === view ? paramsOf(view, window.location.search) : null;
  const after = paramsOf(view, new URL(href, window.location.origin).search);
  const onlyFilters = before !== null
    && (route?.params ?? []).every((name) => (route?.filters ?? []).includes(name) || before[name] === after[name]);
  if (onlyFilters) window.history.replaceState({}, "", href);
  else window.history.pushState({}, "", href);
  window.dispatchEvent(new PopStateEvent("popstate"));
}

/**
 * Whether a place is the one already open, where navigate adds nothing. However its URL spells
 * it (?tab=command from an old link, a param no screen reads, %20 for a space), it is the same
 * place: read back through the table, it is this href.
 */
export function isOpen(view: string, params: RouteParams = {}): boolean {
  const href = hrefFor(view, params);
  const open = openView();
  return href === here() || (open === view && href === hrefFor(view, paramsOf(view, window.location.search)));
}

/** The params that open one resource: its kind's param, and what else its URL requires. */
function resourceParams(kind: ResourceKind, id: string, context: RouteParams): RouteParams {
  const { param, requires = [] } = KINDS[kind];
  const missing = requires.filter((name) => !context[name]);
  if (missing.length) throw new Error(`a ${kind} URL needs ${missing.join(", ")}`);
  return { ...context, [param]: id };
}

/** The view that opens a kind of resource. */
export const viewOf = (kind: ResourceKind): string => KINDS[kind].view;

/** Every kind of resource the table names. */
export const RESOURCE_KINDS = Object.keys(KINDS) as ResourceKind[];

/** Whether a string from a URL names one of those kinds. */
export const isKind = (value: string): value is ResourceKind => (RESOURCE_KINDS as readonly string[]).includes(value);

/** The params of `view` that name a resource: a URL with one of these opens that resource. */
export const resourceParamsOf = (view: string): string[] =>
  Object.values(KINDS).filter((kind) => kind.view === view).map((kind) => kind.param);

/** The URL that opens one resource, for a link. */
export function hrefForResource(kind: ResourceKind, id: string, context: RouteParams = {}): string {
  return hrefFor(KINDS[kind].view, resourceParams(kind, id, context));
}

/** Opens one resource in this page, as a user's choice: pushed, so Back returns. */
export function openResource(kind: ResourceKind, id: string, context: RouteParams = {}): void {
  navigate(KINDS[kind].view, resourceParams(kind, id, context));
}

/**
 * A server-written href: opened in this page when it names a workspace view (keeping its
 * declared params), and as a page load otherwise -- always for ?legacy=1, which only the server
 * answers.
 */
export function navigateHref(href: string): void {
  const url = new URL(href, window.location.origin);
  const view = url.origin === window.location.origin ? url.pathname.match(/^\/workspace\/([^/]+)$/)?.[1] : undefined;
  if (!view || url.searchParams.has("legacy")) window.location.assign(href);
  else navigate(view, Object.fromEntries(url.searchParams));
}

/** A link's click: a plain one opens its href in this page; a modified one keeps the browser's own (a new tab or window). */
export function follow(event: MouseEvent<HTMLAnchorElement>, href: string): void {
  if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  navigateHref(href);
}
