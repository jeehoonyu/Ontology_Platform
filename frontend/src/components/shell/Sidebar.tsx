import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { ChevronRight, History, LayoutGrid, LogIn, LogOut, Menu, Search, User, X } from "lucide-react";
import { logout, type AuthSession } from "../../api/authApi";
import { APP_CATEGORIES, APP_ICONS, APPS, DEFAULT_APPS, type AppEntry } from "../../lib/apps";
import { RECENT_KIND_LABEL, useRecents, type Recent } from "../../lib/recents";
import { classNames } from "../../utils/format";
import { navigate, navigateHref } from "../../utils/navigation";
import { Dialog } from "../layout/Dialog";
import { Status } from "./Status";

/**
 * The shell's sidebar (GOAL_HOME H7): the original's grouped single-line rows. Search; then
 * Recent, Ontology and Applications; an APPLICATIONS section of the current app and the
 * registry's default apps; the backend's Status and the account at the foot (H9). A row is
 * shown only when something is behind it, so Home, Notifications and the rest arrive with the
 * conditions that build them. Below 1101 the rows fold into the bar's menu, which lists every app by
 * category with the recents and the account.
 */

/** Views a fixed row opens: they are never repeated in the APPLICATIONS section. */
const ROW_VIEWS = new Set(["ontology"]);
// The sidebar shows the newest few of the twenty recents it keeps, and says so when it cuts.
const RECENTS_SHOWN = 5;

interface Session {
  value: AuthSession | null;
  loading: boolean;
  error: string;
}

export function Sidebar({ view, session, onSearch }: { view: string; session: Session; onSearch: () => void }) {
  const [navigationOpen, setNavigationOpen] = useState(false);
  const [recentOpen, setRecentOpen] = useState(true);
  const [appsOpen, setAppsOpen] = useState(false);
  // Read here, where the sidebar is always mounted, not in the list a fold unmounts: while a
  // subscriber is listening, another tab's recents arrive, and this tab's next record keeps them.
  const recents = useRecents();
  const toggle = useRef<HTMLButtonElement>(null);
  const recentId = useId();
  const sectionId = useId();
  const titleId = useId();

  // A move closes the menu however it was made: a row, a recent, the palette, Back.
  useEffect(() => setNavigationOpen(false), [view]);

  function openView(next: string) {
    navigate(next);
    setNavigationOpen(false);
  }

  function openRecent(entry: Recent) {
    navigateHref(entry.href);
    setNavigationOpen(false);
  }

  // Escape closes the narrow menu and gives focus back to its toggle, whichever row had it:
  // the menu's directory unmounts as it closes. A dialog takes its own Escape first.
  function closeMenu(event: KeyboardEvent) {
    if (event.key !== "Escape" || !navigationOpen) return;
    event.preventDefault();
    setNavigationOpen(false);
    toggle.current?.focus();
  }

  const defaults = DEFAULT_APPS.filter((app) => !ROW_VIEWS.has(app.id));
  const current = APPS.find((app) => app.id === view);
  const section = current && !ROW_VIEWS.has(current.id) && !defaults.some((app) => app.id === current.id)
    ? [current, ...defaults] : defaults;
  const ontology = APPS.find((app) => app.id === "ontology");
  const OntologyIcon = ontology ? APP_ICONS[ontology.icon] as (typeof APP_ICONS)[string] | undefined : undefined;

  return (
    <>
      <aside className={classNames("sidebar", navigationOpen && "navigation-open")} onKeyDown={closeMenu}>
        <div className="shell-header">
          <span className="shell-logo" aria-hidden="true">OA</span>
          <strong>Ontology AIP</strong>
        </div>
        <button type="button" className="shell-item shell-search" aria-label="Search and commands" onClick={onSearch}>
          <Search size={16} aria-hidden="true" />
          <span className="shell-label">Search</span>
          <kbd className="shell-hint">Ctrl K</kbd>
        </button>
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
            <button type="button" className="shell-item" aria-expanded={recentOpen} aria-controls={recentOpen ? recentId : undefined}
                    onClick={() => setRecentOpen((open) => !open)}>
              <History size={16} aria-hidden="true" />
              <span className="shell-label">Recent</span>
              <ChevronRight size={16} className="shell-chevron" aria-hidden="true" />
            </button>
            {recentOpen ? <RecentList id={recentId} recents={recents} onOpen={openRecent} /> : null}
            {ontology ? (
              <button type="button" className="shell-item shell-wide-only" aria-current={view === ontology.id ? "page" : undefined}
                      onClick={() => openView(ontology.id)}>
                {OntologyIcon ? <OntologyIcon size={16} aria-hidden="true" /> : <span aria-hidden="true" />}
                <span className="shell-label">Ontology</span>
              </button>
            ) : null}
            <button type="button" className="shell-item shell-wide-only" aria-haspopup="dialog" onClick={() => setAppsOpen(true)}>
              <LayoutGrid size={16} aria-hidden="true" />
              <span className="shell-label">Applications</span>
            </button>
          </div>
          <nav className="shell-group shell-section shell-wide-only" aria-labelledby={sectionId}>
            <span id={sectionId} className="shell-section-label">Applications</span>
            {section.map((app) => <AppRow key={app.id} app={app} current={app.id === view} onOpen={openView} />)}
          </nav>
          {navigationOpen ? <div className="shell-menu-directory"><AppDirectory view={view} onOpen={openView} /></div> : null}
          <div className="shell-group shell-foot">
            <Status view={view} />
            <AuthIdentity session={session.value} loading={session.loading} error={session.error} />
          </div>
        </div>
      </aside>
      {appsOpen ? (
        <Dialog className="shell-directory-dialog" labelledBy={titleId} onClose={() => setAppsOpen(false)}>
          <strong id={titleId} className="shell-directory-title">Applications</strong>
          <AppDirectory view={view} onOpen={(id) => { setAppsOpen(false); navigate(id); }} />
        </Dialog>
      ) : null}
    </>
  );
}

