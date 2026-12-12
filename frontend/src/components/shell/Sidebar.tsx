import { useEffect, useId, useLayoutEffect, useRef, useState, type KeyboardEvent } from "react";
import { ArrowLeftToLine, ArrowRightToLine, ChevronRight, History, House, LayoutGrid, ListChecks, Menu, Search, Sparkles, X } from "lucide-react";
import type { AuthSession } from "../../api/authApi";
import { APP_CATEGORIES, APP_ICONS, APPS, DEFAULT_APPS, ROW_VIEWS, type AppEntry } from "../../lib/apps";
import { RECENT_KIND_LABEL, useRecents, type Recent } from "../../lib/recents";
import { readStored, writeStored } from "../../lib/storage";
import { classNames } from "../../utils/format";
import { navigate, navigateHref } from "../../utils/navigation";
import { Tooltip } from "../layout/Tooltip";
import { Account, KeyboardShortcuts } from "./Account";
import { loadFavorites, useFavorites } from "./Favorites";
import { Notifications } from "./Notifications";
import { Status } from "./Status";
import { WALKTHROUGH_ID } from "./Walkthrough";

/**
 * The shell's sidebar (GOAL_HOME H7): the original's grouped single-line rows. Search, which
 * opens Quicksearch (H2); then Home (H4), Notifications (H8), Recent, Ontology and Applications,
 * which opens the launcher (H6); an APPLICATIONS section of the current app and the apps the person
 * starred, kept by the server (H13), else the registry's default apps; AIP Assist (H15), the Walkthrough
 * row (H12), the backend's Status (H9) and the Account menu (H10) at the foot. From 1101 up the header's toggle
 * collapses it to a rail of icons (H14), each named and showing its name in a tooltip; it is this
 * browser's choice, kept like the recents. A row is shown only
 * when something is behind it, so the rest arrive with the conditions that build them. Below
 * 1101 the rows fold into the bar's menu, which lists every app by category with the recents and
 * the account.
 */

// The sidebar shows the newest few of the twenty recents it keeps, and says so when it cuts.
const RECENTS_SHOWN = 5;
// Collapsed to the rail (GOAL_HOME H14) is this browser's choice (decision FX), read before the first
// paint so the sidebar never draws wide and then shrinks. Anything but "1" is expanded; storage that
// throws is expanded and keeps nothing (lib/storage.ts).
const COLLAPSED_KEY = "ontology.sidebar.collapsed";
export const readCollapsed = () => readStored(COLLAPSED_KEY) === "1";
export const keepCollapsed = (collapsed: boolean) => writeStored(COLLAPSED_KEY, collapsed ? "1" : "0");

interface Session {
  value: AuthSession | null;
  loading: boolean;
  error: string;
}

