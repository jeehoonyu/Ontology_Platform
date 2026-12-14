import { useEffect, useMemo, useState, type CSSProperties, type ReactNode } from "react";
import { Inbox } from "lucide-react";
import { asString, classNames, formatValue } from "../../utils/format";
import { renderPropertyValue, type PropertySpec } from "../../utils/semanticRender";
import type { EvidenceLink, JsonObject, TableRow, UiSection, UiWarning } from "../../types";
import { intentOf, SEVERITY, STEP_STATUS, type Intent } from "./intents";

export function Panel({ title, action, children, className, ariaLabel }: { title: string; action?: ReactNode; children: ReactNode; className?: string; ariaLabel?: string }) {
  return (
    <section className={classNames("panel", className)} aria-label={ariaLabel}>
      <header className="panel-header">
        <h2>{title}</h2>
        {action}
      </header>
      {children}
    </section>
  );
}

export function LoadingState({ label = "Loading workspace data..." }: { label?: string }) {
  return <div className="state-block loading-state">{label}</div>;
}

/**
 * The one place "there is nothing here" is rendered.
 *
 * Two treatments existed and both are kept, because they are not the same
 * thing visually and `.empty` is not a lesser version of `.empty-state-card` --
 * it is the terser one, and it is the app's most common, used at 42 sites
 * against the card's handful. Collapsing them would have been a design change
 * dressed as a cleanup.
 *
 * What was actually wrong is that only one of the two had a component, so only
 * one was countable or changeable in a single place. `inline` renders the other
 * one, byte for byte:
 *
 *   <div className="empty">…</div>   ->   <EmptyState inline>…</EmptyState>
 *
 * `audit_ui_states.py` counts the raw form that remains and ratchets it down.
 *
 * The card is the original's NonIdealState (GOAL_LOOK U10): centred in the
 * space it replaces, with a 48px muted icon over the title and one line.
 */
export function EmptyState({ title, description, action, inline, compact, as = "div", style, children }: {
  title?: string;
  description?: string;
  action?: ReactNode;
  inline?: boolean;
  compact?: boolean;
  /** The inline form's element. A `p` or `span` keeps the markup a screen already had. */
  as?: "div" | "p" | "span";
  /** The inline form's own spacing, for a line sitting in a toolbar or under a heading. */
  style?: CSSProperties;
  children?: ReactNode;
}) {
  if (inline) {
    const Tag = as;
    return <Tag className={compact ? "empty compact" : "empty"} style={style}>{children ?? description}</Tag>;
  }
  return (
    <div className="state-block empty-state-card">
      <Inbox size={48} strokeWidth={1.5} aria-hidden="true" />
      <strong>{title}</strong>
      {description ? <span>{description}</span> : null}
      {action ? <div className="button-row">{action}</div> : null}
    </div>
  );
}

/**
 * An id a URL named that this person cannot open (GOAL_FOUNDATIONS A6): named, never swapped for
 * the first item. A 403 reads as a 404, so the wording tells nobody what another project holds.
 */
/**
 * A muted line of help beside a control: what an upload accepts, what a formula field takes.
 * It is not an empty state, but it has always worn the same bare `.empty` look, so it renders
 * through EmptyState inline and stays countable and changeable in one place (GOAL_CONTINUOUS K2).
 */
export function Hint({ as = "p", style, children }: { as?: "div" | "p" | "span"; style?: CSSProperties; children?: ReactNode }) {
  return <EmptyState inline as={as} style={style}>{children}</EmptyState>;
}

export function UnknownResource({ noun, id, scope, action }: { noun: string; id: string; scope?: string; action?: ReactNode }) {
  return <EmptyState title={scope ? `${scope} has no ${noun} named "${id}"` : `No ${noun} named "${id}"`}
    description={scope ? "Choose one of those listed here." : "It does not exist, or it is in a project you cannot open."} action={action} />;
}

export function ErrorBanner({ message }: { message?: string }) {
  if (!message) return null;
  return <div className="state-block error-state">{message}</div>;
}

/**
 * A status tag. Its caller says what the word means (GOAL_LOOK U8, the plan's
 * A1): the colour comes from `intent`, never from the text, so OFFLINE cannot
 * read as success and "inactive" cannot read as a warning. Callers take the
 * intent from a vocabulary in ./intents, where unknown words are neutral.
 */
export function StatusBadge({ value, intent }: { value?: string | number | null; intent: Intent }) {
  return (
    <span className="badge" data-intent={intent}>
      {String(value ?? "unknown")}
    </span>
  );
}

