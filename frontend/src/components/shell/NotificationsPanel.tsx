import { useEffect, useId, useRef, useState, type MouseEvent } from "react";
import { acknowledgeNotification, listNotifications, type InboxNotification, type InboxPage } from "../../api/inboxApi";
import { ErrorBanner, LoadingState } from "../data/DataDisplay";
import { noteAcknowledged, useInbox } from "../../lib/inbox";
import { hrefFor } from "../../utils/navigation";

/**
 * The Notifications popover's list (GOAL_HOME H8), loaded when the popover first opens: the newest
 * unacknowledged notifications, 20 at most, and how many there are, so "Showing 20 of 57" counts what
 * the row names. A subject the server links opens in this page; Acknowledge sends one request, marks
 * the notification acknowledged until the list asked again drops it, and tells every list on screen
 * to ask again, this one, Operations' inbox, and the row's count, even after the popover has closed;
 * one the server would refuse is disabled, and one line says why. View all opens Operations' inbox,
 * which lists every notification.
 */

const when = (seconds: number) => new Date(seconds * 1000);
const modified = (event: MouseEvent) => event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey;

/** What a failed request says: the status the server answered, or that none did. */
function failure(problem: unknown): string {
  const answered = /^(\d{3}) ([^:]*):/.exec(problem instanceof Error ? problem.message : String(problem));
  return answered ? `${answered[1]} ${answered[2]}`.trim() : "the backend could not be reached";
}

export function NotificationsPanel({ onGo, onSettled }: { onGo: (href: string) => void; onSettled: () => void }) {
  const reasonId = useId();
  const mounted = useRef(true);
  // One acknowledge at a time: a ref, since two presses in one render both see the same state.
  const inFlight = useRef(false);
  // Each ask's turn: an answer older than the last asked never replaces it.
  const turn = useRef(0);
  const settling = useRef(false);
  const { acknowledged } = useInbox();
  const [answer, setAnswer] = useState<{ page?: InboxPage; error?: string } | null>(null);
  const [pending, setPending] = useState("");
  const [sent, setSent] = useState<ReadonlySet<string>>(new Set());
  const [done, setDone] = useState("");
  const [refusal, setRefusal] = useState("");
  const all = hrefFor("ops", { tab: "inbox" });

  function ask() {
    const mine = ++turn.current;
    listNotifications().then(
      (page) => { if (mounted.current && mine === turn.current) setAnswer({ page }); },
      (problem) => { if (mounted.current && mine === turn.current) setAnswer({ error: failure(problem) }); });
  }
  // On each open, and whenever an acknowledge lands, here or in a popover closed since.
  useEffect(() => {
    mounted.current = true;
    ask();
  }, [acknowledged]);
  useEffect(() => () => { mounted.current = false; }, []);
  // The acknowledged notification's button has gone: focus that fell with it goes to the panel.
  useEffect(() => {
    if (!settling.current) return;
    settling.current = false;
    onSettled();
  }, [sent, onSettled]);

  function follow(event: MouseEvent<HTMLAnchorElement>, href: string) {
    if (modified(event)) return;
    event.preventDefault();
    onGo(href);
  }

  async function acknowledge(note: InboxNotification) {
    if (inFlight.current) return;
    inFlight.current = true;
    setPending(note.id);
    setRefusal("");
    try {
      await acknowledgeNotification(note.id);
    } catch (problem) {
      inFlight.current = false;
      if (mounted.current) {
        setRefusal(`Acknowledge failed: ${failure(problem)}. “${note.title}” is still unacknowledged.`);
        setPending("");
      }
      return;
    }
    inFlight.current = false;
    // Closed since it was pressed: nothing here asks again, so the row's count is asked for here.
    if (!mounted.current) {
      listNotifications().catch(() => undefined);
      noteAcknowledged();
      return;
    }
    settling.current = true;
    setPending("");
    setSent((before) => new Set(before).add(note.id));
    setDone(`“${note.title}” acknowledged.`);
    noteAcknowledged();
  }

  if (answer?.error) return <ErrorBanner message={`Notifications could not be loaded: ${answer.error}`} />;
  const page = answer?.page;
  if (!page) return <LoadingState label="Loading notifications..." />;
  const blocked = page.notifications.some((note) => !note.can_acknowledge && !sent.has(note.id));
  return (
    <>
      <p className="notifications-note" role="note" aria-live="polite">
        {!page.total ? "No unacknowledged notifications"
          : page.count < page.total
            ? <>Showing {page.count} of {page.total.toLocaleString()}, newest first</>
            : <>{page.total.toLocaleString()} unacknowledged, newest first</>}
      </p>
      {/* There before it says anything, so a screen reader announces what it comes to say. */}
      <p className="notifications-done" role="note" aria-live="polite">{done}</p>
      {refusal ? <p className="notifications-failure" role="alert">{refusal}</p> : null}
      {blocked ? <p id={reasonId} className="notifications-reason">You can read these notifications, but acknowledging one needs edit permission in its project.</p> : null}
      {page.notifications.length ? (
        <ul className="notifications-list">
          {page.notifications.map((note) => (
            <li key={note.id}>
              <div>
                {note.app_url
                  ? <a href={note.app_url} onClick={(event) => follow(event, note.app_url as string)}>{note.title}</a>
                  : <strong>{note.title}</strong>}
                {note.message ? <p>{note.message}</p> : null}
                <small>{note.severity} · <time dateTime={when(note.created_at).toISOString()}>{when(note.created_at).toLocaleString()}</time></small>
              </div>
              {sent.has(note.id) ? <span className="notifications-sent">Acknowledged</span> : (
                <button type="button" disabled={!note.can_acknowledge} aria-describedby={note.can_acknowledge ? undefined : reasonId}
                        aria-busy={pending === note.id || undefined} onClick={() => void acknowledge(note)}>Acknowledge</button>
              )}
            </li>
          ))}
        </ul>
      ) : null}
      <div className="notifications-foot"><a href={all} onClick={(event) => follow(event, all)}>View all notifications</a></div>
    </>
  );
}