export function Sidebar({ view, session, onSearch, onApplications, walkthroughOpen, onWalkthrough, inert, collapsed, wide, onCollapse, onAssist }: {
  view: string; session: Session; onSearch: () => void; onApplications: () => void;
  walkthroughOpen: boolean; onWalkthrough: () => void; inert?: boolean; onAssist: () => void;
  /** The rail is chosen (`collapsed`) and shown only beside the app (`wide`, from 1101). */
  collapsed: boolean; wide: boolean; onCollapse: () => void;
}) {
  const [navigationOpen, setNavigationOpen] = useState(false);
  const [recentOpen, setRecentOpen] = useState(true);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  // Read here, where the sidebar is always mounted, not in the list a fold unmounts: while a
  // subscriber is listening, another tab's recents arrive, and this tab's next record keeps them.
  const recents = useRecents();
  // Asked here, once per page load: the sidebar never remounts, and the section, Home and every star
  // read the one answer (GOAL_HOME H13).
  const favorites = useFavorites();
  useEffect(() => { loadFavorites(); }, []);
  const toggle = useRef<HTMLButtonElement>(null);
  const recentId = useId();
  const sectionId = useId();
  const rail = collapsed && wide;
  const collapseToggle = useRef<HTMLButtonElement>(null);
  const aside = useRef<HTMLElement>(null);
  // What last held focus in the sidebar, forgotten once focus or a press goes elsewhere: a width, the
  // rail, or the narrow menu folding under a move hiding it gives focus to the toggle shown there,
  // never the page. A dialog a row opened gives focus back itself, to its trigger when the row is
  // hidden (Dialog).
  const lastFocus = useRef<HTMLElement | null>(null);
  useEffect(() => {
    const away = (event: PointerEvent) => { if (!aside.current?.contains(event.target as Node)) lastFocus.current = null; };
    document.addEventListener("pointerdown", away, true);
    return () => document.removeEventListener("pointerdown", away, true);
  }, []);
  useLayoutEffect(() => {
    const was = lastFocus.current;
    const active = document.activeElement;
    if (!was || (was.isConnected && was.getClientRects().length)) return;
    if (active && active !== document.body && active !== was) return;
    (wide ? collapseToggle.current : toggle.current)?.focus({ preventScroll: true });
  }, [wide, rail, navigationOpen]);
  // Each row is always wrapped, its tooltip switched by `off`, so no row remounts as the rail comes or goes.
  const tip = (content: string, row: Parameters<typeof Tooltip>[0]["children"], off = !rail) =>
    <Tooltip content={content} placement="right" off={off}>{row}</Tooltip>;

  // A move closes the menu however it was made: a row, a recent, the palette, Back, or an AIP Assist
  // match on the view already open, which changes its place but not its view (navigate's popstate).
  useEffect(() => setNavigationOpen(false), [view]);
  useEffect(() => {
    const fold = () => setNavigationOpen(false);
    window.addEventListener("popstate", fold);
    return () => window.removeEventListener("popstate", fold);
  }, []);
  // The walkthrough opened, from here or from Get started, folds it: a row it would give focus to
  // later is never one the menu is about to fold away.
  useEffect(() => { if (walkthroughOpen) setNavigationOpen(false); }, [walkthroughOpen]);

  function openView(next: string) {
    navigate(next);
    setNavigationOpen(false);
  }

  function openRecent(entry: Recent) {
    navigateHref(entry.href);
    setNavigationOpen(false);
  }

  // A move from Notifications' popover closes the narrow menu too, and gives focus to its toggle,
  // since the row it came from folds away with it; from 1101 up, where the toggle is hidden (a menu
  // opened before the window grew still reads as open), the row keeps focus.
  function moveFromPopover(href: string) {
    const folded = navigationOpen && window.matchMedia("(max-width: 1100px)").matches;
    navigateHref(href);
    setNavigationOpen(false);
    return folded ? toggle.current : null;
  }

  // Escape closes the narrow menu and gives focus back to its toggle, whichever row had it:
  // the menu's directory unmounts as it closes. A dialog takes its own Escape first.
  function closeMenu(event: KeyboardEvent) {
    if (event.key !== "Escape" || !navigationOpen) return;
    event.preventDefault();
    setNavigationOpen(false);
    toggle.current?.focus();
  }

  // The current app first, then the starred apps in the order starred, else the defaults. Until the
  // favorites answer, the current app alone: the answer only adds rows below it, never above a row
  // that holds focus, and takes none away.
  const current = APPS.find((app) => app.id === view && !ROW_VIEWS.has(app.id));
  const starred = (favorites.apps ?? []).filter((app) => !ROW_VIEWS.has(app.id));
  const under = favorites.apps === null && !favorites.unavailable ? []
    : starred.length ? starred : DEFAULT_APPS.filter((app) => !ROW_VIEWS.has(app.id));
  const section = current ? [current, ...under.filter((app) => app.id !== current.id)] : under;
  // A star answered after the launcher closed can take away the section row that holds focus: the
  // current app's row, which the section never drops, takes it, or else the Applications row.
  const sectionNav = useRef<HTMLElement>(null);
  const applicationsRow = useRef<HTMLButtonElement>(null);
  const sectionHeld = useRef(false);
  sectionHeld.current = Boolean(sectionNav.current?.contains(document.activeElement));
  const sectionIds = section.map((app) => app.id).join(" ");
  useLayoutEffect(() => {
    const active = document.activeElement;
    if (!sectionHeld.current || (active && active !== document.body)) return;
    (sectionNav.current?.querySelector<HTMLElement>('.shell-item[aria-current="page"]') ?? applicationsRow.current)?.focus({ preventScroll: true });
  }, [sectionIds]);
  const ontology = APPS.find((app) => app.id === "ontology");
  const OntologyIcon = ontology ? APP_ICONS[ontology.icon] as (typeof APP_ICONS)[string] | undefined : undefined;

  return (
    <>
      <aside ref={aside} className={classNames("sidebar", navigationOpen && "navigation-open")} onKeyDown={closeMenu} inert={inert}
             onFocus={(event) => { lastFocus.current = event.target as HTMLElement; }}
             onBlur={(event) => { if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget as Node)) lastFocus.current = null; }}>
        <div className="shell-header">
          <span className="shell-logo" aria-hidden="true">OA</span>
          <strong>Ontology AIP</strong>
          {/* Collapses the sidebar to its rail and back (GOAL_HOME H14): one node, so focus stays on it. */}
          {tip(collapsed ? "Expand sidebar" : "Collapse sidebar",
            <button ref={collapseToggle} type="button" className="shell-collapse" aria-expanded={!collapsed}
                    aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"} onClick={onCollapse}>
              {collapsed ? <ArrowRightToLine size={16} aria-hidden="true" /> : <ArrowLeftToLine size={16} aria-hidden="true" />}
            </button>, !wide)}
        </div>
        {tip("Search",
          <button type="button" className="shell-item shell-search" aria-label="Search" aria-haspopup="dialog"
                  aria-keyshortcuts="Control+J" onClick={onSearch}>
            <Search size={16} aria-hidden="true" />
            <span className="shell-label">Search</span>
            <kbd className="shell-hint">Ctrl J</kbd>
          </button>)}
        <button
          ref={toggle}
          type="button"
          className="sidebar-toggle"
          aria-controls="primary-navigation"
          aria-expanded={navigationOpen}
          aria-label={navigationOpen ? "Close workspace navigation" : "Open workspace navigation"}
          onClick={() => setNavigationOpen((open) => !open)}
        >
          {navigationOpen ? <X size={18} /> : <Menu size={18} />}
        </button>
        <div className="shell-body" id="primary-navigation">
          <div className="shell-group shell-tools">
            {tip("Home",
              <button type="button" className="shell-item" aria-label="Home" aria-current={view === "home" ? "page" : undefined} onClick={() => openView("home")}>
                <House size={16} aria-hidden="true" />
                <span className="shell-label">Home</span>
              </button>)}
            <Notifications view={view} onMove={moveFromPopover} rail={rail} />
            {/* In the rail its list cannot show: Recent expands the sidebar with the list open (decision GA). */}
            {tip("Recent",
              <button type="button" className="shell-item" aria-label="Recent" aria-expanded={rail ? false : recentOpen}
                      aria-controls={recentOpen && !rail ? recentId : undefined}
                      onClick={() => { if (rail) { setRecentOpen(true); onCollapse(); } else setRecentOpen((open) => !open); }}>
                <History size={16} aria-hidden="true" />
                <span className="shell-label">Recent</span>
                <ChevronRight size={16} className="shell-chevron" aria-hidden="true" />
              </button>)}
            {recentOpen && !rail ? <RecentList id={recentId} recents={recents} onOpen={openRecent} /> : null}
            {ontology ? tip("Ontology",
              <button type="button" className="shell-item shell-wide-only" aria-label="Ontology" aria-current={view === ontology.id ? "page" : undefined}
                      onClick={() => openView(ontology.id)}>
                {OntologyIcon ? <OntologyIcon size={16} aria-hidden="true" /> : <span aria-hidden="true" />}
                <span className="shell-label">Ontology</span>
              </button>) : null}
            {tip("Applications",
              <button ref={applicationsRow} type="button" className="shell-item shell-wide-only" aria-label="Applications" aria-haspopup="dialog" onClick={onApplications}>
                <LayoutGrid size={16} aria-hidden="true" />
                <span className="shell-label">Applications</span>
              </button>)}
          </div>
          {/* Drawn once it holds a row: on Home, before the favorites answer, it has none. */}
          {section.length ? (
            <nav ref={sectionNav} className="shell-group shell-section shell-wide-only" aria-labelledby={sectionId}>
              <span id={sectionId} className="shell-section-label">Applications</span>
              {section.map((app) => <AppRow key={app.id} app={app} current={app.id === view} onOpen={openView} rail={rail} />)}
            </nav>
          ) : null}
          {navigationOpen ? <div className="shell-menu-directory"><AppDirectory view={view} onOpen={openView} /></div> : null}
          <div className="shell-group shell-foot">
            {/* AIP Assist (GOAL_HOME H15): opens its dialog, which says where its answers come from. */}
            {tip("AIP Assist",
              <button type="button" className="shell-item shell-assist-row" aria-label="AIP Assist" aria-haspopup="dialog" onClick={onAssist}>
                <Sparkles size={16} aria-hidden="true" />
                <span className="shell-label">AIP Assist</span>
              </button>)}
            {/* The walkthrough (GOAL_HOME H12): opens and closes the panel; opening folds the narrow menu. */}
            {tip("Walkthrough",
              <button type="button" className="shell-item shell-walkthrough-row" aria-label="Walkthrough" aria-expanded={walkthroughOpen}
                      aria-controls={walkthroughOpen ? WALKTHROUGH_ID : undefined} onClick={onWalkthrough}>
                <ListChecks size={16} aria-hidden="true" />
                <span className="shell-label">Walkthrough</span>
              </button>, !rail || walkthroughOpen)}
            <Status view={view} rail={rail} />
            <Account view={view} session={session.value} loading={session.loading} error={session.error}
                     onShortcuts={() => setShortcutsOpen(true)} rail={rail} />
          </div>
        </div>
      </aside>
      {shortcutsOpen ? <KeyboardShortcuts onClose={() => setShortcutsOpen(false)} /> : null}
    </>
  );
}

