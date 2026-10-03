import { useEffect, useRef, useState, type FormEvent, type MouseEvent } from "react";
import { api } from "../api";
import { EmptyState, ErrorBanner, LoadingState } from "../components/data/DataDisplay";
import { iconOf, reason, type SearchAnswer } from "../components/shell/Quicksearch";
import { Page } from "../components/workbench/Workbench";
import { APP_ICONS } from "../lib/apps";
import { RECENT_KIND_LABEL } from "../lib/recents";
import { hrefFor, isKind, navigate, navigateHref, RESOURCE_KINDS, useRouteParams, type ResourceKind } from "../utils/navigation";

/**
 * The search page (GOAL_HOME H3): every match for a text, on a page with a URL, the search view
 * with `q` and `kind` in its query. One request asks every routed kind, and its counts are the
 * kinds listed beside the rows; choosing one asks the server for that kind alone, so "Showing
 * N of M" stays true under it. The server sends at most 250 rows a kind and has no next page
 * (decision CP), and the note says so. Quicksearch's All results opens it with the typed text.
 */

// The rows one page shows: the server's ceiling. It counts every match before it cuts, and the
// note says how many there are, and that there is no next page (decision CP).
const PAGE_ROWS = 250;

function searchPage(text: string, kinds: readonly ResourceKind[], signal: AbortSignal) {
  const kindQuery = kinds.map((kind) => `kind=${kind}`).join("&");
  return api<SearchAnswer>(`/search?q=${encodeURIComponent(text)}&${kindQuery}&limit=${PAGE_ROWS}`, { signal });
}

interface Shown { asked: string; answer?: SearchAnswer; error?: string }

/** A plain click opens the place in this tab; a modified click keeps the link's own new tab. */
function follow(event: MouseEvent<HTMLAnchorElement>, href: string) {
  if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  navigateHref(href);
}

