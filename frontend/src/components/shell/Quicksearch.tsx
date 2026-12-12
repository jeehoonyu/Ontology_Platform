import { useEffect, useId, useRef, useState, type KeyboardEvent, type MouseEvent } from "react";
import { Search } from "lucide-react";
import { api } from "../../api";
import { APP_ICONS, APPS, appsMatching, categoryLabel } from "../../lib/apps";
import { RECENT_KIND_LABEL } from "../../lib/recents";
import { hrefFor, isOpen, navigateHref, RESOURCE_KINDS, type ResourceKind } from "../../utils/navigation";

/**
 * Quicksearch (GOAL_HOME H2): Ctrl+J, or the sidebar's Search row, finds any resource a screen
 * opens. It asks `GET /search` for the routes.json kinds by name, and the server counts every
 * match before it cuts (H2a), so the note can say "Showing 25 of 30". The Apps chip matches the
 * registry here, as the palette does, and asks nothing.
 *
 * The rows are links. The arrow keys move between the field and them; Enter on a row, or a
 * plain click, opens it in this tab, and a modified click keeps the link's own new tab. Enter in
 * the field opens the first row of the answer for what is typed, never one left from before.
 * When the server holds more than the rows shown, All results under the list opens the search
 * page with the typed text (H3).
 * The body loads lazily inside App's Dialog, which owns Escape, the focus trap and the opener.
 */

type ChipId = "apps" | "objects" | "datasets" | "pipelines" | "more";

// The chip each routes.json kind sits under: a kind added there fails tsc until it has one.
const CHIP_OF: Record<ResourceKind, Exclude<ChipId, "apps">> = {
  dataset: "datasets", pipeline_graph: "pipelines", workshop: "more", aip_logic: "more",
  investigation_graph: "more", entity_resolution: "more", object: "objects", object_type: "objects",
};
const CHIPS: Array<{ id: ChipId; label: string; name?: string }> = [
  { id: "apps", label: "Apps" },
  { id: "objects", label: "Objects" },
  { id: "datasets", label: "Datasets" },
  { id: "pipelines", label: "Pipelines" },
  { id: "more", label: "More", name: "More: Workshop modules, AIP Logic, Investigations, Entity resolution" },
];
// The rows one search shows. The server counts every match before it cuts, and the note says so.
const ROWS = 25;
const WAIT_MS = 200;

// Quicksearch and the search page ask only for kinds a screen opens, so every row has an app_url
// (decision BQ).
export interface SearchRow { kind: ResourceKind; id: string; title: string; app_url: string; project_id: string }
export interface SearchAnswer { count: number; total: number; counts: Partial<Record<ResourceKind, number>>; results: SearchRow[] }
interface Shown { asked: string; answer?: SearchAnswer; error?: string }
interface Row { key: string; href: string; title: string; path: string; kind: string; icon?: string }

function searchResources(text: string, kinds: readonly ResourceKind[], signal: AbortSignal) {
  const kindQuery = kinds.map((kind) => `kind=${kind}`).join("&");
  return api<SearchAnswer>(`/search?q=${encodeURIComponent(text)}&${kindQuery}&limit=${ROWS}`, { signal });
}

/** The server's own words for a refusal; anything that is not an answer is the network. */
export function reason(error: unknown): string {
  const answered = /^(\d{3}) ([^:]*): ([\s\S]*)$/.exec(error instanceof Error ? error.message : String(error));
  if (!answered) return "Search could not reach the backend.";
  if (answered[1] === "422") {
    try {
      const detail = JSON.parse(answered[3]).detail;
      if (typeof detail?.message === "string") return detail.message;
    } catch {
      // Not JSON: say what the status said.
    }
  }
  return `Search failed: ${answered[1]} ${answered[2]}`.trim();
}