export function WarningList({ warnings }: { warnings?: UiWarning[] }) {
  if (!warnings?.length) return null;
  return (
    <div className="warning-list">
      {warnings.map((warning) => (
        <article key={warning.id}>
          <StatusBadge value={warning.severity || "info"} intent={intentOf(SEVERITY, warning.severity || "info")} />
          <span>{warning.message}</span>
        </article>
      ))}
    </div>
  );
}

/**
 * The width a scroll area shows, kept current as it changes. A caption is as wide as its
 * table, and a table can be far wider than the pane it sits in, so a caption's words can
 * run past what its scroll area shows. `DataTable` and `DataGrid` hold them to this width.
 * A callback ref, because the area may mount only once there are rows. The area itself is
 * returned too, for a caller that scrolls it.
 */
export function useScrollAreaWidth(): [(area: HTMLDivElement | null) => void, number, HTMLDivElement | null] {
  const [area, setArea] = useState<HTMLDivElement | null>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    if (!area) return;
    const observer = new ResizeObserver(() => setWidth(area.clientWidth));
    observer.observe(area);
    return () => observer.disconnect();
  }, [area]);
  return [setArea, width, area];
}

/** A caption's words held to the scroll area's width, less the caption's padding. */
export function captionFit(areaWidth: number) {
  return areaWidth > 20 ? { maxWidth: areaWidth - 20 } : undefined;
}

export const TABLE_ROW_LIMIT = 40;

/**
 * The product's table: every column any row has, forty rows a page, and a
 * caption whenever it is showing fewer rows than it was given.
 *
 * It took an optional `specs` to draw cells by their declared ontology type, and
 * none of its seventy-four callers ever passed one -- so the typed rendering was
 * a capability described in the source that no screen had. N6 of
 * GOAL_HONEST_UI_2026-09-11 removed it rather than invent a caller. The three
 * screens that do draw typed values -- Object Explorer's own table, the decision
 * timeline and the map selection -- do it through `KeyValueGrid` or their own
 * cells, and keep doing so. The compiler is the guard: `specs=` on a DataTable
 * no longer type-checks.
 */
export function DataTable({ rows, empty = "No records" }: { rows?: TableRow[]; empty?: string }) {
  const safeRows = rows || [];
  const columns = useMemo(() => {
    // Every row, and every key. This read the first ten rows and took eight
    // keys from each, so a field that first appeared in row eleven had no
    // column -- and its value was then missing from every row, including the
    // ten that were sampled. That is the truncation that never looked like one:
    // forty complete-looking rows with three fields silently absent.
    const seen = new Set<string>();
    for (const row of safeRows) Object.keys(row || {}).forEach((key) => seen.add(key));
    return Array.from(seen);
  }, [safeRows]);
  // N5 of GOAL_HONEST_UI: the caption N3 added counted the rows past the fortieth
  // and nothing could show them. Clamped rather than reset when the rows change,
  // because several callers build `rows` afresh on every render -- the operations
  // feed does, and it polls -- and a reset there would throw a reader back to the
  // first page every few seconds.
  const [page, setPage] = useState(0);
  const [setArea, areaWidth] = useScrollAreaWidth();
  if (!safeRows.length) return <EmptyState inline>{empty}</EmptyState>;
  const pages = Math.ceil(safeRows.length / TABLE_ROW_LIMIT);
  const current = Math.min(page, pages - 1);
  const first = current * TABLE_ROW_LIMIT;
  const shown = safeRows.slice(first, first + TABLE_ROW_LIMIT);
  return (
    <>
      <div className="table-wrap" ref={setArea} tabIndex={0} role="region" aria-label="Scrollable data table">
        <table>
          {/* A limit a person can see is a limit; a limit a person cannot see is
              a wrong answer. This comes from the component rather than from each
              of the seventy-five call sites, because a convention seventy-five
              places have to remember is one that will be wrong in some of them
              and nobody will know which. */}
          {shown.length < safeRows.length ? (
            <caption className="table-truncated">
              {/* In a sticky span held to what the scroll area shows. The caption is as wide
                  as a table of at least 620px, so in the pipeline builder's Outputs pane its
                  words ran past the visible edge and scrolled away with the columns. */}
              <span style={captionFit(areaWidth)}>Showing {(first + 1).toLocaleString()}–{(first + shown.length).toLocaleString()} of {safeRows.length.toLocaleString()} rows</span>
            </caption>
          ) : null}
          <thead>
            <tr>{columns.map((column) => <th key={column}>{column}</th>)}</tr>
          </thead>
          <tbody>
            {shown.map((row, index) => (
              <tr key={first + index}>{columns.map((column) => {
                const text = formatValue(row[column]);
                return <td key={column} title={text}>{text}</td>;
              })}</tr>
            ))}
          </tbody>
        </table>
      </div>
      {/* Outside the table and its scroll region, so the controls stay in reach
          however tall the page of rows is, and the caption stays one sentence. */}
      {pages > 1 ? (
        <div className="table-pager">
          <button type="button" onClick={() => setPage(current - 1)} disabled={current === 0}>Previous rows</button>
          <button type="button" onClick={() => setPage(current + 1)} disabled={current >= pages - 1}>Next rows</button>
        </div>
      ) : null}
    </>
  );
}