/** An app's row; the section's carry a tooltip, shown in the rail (`rail` given), the narrow directory's none. */
function AppRow({ app, current, onOpen, rail }: { app: AppEntry; current: boolean; onOpen: (view: string) => void; rail?: boolean }) {
  // An icon the map lacks draws nothing rather than taking the sidebar down; the registry
  // test names it.
  const Icon = APP_ICONS[app.icon] as (typeof APP_ICONS)[string] | undefined;
  const row = (
    <button type="button" className="shell-item" aria-label={app.label} aria-current={current ? "page" : undefined} onClick={() => onOpen(app.id)}>
      {Icon ? <Icon size={16} aria-hidden="true" /> : <span aria-hidden="true" />}
      <span className="shell-label">{app.label}</span>
    </button>
  );
  return rail === undefined ? row : <Tooltip content={app.label} placement="right" off={!rail}>{row}</Tooltip>;
}

/** The narrow menu's directory: every app, by the registry's categories in its order (GOAL_HOME H6a). */
function AppDirectory({ view, onOpen }: { view: string; onOpen: (view: string) => void }) {
  const prefix = useId();
  return (
    <nav className="shell-directory" aria-label="Workspaces">
      {APP_CATEGORIES.map((category) => (
        <div key={category.id} className="shell-directory-group" role="group" aria-labelledby={`${prefix}-${category.id}`}>
          <span id={`${prefix}-${category.id}`} className="shell-section-label">{category.label}</span>
          {APPS.filter((app) => app.category === category.id).map((app) => (
            <AppRow key={app.id} app={app} current={app.id === view} onOpen={onOpen} />
          ))}
        </div>
      ))}
    </nav>
  );
}