function AppRow({ app, current, onOpen }: { app: AppEntry; current: boolean; onOpen: (view: string) => void }) {
  // An icon the map lacks draws nothing rather than taking the sidebar down; the registry
  // test names it.
  const Icon = APP_ICONS[app.icon] as (typeof APP_ICONS)[string] | undefined;
  return (
    <button type="button" className="shell-item" aria-current={current ? "page" : undefined} onClick={() => onOpen(app.id)}>
      {Icon ? <Icon size={16} aria-hidden="true" /> : <span aria-hidden="true" />}
      <span className="shell-label">{app.label}</span>
    </button>
  );
}

/** Every app, by the registry's categories in its order (GOAL_HOME H6a), each in registry order. */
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

/** The account, one row at the foot: name and roles on one line. H10 makes it a menu. */
function AuthIdentity({ session, loading, error }: { session: AuthSession | null; loading: boolean; error: string }) {
  if (loading) return <div className="shell-item auth-identity"><User size={16} aria-hidden="true" /><span className="shell-label">Checking session...</span></div>;
  if (error || !session?.authenticated) {
    return (
      <a className="shell-item auth-identity" href={`/auth/login?next=${encodeURIComponent(window.location.pathname + window.location.search)}`}>
        <LogIn size={16} aria-hidden="true" /><span className="shell-label">Sign in</span>
      </a>
    );
  }
  return (
    <div className="shell-item auth-identity">
      <User size={16} aria-hidden="true" />
      <span className="shell-label">{session.display_name} <small>{session.roles.join(", ")}</small></span>
      {session.auth_mode === "oidc" ? (
        <button type="button" title="Sign out" aria-label="Sign out" onClick={async () => { await logout(); window.location.assign("/auth/login"); }}>
          <LogOut size={15} aria-hidden="true" />
        </button>
      ) : null}
    </div>
  );
}