/**
 * `specs` is optional so every existing caller keeps its current rendering.
 * When the ontology's declared types are supplied, values are drawn by type --
 * a geopoint as a location, a timestamp in the viewer's zone, a decimal with
 * its unit -- instead of being stringified.
 */
export function KeyValueGrid({ data, specs }: { data: JsonObject; specs?: Record<string, PropertySpec> }) {
  const entries = Object.entries(data || {});
  if (!entries.length) return <EmptyState inline>No details available.</EmptyState>;
  return (
    <dl className="kv-grid">
      {entries.map(([key, value]) => (
        <div key={key}>
          <dt>{key.replace(/_/g, " ")}</dt>
          <dd>{specs ? renderPropertyValue(value, specs[key]) : formatValue(value)}</dd>
        </div>
      ))}
    </dl>
  );
}

export function Metric({ label, value }: { label: ReactNode; value: unknown }) {
  return (
    <article className="metric-card">
      <strong>{formatValue(value)}</strong>
      <span>{label}</span>
    </article>
  );
}

export function SectionCards({ sections, onNavigate }: { sections?: UiSection[]; onNavigate?: (href: string) => void }) {
  if (!sections?.length) return <EmptyState title="No sections available" description="Run the sample workflow or refresh the workspace." />;
  return (
    <div className="section-card-grid">
      {sections.map((section) => (
        <article key={section.id} className="section-card">
          <header>
            <div>
              <strong>{section.title}</strong>
              {section.description ? <span>{section.description}</span> : null}
            </div>
            <StatusBadge value={section.status || "available"} intent={intentOf(STEP_STATUS, section.status || "available")} />
          </header>
          {section.metrics ? <KeyValueGrid data={section.metrics} /> : null}
          {section.href ? (
            <button onClick={() => onNavigate?.(section.href || "")}>Open evidence</button>
          ) : null}
        </article>
      ))}
    </div>
  );
}

export function EvidenceList({ links }: { links?: EvidenceLink[] }) {
  const safeLinks = (links || []).filter((link) => link.id);
  if (!safeLinks.length) return <EmptyState inline>No evidence links yet.</EmptyState>;
  return (
    <ol className="proof-trail evidence-list">
      {safeLinks.map((link) => (
        <li key={`${link.kind}-${link.id}`}>
          <span>{link.kind.replace(/_/g, " ")}</span>
          <a href={link.href}>{link.id}</a>
        </li>
      ))}
    </ol>
  );
}

export function RelationshipStrip({ rows, fallback }: { rows: TableRow[]; fallback: string }) {
  if (!rows.length) {
    return (
      <div className="relationship-strip">
        <span>{fallback}</span>
      </div>
    );
  }
  return (
    <div className="relationship-strip">
      {rows.map((row) => (
        <article key={asString(row.id)}>
          <span>{formatValue(row.source_object_type_id)}</span>
          <strong>{formatValue(row.display_name || row.id)}</strong>
          <span>{formatValue(row.target_object_type_id)}</span>
        </article>
      ))}
    </div>
  );
}

export function DeveloperEvidence({ title = "Developer evidence", children }: { title?: string; children: ReactNode }) {
  return (
    <details className="developer-evidence">
      <summary>{title}</summary>
      <div>{children}</div>
    </details>
  );
}

export function DebugJson({ title, value }: { title: string; value: unknown }) {
  if (!value) return null;
  return (
    <DeveloperEvidence title={title}>
      <pre>{JSON.stringify(value, null, 2)}</pre>
    </DeveloperEvidence>
  );
}
