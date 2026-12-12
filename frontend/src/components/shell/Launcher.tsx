import { useEffect, useId, useRef, useState, type KeyboardEvent, type MouseEvent } from "react";
import { Search } from "lucide-react";
import { APP_CATEGORIES, APP_ICONS, appsMatching, categoryLabel, type AppEntry } from "../../lib/apps";
import { hrefFor, navigateHref } from "../../utils/navigation";
import { FavoriteStar } from "./Favorites";

/**
 * The Applications launcher (GOAL_HOME H6), opened by the sidebar's Applications row. The field finds
 * apps by the palette's rule; the categories count what it finds, so each count is the rows it shows,
 * and with the field blank All apps is the registry's length. A row selects; Open, or Enter, opens the
 * app in this tab, and a modified click on Open keeps the link's new tab. Create new shows only on an
 * app whose registry entry carries `create`. Favorite stars the app, pinning it to the sidebar and Home
 * (H13): the star is the sidebar's store's, imported from the entry. The body loads lazily inside App's
 * Dialog, which owns Escape, the focus trap and the opener.
 */
const ALL = { id: "", label: "All apps" };
const modified = (event: { metaKey: boolean; ctrlKey: boolean; shiftKey: boolean; altKey: boolean }) =>
  event.metaKey || event.ctrlKey || event.shiftKey || event.altKey;

/** A category's apps among the matches, or under All apps every match by category: the rows, in order. */
function groupsOf(matches: AppEntry[], chosen: string) {
  return APP_CATEGORIES.filter((entry) => !chosen || entry.id === chosen)
    .map((entry) => ({ ...entry, apps: matches.filter((app) => app.category === entry.id) }))
    .filter((group) => group.apps.length);
}

function Tile({ app, size = 16 }: { app: AppEntry; size?: number }) {
  // An icon the map lacks draws nothing rather than taking the launcher down; the registry test names it.
  const Icon = APP_ICONS[app.icon] as (typeof APP_ICONS)[string] | undefined;
  return <span className="launcher-tile" aria-hidden="true">{Icon ? <Icon size={size} /> : null}</span>;
}

