import { useEffect, useId, useRef, useState } from "react";
import { LogIn, User } from "lucide-react";
import { logout, type AuthSession } from "../../api/authApi";
import { PALETTE_HOTKEY, PIPELINE_HOTKEYS, QUICKSEARCH_HOTKEY, type HotkeyRow } from "../../lib/hotkeys";
import { Dialog } from "../layout/Dialog";
import { Menu } from "../layout/Menu";
import { Tooltip } from "../layout/Tooltip";

/**
 * The account (GOAL_HOME H10): a row at the sidebar's foot that opens a menu of who is signed
 * in, the keyboard shortcuts, the legacy shell (its one way in since H11), the API reference,
 * and the two sign-outs, which local mode has no session to end and says so. In the sidebar's rail
 * (GOAL_HOME H14) its row shows its name in a tooltip, shut while the menu is open.
 */
export function Account({ view, session, loading, error, onShortcuts, rail }: {
  view: string;
  rail: boolean;
  session: AuthSession | null;
  loading: boolean;
  error: string;
  onShortcuts: () => void;
}) {
  const reasonId = useId();
  const [failure, setFailure] = useState("");
  const alert = useRef<HTMLParagraphElement>(null);
  // Drawn under the row, which in the narrow menu is the scroll box's last: scrolled to, or
  // it would land out of sight while the menu closes.
  useEffect(() => {
    if (failure) alert.current?.scrollIntoView({ block: "nearest" });
  }, [failure]);
  if (loading) return <div className="shell-item auth-identity"><User size={16} aria-hidden="true" /><span className="shell-label">Checking session...</span></div>;
  if (error || !session?.authenticated) {
    return (
      <Tooltip content="Sign in" placement="right" off={!rail}>
        <a className="shell-item auth-identity" aria-label="Sign in" href={`/auth/login?next=${encodeURIComponent(window.location.pathname + window.location.search)}`}>
          <LogIn size={16} aria-hidden="true" /><span className="shell-label">Sign in</span>
        </a>
      </Tooltip>
    );
  }
  const local = session.auth_mode === "local";
  // A refused sign-out leaves the session live: say so and stay, rather than starting the
  // sign-in flow over a cookie that still works. Signing out of all sessions from a tab whose
  // own session had already ended finds none of the others, so that says so too.
  async function signOut(allSessions: boolean) {
    setFailure("");
    let ended: number | undefined;
    try {
      ({ ended } = await logout(allSessions));
    } catch (problem) {
      setFailure(`Sign out failed: ${problem instanceof Error ? problem.message : String(problem)}. You are still signed in.`);
      return;
    }
    if (allSessions && ended === 0) {
      setFailure("No session was ended: this tab's sign-in had already expired, so your other sessions could not be found. Sign in, then sign out of all sessions again.");
      return;
    }
    window.location.assign("/auth/login");
  }
  return (
    <>
      <Menu className="shell-item auth-identity" label="Account" triggerLabel="Account" tip={{ content: "Account", placement: "right", off: !rail }}
            trigger={<><User size={16} aria-hidden="true" /><span className="shell-label">Account</span></>}>
        <div className="account-who">
          <strong>{session.display_name}</strong>
          {session.email ? <span>{session.email}</span> : null}
          <small>Roles: {session.roles.length ? session.roles.join(", ") : "none"}</small>
        </div>
        <button type="button" onClick={onShortcuts}>Keyboard shortcuts</button>
        <a href={`/workspace/${view}?legacy=1`}>Open legacy shell</a>
        <a href="/docs" target="_blank" rel="noreferrer"><span>Documentation<small>API reference for this backend, in a new tab</small></span></a>
        <hr />
        <button type="button" disabled={local} aria-describedby={local ? reasonId : undefined} onClick={() => void signOut(false)}>Sign out</button>
        <button type="button" disabled={local} aria-describedby={local ? reasonId : undefined} onClick={() => void signOut(true)}>Sign out of all sessions</button>
        {local ? <p id={reasonId} className="account-note">Local mode signs every request in as {session.display_name}, so there is no session to end.</p> : null}
      </Menu>
      {failure ? <p ref={alert} className="account-failure" role="alert">{failure}</p> : null}
    </>
  );
}

/**
 * The keys something answers to, from the tables their listeners are driven by: Quicksearch's
 * and the palette's everywhere, and Pipeline Builder's on an open pipeline.
 */
export function KeyboardShortcuts({ onClose }: { onClose: () => void }) {
  const titleId = useId();
  return (
    <Dialog className="shortcuts-dialog" labelledBy={titleId} onClose={onClose}>
      <div className="shortcuts-dialog-head">
        <strong id={titleId}>Keyboard shortcuts</strong>
        <button type="button" onClick={onClose}>Close</button>
      </div>
      <p>Ctrl is Command on a Mac.</p>
      <Shortcuts caption="Everywhere" rows={[QUICKSEARCH_HOTKEY, PALETTE_HOTKEY]} />
      <Shortcuts caption="Pipeline Builder, on an open pipeline" rows={Object.values(PIPELINE_HOTKEYS)} />
    </Dialog>
  );
}

function Shortcuts({ caption, rows }: { caption: string; rows: HotkeyRow[] }) {
  return (
    <table>
      <caption>{caption}</caption>
      <thead><tr><th scope="col">Keys</th><th scope="col">Does</th></tr></thead>
      <tbody>{rows.map((row) => <tr key={row.keys}><td><kbd>{row.keys}</kbd></td><td>{row.label}</td></tr>)}</tbody>
    </table>
  );
}