/**
 * What this browser opened (GOAL_HOME H5), under the Recent row. The cut, the state that
 * lifts it and the button that does stay in this one function, where the truncation gate
 * reads them together.
 */
function RecentList({ id, recents, onOpen }: { id: string; recents: Recent[]; onOpen: (entry: Recent) => void }) {
  const [allRecents, setAllRecents] = useState(false);
  if (!recents.length) return <p id={id} className="shell-recent-empty" role="note">Nothing opened in this browser yet.</p>;
  const shownRecents = allRecents ? recents : recents.slice(0, RECENTS_SHOWN);
  return (
    // A navigation landmark, but not a <nav>: the sidebar's own navigation is the section.
    <div id={id} className="recent-links" role="navigation" aria-label="Recent">
      <small role="note">{shownRecents.length < recents.length ? <>{shownRecents.length} of {recents.length}, in this browser</> : "In this browser"}</small>
      {shownRecents.map((entry) => (
        // A link, because a recent is a place: a plain click opens it in this page, and a
        // new tab or window opens it the way any link does.
        <a key={entry.href} href={entry.href} onClick={(event) => {
          if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
          event.preventDefault();
          onOpen(entry);
        }}>
          <span>{entry.label}</span>
          <small>{RECENT_KIND_LABEL[entry.kind]}</small>
        </a>
      ))}
      {recents.length > RECENTS_SHOWN ? (
        <button type="button" className="recent-links-more" aria-expanded={allRecents} onClick={() => setAllRecents((all) => !all)}>
          {allRecents ? "Show fewer" : `Show all ${recents.length}`}
        </button>
      ) : null}
    </div>
  );
}
