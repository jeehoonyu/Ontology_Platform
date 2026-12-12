import { useId, useState, useSyncExternalStore } from "react";
import { Star } from "lucide-react";
import { api } from "../../api";
import { APPS, ROW_VIEWS, type AppEntry } from "../../lib/apps";

/**
 * The signed-in person's favorites (GOAL_HOME H13), kept by the server for them (decision T,
 * `GET /ui-state/favorites`, H13a), so they survive a reload and a second browser. Asked once per page
 * load by the sidebar, which never remounts, and replaced by each star's answer, so the APPLICATIONS
 * section, Home and every star read one list. An app is the only kind so far (decision FH).
 *
 * A star is offered only once that list has answered, and one write is in flight at a time, page-wide,
 * so no answer is older than the one shown. Only the page-load read decides that favorites are
 * unavailable; a refused star says so and changes nothing. Nothing polls (as DX): another browser's
 * star shows here on the next load. The star lives here, beside the store the sidebar imports, so the
 * lazy launcher imports it from the entry: a module only lazy screens import is a chunk, and a request,
 * of its own (vite.config.ts).
 */
export interface Favorites {
  /** The favorite apps in the order starred; null until the page-load read answers. */
  apps: AppEntry[] | null;
  /** Why favorites could not be loaded; empty when they could. */
  unavailable: string;
  /** The app whose star is being written, page-wide; null when none is. */
  writing: string | null;
}

const PATH = "/ui-state/favorites";
let state: Favorites = { apps: null, unavailable: "", writing: null };
const listeners = new Set<() => void>();

function publish(next: Partial<Favorites>) {
  state = { ...state, ...next };
  listeners.forEach((listener) => listener());
}

/** The apps an answer names, in its order; an entry of another kind, or an app the registry lacks, is dropped. */
function read(answer: unknown): AppEntry[] | null {
  const rows = (answer as { favorites?: unknown } | null)?.favorites;
  if (!Array.isArray(rows)) return null;
  return rows.flatMap((row) => {
    const entry = row as { kind?: unknown; id?: unknown } | null;
    const app = entry?.kind === "app" ? APPS.find((each) => each.id === entry.id) : undefined;
    return app ? [app] : [];
  });
}

/** What a failed request says: the status and the server's detail, or that none answered. */
function failure(problem: unknown): string {
  const answered = /^(\d{3}) ([^:]*):\s*([\s\S]*)$/.exec(problem instanceof Error ? problem.message : String(problem));
  if (!answered) return "the backend could not be reached";
  let detail = answered[3];
  try {
    const body = JSON.parse(detail) as { detail?: unknown };
    if (typeof body.detail === "string") detail = body.detail;
  } catch { /* not JSON: the text as sent */ }
  return `${answered[1]} ${answered[2]}`.trim() + (detail ? `: ${detail}` : "");
}

/** The sidebar asks, once per page load. */
export function loadFavorites(): void {
  api<unknown>(PATH).then((answer) => {
    const apps = read(answer);
    publish(apps ? { apps } : { unavailable: "Favorites could not be loaded: the server sent no favorites; reload the page to try again" });
  }, (problem: unknown) => publish({ unavailable: `Favorites could not be loaded: ${failure(problem)}; reload the page to try again` }));
}

/** One star or unstar, page-wide one at a time: null if another is in flight, "" if it landed, else why not. */
async function write(app: AppEntry, starred: boolean): Promise<string | null> {
  if (state.writing !== null) return null;
  publish({ writing: app.id });
  try {
    const apps = read(await api<unknown>(PATH, { method: "PUT", body: JSON.stringify({ kind: "app", id: app.id, starred }) }));
    if (!apps) return "the server sent no favorites";
    publish({ apps });
    return "";
  } catch (problem) {
    return failure(problem);
  } finally {
    publish({ writing: null });
  }
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

export const useFavorites = () => useSyncExternalStore(subscribe, () => state);

/** Where a pinned app shows: Ontology Manager has its own sidebar row, so only Home lists it. */
const where = (app: AppEntry) => (ROW_VIEWS.has(app.id) ? "Home; it has its own row in the sidebar" : "the sidebar and Home");

/**
 * An app's star: pressed when it is a favorite, by the server's answer. Its lines are its own: keyed
 * by the app where it is drawn, another app's star starts empty, and a write that lands after its star
 * left is unspoken, though the section and Home follow the list.
 */
export function FavoriteStar({ app, className }: { app: AppEntry; className?: string }) {
  const favorites = useFavorites();
  const ids = useId();
  const [said, setSaid] = useState({ status: "", alert: "" });
  const pinned = favorites.apps?.some((each) => each.id === app.id) ?? false;
  const ready = favorites.apps !== null || Boolean(favorites.unavailable);
  async function press() {
    if (favorites.unavailable || state.writing !== null) return;
    const starring = !pinned;
    setSaid({ status: "", alert: "" });
    const problem = await write(app, starring);
    if (problem === null) return;
    const listed = state.apps?.some((each) => each.id === app.id) ?? false;
    if (problem) setSaid({ status: "", alert: `${app.label} was not ${starring ? "pinned" : "unpinned"}: ${problem}.` });
    else if (starring !== listed) setSaid({ status: "", alert: `${app.label} was not ${starring ? "pinned" : "unpinned"}: the server did not list it so.` });
    else setSaid({ status: starring ? `${app.label} is pinned to ${where(app)}.` : `${app.label} is no longer pinned.`, alert: "" });
  }
  return (
    <span className={["favorite-star", className].filter(Boolean).join(" ")}>
      {ready ? (
        <button type="button" aria-pressed={pinned} disabled={Boolean(favorites.unavailable)}
                aria-disabled={(!favorites.unavailable && favorites.writing !== null) || undefined}
                aria-busy={favorites.writing === app.id || undefined}
                aria-describedby={favorites.unavailable ? `${ids}-why` : undefined} onClick={() => void press()}>
          <Star size={16} aria-hidden="true" />
          Favorite
        </button>
      ) : null}
      {/* Both there before they speak, so a screen reader hears what each comes to say. */}
      <span className="favorite-said" role="status">{said.status}</span>
      <span className="favorite-alert" role="alert">{said.alert}</span>
      {favorites.unavailable ? <small id={`${ids}-why`}>{favorites.unavailable}</small> : null}
    </span>
  );
}
