import { useEffect, useLayoutEffect, useRef, useState, type MouseEvent } from "react";
import { Search } from "lucide-react";
import { api } from "../api";
import type { AuthSession } from "../api/authApi";
import { EmptyState, ErrorBanner, LoadingState, Panel } from "../components/data/DataDisplay";
import { SegmentedControl } from "../components/layout/Tabs";
import { Page } from "../components/workbench/Workbench";
import { APP_ICONS, APPS } from "../lib/apps";
import { RECENT_KIND_LABEL, useRecents } from "../lib/recents";
import { useFavorites } from "../components/shell/Favorites";
import { WALKTHROUGH_ID } from "../components/shell/Walkthrough";
import { hrefFor, navigateHref } from "../utils/navigation";

/**
 * Home (GOAL_HOME H4): where /workspace arrives (decision Z). The session is App's, asked once,
 * so nothing here asks for it; and a shell view is never a recent, so opening Home records
 * nothing. Search opens Quicksearch; Get started opens the walkthrough (H12), or brings focus to
 * it when it is open; Recently opened lists the files this browser opened, or the projects; Apps, the
 * registry's first eight, and every one here on request (decision DB, kept at H6: DO); Favorites, the
 * apps the person starred (H13), from the sidebar's one answer, last so its arrival moves nothing.
 */

// The registry's first apps, in its order: View all shows every one here.
const APPS_SHOWN = 8;
// The newest projects shown before Show all.
const PROJECTS_SHOWN = 10;
type RecentTab = "files" | "projects";
const RECENT_TABS = [{ id: "files", label: "Files" }, { id: "projects", label: "Projects" }] as const;
interface Project { id: string; display_name: string; created_at: number | null }

/** A plain click opens the place in this tab; a modified click keeps the link's own new tab. */
function follow(event: MouseEvent<HTMLAnchorElement>, href: string) {
  if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  navigateHref(href);
}

const listProjects = (signal: AbortSignal) => api<Project[]>("/tenancy/projects", { signal });
// The server orders by name (tenancy.py): newest created first here, a tie by name, then by id.
const newestFirst = (rows: Project[]) => [...rows].sort((a, b) =>
  (b.created_at ?? 0) - (a.created_at ?? 0) || a.display_name.localeCompare(b.display_name) || a.id.localeCompare(b.id));
const createdOn = (seconds: number) =>
  new Date(seconds * 1000).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });

/** What a failed request says: the status the server answered, or that none did. */
function failure(error: unknown): string {
  const answered = /^(\d{3}) ([^:]*):/.exec(error instanceof Error ? error.message : String(error));
  return answered ? `Projects could not be listed: ${answered[1]} ${answered[2]}`.trim()
    : "Projects could not be listed: the backend could not be reached.";
}

export function Home({ session, onSearch, walkthroughOpen, onWalkthrough }: {
  session: { value: AuthSession | null }; onSearch: () => void; walkthroughOpen: boolean; onWalkthrough: () => void;
}) {
  const [tab, setTab] = useState<RecentTab>("files");
  // A name only for a session that is signed in: pending, failed or signed out, it is "Welcome back".
  const name = session.value?.authenticated ? session.value.display_name : "";
  return (
    <Page title={name ? `Welcome back, ${name}` : "Welcome back"} subtitle="Search, pick up what this browser opened, or open an app.">
      <div className="home">
        <button type="button" className="home-search" aria-label="Search apps and resources" aria-haspopup="dialog"
                aria-keyshortcuts="Control+J" onClick={onSearch}>
          <Search size={16} aria-hidden="true" />
          <span>Search apps and resources</span>
          <kbd>Ctrl J</kbd>
        </button>
        {/* It names what is behind it: one sample scenario, walked from the server's own steps. */}
        <Panel title="Get started">
          <p>Walk the asset reliability sample, from sample data to a governed action, one step at a time.</p>
          <button type="button" className="home-start" aria-controls={walkthroughOpen ? WALKTHROUGH_ID : undefined} onClick={onWalkthrough}>Open the walkthrough</button>
        </Panel>
        <Panel title="Recently opened" action={<SegmentedControl label="Recently opened" options={RECENT_TABS} value={tab} onChange={setTab} />}>
          {tab === "files" ? <FileList /> : <ProjectList />}
        </Panel>
        <AppGrid />
        <FavoriteList />
      </div>
    </Page>
  );
}

/**
 * The apps the person starred, in the order starred (GOAL_HOME H13): the sidebar asked, once per page
 * load, and every star's answer replaces it. Absent with none; a load that failed says so here.
 */