export function Launcher({ onClose }: { onClose: () => void }) {
  const prefix = useId();
  const field = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const [text, setText] = useState("");
  const [chosen, setChosen] = useState("");      // a category id; "" is All apps
  const [selected, setSelected] = useState("");  // an app id
  const query = text.trim();
  const matches = appsMatching(text);
  const countOf = (id: string) => (id ? matches.filter((app) => app.category === id).length : matches.length);
  const category = APP_CATEGORIES.find((entry) => entry.id === chosen);
  const groups = groupsOf(matches, chosen);
  const rows = groups.flatMap((group) => group.apps);
  const current = rows.find((app) => app.id === selected) ?? rows[0];
  const openHref = current ? hrefFor(current.id) : "";
  const create = current?.create;
  const where = category ? ` in ${category.label}` : "";
  const note = !rows.length ? `No app${where} matches “${query}”`
    : `${rows.length} ${rows.length === 1 ? "app" : "apps"}${where}${query ? `${rows.length === 1 ? " matches" : " match"} “${query}”` : ""}`;

  // A choice the new rows hide gives way to their first row, for good: it does not come back.
  function keepChoice(nextMatches: AppEntry[], nextChosen: string) {
    const nextRows = groupsOf(nextMatches, nextChosen).flatMap((group) => group.apps);
    if (!nextRows.some((app) => app.id === selected)) setSelected(nextRows[0]?.id ?? "");
  }
  function choose(id: string) {
    setChosen(id);
    keepChoice(matches, id);
  }
  function type(next: string) {
    setText(next);
    keepChoice(appsMatching(next), chosen);
  }
  function go(href: string) {
    navigateHref(href);
    onClose();
  }
  function follow(event: MouseEvent<HTMLAnchorElement>, href: string) {
    if (event.button !== 0 || modified(event)) return;
    event.preventDefault();
    go(href);
  }
  const options = () => Array.from(list.current?.querySelectorAll<HTMLElement>('[role="option"]') ?? []);
  // New text or a new category keeps the row Enter opens in sight: the list keeps its scroll otherwise.
  useEffect(() => {
    if (current) options()[rows.indexOf(current)]?.scrollIntoView({ block: "nearest" });
    // Only when the text or the category changes; a click or an arrow already shows its row.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query, chosen]);
  function fieldKeys(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === "ArrowDown" && current) {
      event.preventDefault();
      options()[rows.indexOf(current)]?.focus();
    } else if (event.key === "Enter" && !event.nativeEvent.isComposing && event.keyCode !== 229 && !modified(event) && current) {
      event.preventDefault();
      go(openHref);
    }
  }
  function rowKeys(event: KeyboardEvent<HTMLButtonElement>, at: number) {
    if (event.key === "Enter" && !modified(event)) {
      event.preventDefault();
      go(hrefFor(rows[at].id));
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const next = at + (event.key === "ArrowDown" ? 1 : -1);
      if (next < 0) field.current?.focus();
      else if (next < rows.length) {
        setSelected(rows[next].id);
        options()[next]?.focus();
      }
    }
  }
  const row = (app: AppEntry) => (
    <button key={app.id} type="button" role="option" className="launcher-row" aria-selected={app.id === current?.id}
            tabIndex={app.id === current?.id ? 0 : -1} aria-labelledby={`${prefix}-${app.id}`}
            aria-describedby={`${prefix}-${app.id}-about`} onClick={() => setSelected(app.id)}
            onKeyDown={(event) => rowKeys(event, rows.indexOf(app))}>
      <Tile app={app} />
      <span><strong id={`${prefix}-${app.id}`}>{app.label}</strong><small id={`${prefix}-${app.id}-about`}>{app.description}</small></span>
    </button>
  );
  return (
    <>
      <label className="launcher-field">
        <Search size={18} aria-hidden="true" />
        {/* Described by the note and the app Enter opens, which the details name. */}
        <input ref={field} autoFocus aria-label="Search applications" placeholder="Search applications"
               aria-describedby={current ? `${prefix}-note ${prefix}-current` : `${prefix}-note`} autoComplete="off"
               spellCheck={false} value={text} onChange={(event) => type(event.target.value)} onKeyDown={fieldKeys} />
      </label>
      <div className="launcher-categories" role="group" aria-label="Categories">
        {[ALL, ...APP_CATEGORIES].filter((entry) => !entry.id || entry.id === chosen || countOf(entry.id) > 0).map((entry) => (
          <button key={entry.id || "all"} type="button" aria-current={entry.id === chosen ? "true" : undefined}
                  onClick={() => choose(entry.id)}>
            <span>{entry.label}</span> <span className="launcher-count">{countOf(entry.id)}</span>
          </button>
        ))}
      </div>
      <div className="launcher-list">
        <p id={`${prefix}-note`} className="launcher-note" role="note" aria-live="polite">{note}</p>
        {rows.length ? (
          <div ref={list} className="launcher-rows" role="listbox" aria-label={category?.label ?? ALL.label}>
            {category ? rows.map(row) : groups.map((group) => (
              <div key={group.id} role="group" aria-labelledby={`${prefix}-g-${group.id}`}>
                <span id={`${prefix}-g-${group.id}`} className="launcher-group-label">{group.label}</span>
                {group.apps.map(row)}
              </div>
            ))}
          </div>
        ) : null}
      </div>
      <div className="launcher-details">
        {current ? (
          <>
            <Tile app={current} size={24} />
            <h2 id={`${prefix}-current`}>{current.label}</h2>
            <p className="launcher-category">{categoryLabel(current)}</p>
            <p>{current.description}</p>
            <div className="launcher-actions">
              <a className="launcher-open" href={openHref} aria-label={`Open ${current.label}`} onClick={(event) => follow(event, openHref)}>Open</a>
              {create ? (
                <a className="launcher-create" href={create} onClick={(event) => follow(event, create)}>Create new</a>
              ) : null}
              {/* Keyed by the app, so another app's star starts with its own empty lines. */}
              <FavoriteStar key={current.id} app={current} className="launcher-favorite" />
            </div>
          </>
        ) : null}
      </div>
    </>
  );
}