/** The registry icon of the app a link opens, so the icon says where the row goes. */
export function iconOf(href: string): string | undefined {
  const view = href.match(/^\/workspace\/([^/?#]+)/)?.[1];
  return APPS.find((app) => app.id === view)?.icon;
}

export function Quicksearch({ onClose }: { onClose: () => void }) {
  const noteId = useId();
  const field = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const more = useRef<HTMLAnchorElement>(null);
  const [text, setText] = useState("");
  const [chip, setChip] = useState<ChipId | null>(null);
  const [shown, setShown] = useState<Shown | null>(null);
  const query = text.trim();
  const asked = `${chip ?? ""}\n${query}`;
  // A search is live while there is text and a resource chip (or none); its answer counts only
  // when it was for what is asked now.
  const live = query !== "" && chip !== "apps";
  const pending = live && shown?.asked !== asked;
  const answer = live && !pending ? shown?.answer : undefined;
  const error = live && !pending ? shown?.error : undefined;

  useEffect(() => {
    if (!live) return undefined;
    const controller = new AbortController();
    const kinds = chip ? RESOURCE_KINDS.filter((kind) => CHIP_OF[kind] === chip) : RESOURCE_KINDS;
    const timer = window.setTimeout(() => {
      searchResources(query, kinds, controller.signal).then(
        (found) => { if (!controller.signal.aborted) setShown({ asked, answer: found }); },
        (problem) => { if (!controller.signal.aborted) setShown({ asked, error: reason(problem) }); });
    }, WAIT_MS);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [asked, live, chip, query]);

  // A row that had focus and left with its answer drops focus to the page, where a canvas's
  // keys would take the next press: it goes back to the field.
  useEffect(() => {
    if (document.activeElement === document.body) field.current?.focus();
  }, [shown]);

  // A new answer starts at its top, where the row Enter opens is.
  useEffect(() => {
    if (list.current) list.current.scrollTop = 0;
  }, [shown, chip]);

  // While a newer answer is awaited the last one's rows stay, marked busy; a cleared field or
  // the Apps chip shows none of them.
  const rows: Row[] = chip === "apps"
    ? appsMatching(text).map((app) => ({ key: `app:${app.id}`, href: `/workspace/${app.id}`, title: app.label,
                                          path: categoryLabel(app), kind: "App", icon: app.icon }))
    : live
      ? (shown?.answer?.results ?? []).map((row) => ({ key: `${row.kind}:${row.id}`, href: row.app_url, title: row.title,
                                                       path: row.project_id, kind: RECENT_KIND_LABEL[row.kind] ?? row.kind,
                                                       icon: iconOf(row.app_url) }))
      : [];
  const links = () => [...Array.from(list.current?.querySelectorAll<HTMLAnchorElement>("a.quicksearch-row") ?? []),
                       ...(more.current ? [more.current] : [])];
  // All results: only for a cut answer of the text typed now, and never to the page already open,
  // however its URL spells it.
  const allHref = hrefFor("search", { q: query });
  const offerAll = Boolean(answer && answer.total > answer.count) && !isOpen("search", { q: query });

  function openHref(href: string) {
    navigateHref(href);
    onClose();
  }

  function open(event: MouseEvent<HTMLAnchorElement>, href: string) {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    openHref(href);
  }

  function fieldKeys(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      links()[0]?.focus();
    } else if (event.key === "Enter" && !event.nativeEvent.isComposing && event.keyCode !== 229
               && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
      const first = chip === "apps" || answer ? rows[0] : undefined;
      if (first) {
        event.preventDefault();
        openHref(first.href);
      }
    }
  }

  function rowKeys(event: KeyboardEvent<HTMLElement>) {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    const all = links();
    const at = all.indexOf(document.activeElement as HTMLAnchorElement);
    if (at < 0) return;
    // The arrows move focus, and nothing scrolls on its own: not the list, not the page behind.
    event.preventDefault();
    if (event.key === "ArrowDown") all[Math.min(at + 1, all.length - 1)].focus();
    else if (at === 0) field.current?.focus();
    else all[at - 1].focus();
  }

  return (
    <>
      <label className="quicksearch-field">
        <Search size={18} aria-hidden="true" />
        <input ref={field} autoFocus aria-label="Search" aria-describedby={noteId} placeholder="Search by name"
               autoComplete="off" spellCheck={false} value={text} onChange={(event) => setText(event.target.value)}
               onKeyDown={fieldKeys} />
      </label>
      <div className="quicksearch-chips" role="group" aria-label="Filter by kind">
        {CHIPS.map((entry) => (
          <button key={entry.id} type="button" aria-pressed={chip === entry.id} aria-label={entry.name}
                  onClick={() => setChip((pressed) => (pressed === entry.id ? null : entry.id))}>
            {entry.label}
          </button>
        ))}
      </div>
      <p id={noteId} className="quicksearch-note" role="note" aria-live="polite">
        {chip === "apps" ? `${rows.length} ${rows.length === 1 ? "app" : "apps"}`
          : !query ? "Type to search."
          : pending ? "Searching..."
          : answer ? (answer.total > answer.count ? <>Showing {answer.count} of {answer.total.toLocaleString()}</>
                     : answer.total ? `${answer.total} ${answer.total === 1 ? "result" : "results"}` : "No results")
          : null}
      </p>
      {error ? <p className="quicksearch-alert" role="alert">{error}</p> : null}
      <ul ref={list} className="quicksearch-results" aria-label="Results" aria-busy={pending || undefined} onKeyDown={rowKeys}>
        {rows.map((row) => {
          const Icon = row.icon ? (APP_ICONS[row.icon] as (typeof APP_ICONS)[string] | undefined) : undefined;
          return (
            <li key={row.key}>
              <a className="quicksearch-row" href={row.href} onClick={(event) => open(event, row.href)}>
                {Icon ? <Icon size={16} aria-hidden="true" /> : <span aria-hidden="true" />}
                <span><strong>{row.title}</strong><small>{row.path}</small></span>
                <span className="quicksearch-kind">{row.kind}</span>
              </a>
            </li>
          );
        })}
      </ul>
      {offerAll ? (
        <a ref={more} className="quicksearch-all" href={allHref} onClick={(event) => open(event, allHref)} onKeyDown={rowKeys}>
          <Search size={16} aria-hidden="true" />
          <span><strong>All results</strong><small>for {"\u201c"}{query}{"\u201d"}</small></span>
        </a>
      ) : null}
    </>
  );
}