function FavoriteList() {
  const favorites = useFavorites();
  // A star answered after the launcher closed can take away the link that holds focus: the link now
  // in its place takes it, or, with the panel gone, the last app above it.
  const list = useRef<HTMLUListElement>(null);
  const held = useRef(-1);
  held.current = list.current ? Array.from(list.current.querySelectorAll("a")).indexOf(document.activeElement as HTMLAnchorElement) : -1;
  const ids = favorites.apps?.map((app) => app.id).join(" ") ?? "";
  useLayoutEffect(() => {
    const active = document.activeElement;
    if (held.current < 0 || (active && active !== document.body)) return;
    const links = list.current ? Array.from(list.current.querySelectorAll<HTMLElement>("a")) : [];
    (links[Math.min(held.current, links.length - 1)] ?? document.querySelector<HTMLElement>(".home-apps li:last-child a"))?.focus({ preventScroll: true });
  }, [ids]);
  if (favorites.unavailable) {
    return <Panel title="Favorites"><div role="alert"><ErrorBanner message={favorites.unavailable} /></div></Panel>;
  }
  if (!favorites.apps?.length) return null;
  return (
    <Panel title="Favorites">
      <ul ref={list} className="home-recent" aria-label="Favorites">
        {favorites.apps.map((app) => (
          <li key={app.id}>
            <a href={hrefFor(app.id)} onClick={(event) => follow(event, hrefFor(app.id))}>
              <span>{app.label}</span>
              <small>App</small>
            </a>
          </li>
        ))}
      </ul>
    </Panel>
  );
}

/** The resources this browser opened, newest first (GOAL_HOME H5): the apps are the sidebar's Recent. */
function FileList() {
  const files = useRecents().filter((entry) => entry.kind !== "app");
  if (!files.length) {
    return <EmptyState title="No files opened yet" description="Datasets, pipelines and the other resources you open in this browser are listed here." />;
  }
  return (
    <>
      <p className="home-note" role="note">In this browser</p>
      <ul className="home-recent" aria-label="Files opened in this browser">
        {files.map((entry) => (
          <li key={entry.href}>
            <a href={entry.href} onClick={(event) => follow(event, entry.href)}>
              <span>{entry.label}</span>
              <small>{RECENT_KIND_LABEL[entry.kind]}</small>
            </a>
          </li>
        ))}
      </ul>
    </>
  );
}

/**
 * Every project this person can see, newest created first: nothing records a project opened, so
 * the note says what the order is. Mounted only while Projects is chosen, so each choice asks
 * once and leaving it cancels the request. The cut, the state that lifts it and the button stay
 * in this one function, where the truncation gate reads them together.
 */
function ProjectList() {
  const [answer, setAnswer] = useState<{ projects?: Project[]; error?: string } | null>(null);
  const [allProjects, setAllProjects] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    listProjects(controller.signal).then(
      (rows) => { if (!controller.signal.aborted) setAnswer({ projects: newestFirst(rows) }); },
      (error) => { if (!controller.signal.aborted) setAnswer({ error: failure(error) }); });
    return () => controller.abort();
  }, []);
  if (!answer) return <LoadingState label="Loading projects..." />;
  if (answer.error) return <div role="alert"><ErrorBanner message={answer.error} /></div>;
  const projects = answer.projects ?? [];
  if (!projects.length) return <EmptyState title="No projects" description="No active project is open to you." />;
  const shownProjects = allProjects ? projects : projects.slice(0, PROJECTS_SHOWN);
  return (
    <>
      <p className="home-note" role="note">
        {shownProjects.length < projects.length
          ? <>Showing {shownProjects.length} of {projects.length}, newest created first</>
          : <>{projects.length} {projects.length === 1 ? "project" : "projects"}, newest created first</>}
      </p>
      <ul className="home-projects" aria-label="Projects">
        {shownProjects.map((project) => (
          <li key={project.id}>
            <span><strong>{project.display_name}</strong><small>{project.id}</small></span>
            {typeof project.created_at === "number"
              ? <time dateTime={new Date(project.created_at * 1000).toISOString()}>Created {createdOn(project.created_at)}</time>
              : null}
          </li>
        ))}
      </ul>
      {projects.length > PROJECTS_SHOWN ? (
        <button type="button" aria-expanded={allProjects} onClick={() => setAllProjects((all) => !all)}>
          {allProjects ? "Show fewer" : `Show all ${projects.length}`}
        </button>
      ) : null}
    </>
  );
}

/** The registry's first eight apps, and every one on request, here (DB, kept at H6: DO). */
function AppGrid() {
  const [allApps, setAllApps] = useState(false);
  const shownApps = allApps ? APPS : APPS.slice(0, APPS_SHOWN);
  return (
    <Panel title="Apps" action={(
      <span className="home-actions">
        <small role="note">{shownApps.length < APPS.length ? <>{shownApps.length} of {APPS.length}</> : <>All {APPS.length}</>}</small>
        {APPS.length > APPS_SHOWN ? (
          <button type="button" aria-expanded={allApps} onClick={() => setAllApps((all) => !all)}>{allApps ? "Show fewer" : "View all"}</button>
        ) : null}
      </span>
    )}>
      <ul className="home-apps">
        {shownApps.map((app) => {
          const Icon = APP_ICONS[app.icon] as (typeof APP_ICONS)[string] | undefined;
          const href = hrefFor(app.id);
          return (
            <li key={app.id}>
              <a href={href} onClick={(event) => follow(event, href)}>
                {Icon ? <Icon size={24} aria-hidden="true" /> : <span aria-hidden="true" />}
                <span>{app.label}</span>
              </a>
            </li>
          );
        })}
      </ul>
    </Panel>
  );
}