export function SearchPage() {
  const route = useRouteParams("search");
  const query = route.q.trim();
  const kind = route.kind;
  const routedKind = isKind(kind) ? kind : null;
  const unknownKind = kind !== "" && !routedKind;
  const field = useRef<HTMLInputElement>(null);
  const [text, setText] = useState(route.q);
  // A history step or a link changes the text searched: the field follows.
  useEffect(() => setText(route.q), [route.q]);
  // Searching the text already shown, after a failure, asks again.
  const [attempt, setAttempt] = useState(0);
  const [all, setAll] = useState<Shown | null>(null);
  const [narrow, setNarrow] = useState<Shown | null>(null);
  const allAsked = `${query}\n${attempt}`;
  const narrowAsked = `${query}\n${routedKind ?? ""}\n${attempt}`;

  // Focus goes to the field when the page is drawn, and when the place searched changes while
  // focus is off the page: All results from Quicksearch, a history step that took the row it was
  // on. An effect, so it runs after a closing Quicksearch has handed focus back to its opener.
  // Focus on the page, on a kind just chosen, stays.
  useEffect(() => {
    const input = field.current;
    if (input && !input.closest("main")?.contains(document.activeElement)) input.focus();
  }, [route.q, kind]);

  useEffect(() => {
    if (!query) return undefined;
    const controller = new AbortController();
    searchPage(query, RESOURCE_KINDS, controller.signal).then(
      (found) => { if (!controller.signal.aborted) setAll({ asked: allAsked, answer: found }); },
      (problem) => { if (!controller.signal.aborted) setAll({ asked: allAsked, error: reason(problem) }); });
    // An answer is drawn only for the request that asked: one left from before goes with it.
    return () => { controller.abort(); setAll(null); };
  }, [query, allAsked]);

  useEffect(() => {
    if (!query || !routedKind) return undefined;
    const controller = new AbortController();
    searchPage(query, [routedKind], controller.signal).then(
      (found) => { if (!controller.signal.aborted) setNarrow({ asked: narrowAsked, answer: found }); },
      (problem) => { if (!controller.signal.aborted) setNarrow({ asked: narrowAsked, error: reason(problem) }); });
    return () => { controller.abort(); setNarrow(null); };
  }, [query, routedKind, narrowAsked]);

  // The answers count only when they were for what is asked now: rows left from before never show.
  const counted = query && all?.asked === allAsked ? all : undefined;
  const listed = !query ? undefined : !kind ? counted : routedKind && narrow?.asked === narrowAsked ? narrow : undefined;
  const answer = listed?.answer;
  const error = listed?.error ?? counted?.error;
  const counts = counted?.answer?.counts ?? {};
  const total = counted?.answer?.total ?? 0;
  // All kinds and each kind with a match, or the kind chosen, so it has its way back; none while
  // the text matches nothing, where each would open the same empty page.
  const facets = counted?.answer && total > 0
    ? [{ id: "", label: "All kinds", count: total },
       ...RESOURCE_KINDS.filter((each) => (counts[each] ?? 0) > 0 || each === routedKind)
         .map((each) => ({ id: each, label: RECENT_KIND_LABEL[each], count: counts[each] ?? 0 }))]
    : [];

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const next = text.trim();
    if (!next) {
      navigate("search");
      return;
    }
    // The same text asks again: its URL, at most rid of a kind no screen opens, asks nothing new.
    if (next === query) setAttempt((count) => count + 1);
    navigate("search", { q: next, kind: routedKind ?? "" });
  }

  let body;
  if (!query) {
    body = <EmptyState title="Search every resource" description="Type a name and press Enter." />;
  } else if (unknownKind) {
    const every = hrefFor("search", { q: query });
    body = <EmptyState title={`Search has no kind named "${kind}"`}
                       action={<a href={every} onClick={(event) => follow(event, every)}>Search every kind</a>} />;
  } else if (answer && answer.total === 0) {
    body = <EmptyState title={`No results for "${query}"`}
                       description={routedKind && total > 0 ? `Choose All kinds to see its ${total.toLocaleString()} results.`
                                                            : "Check the spelling, or try another word."} />;
  } else if (answer) {
    body = (
      <ul className="search-page-results" aria-label="Results">
        {answer.results.map((row) => {
          const icon = iconOf(row.app_url);
          const Icon = icon ? (APP_ICONS[icon] as (typeof APP_ICONS)[string] | undefined) : undefined;
          return (
            <li key={`${row.kind}:${row.id}`}>
              <a className="search-page-row" href={row.app_url} onClick={(event) => follow(event, row.app_url)}>
                {Icon ? <Icon size={16} aria-hidden="true" /> : <span aria-hidden="true" />}
                <span><strong>{row.title}</strong><small>{row.project_id}</small></span>
                <span className="search-page-kind">{RECENT_KIND_LABEL[row.kind] ?? row.kind}</span>
              </a>
            </li>
          );
        })}
      </ul>
    );
  } else if (!error) {
    body = <LoadingState label="Searching..." />;
  }

  return (
    <Page title="Search" subtitle="Every resource a screen opens whose name or stored fields hold the words.">
      <form className="search-page-form" role="search" onSubmit={submit}>
        <input ref={field} type="search" aria-label="Search" placeholder="Search by name" autoComplete="off" spellCheck={false}
               value={text} onChange={(event) => setText(event.target.value)} />
        <button type="submit">Search</button>
      </form>
      <div className="search-page">
        {facets.length ? (
          <nav className="search-page-facets" aria-label="Kinds">
            <ul>
              {facets.map((facet) => {
                const href = hrefFor("search", { q: query, kind: facet.id });
                const current = !unknownKind && facet.id === (routedKind ?? "");
                return (
                  <li key={facet.id || "all"}>
                    <a href={href} aria-current={current ? "page" : undefined} onClick={(event) => follow(event, href)}>
                      <span>{facet.label}</span>
                      <span className="search-page-count">{facet.count.toLocaleString()}</span>
                    </a>
                  </li>
                );
              })}
            </ul>
          </nav>
        ) : null}
        <div className="search-page-body">
          {query && !unknownKind ? (
            <p className="search-page-note" role="note" aria-live="polite">
              {!answer ? null
                : answer.total > answer.count
                  ? <>Showing {answer.count} of {answer.total.toLocaleString()}, best matches first. {routedKind ? "Add a word to narrow them" : "Choose a kind or add a word to narrow them"}; there is no next page.</>
                  : answer.total ? `${answer.total} ${answer.total === 1 ? "result" : "results"}` : "No results"}
            </p>
          ) : null}
          {error ? <div role="alert"><ErrorBanner message={error} /></div> : null}
          {body}
        </div>
      </div>
    </Page>
  );
}
