import { lazy, Suspense, useEffect, useRef, type ComponentType, type KeyboardEvent } from "react";
import { X } from "lucide-react";
import { PALETTE_HOTKEY, QUICKSEARCH_HOTKEY } from "../../lib/hotkeys";
import { ScreenBoundary } from "../layout/ScreenBoundary";

/**
 * The walkthrough (GOAL_HOME H12): a dark panel between the sidebar and the app, opened from the
 * sidebar's foot and from Home's Get started. This frame is in the entry; its steps load when it
 * first opens and ask the server (`GET /ui-state/walkthrough`, H12a) each time it does. It asks
 * nothing on load, and holds no step id: what a step offers is the server's.
 *
 * From 1680px up it stands beside the app; below that it covers the app, which goes inert while it
 * is open, so Tab stays in what can be seen (decision EW). 1680 is measured: docked narrower, the
 * Workshop's canvas is no longer the widest pane (shell-widths.spec.ts). Escape or Close closes it and gives focus
 * back to what opened it, or to the row that opens it, or to the menu's toggle; never to the page.
 */
export const WALKTHROUGH_ID = "walkthrough";
// Kept beside styles.css's breakpoints for the panel, which meet with no width between them: docked
// from 1680, over the app from 1101, and a sheet over the bar below that.
export const WALKTHROUGH_DOCKED = "(min-width: 1680px)";
export const WALKTHROUGH_BESIDE_BAR = "(min-width: 1101px)";

type PanelProps = { onFollowed: () => void };

const WalkthroughPanel = lazy<ComponentType<PanelProps>>(() => import("./WalkthroughPanel").then(
  (module) => ({ default: module.WalkthroughPanel }),
  (error: unknown) => ({
    default: () => (
      <p className="shell-walkthrough-unloaded" role="alert">
        The walkthrough could not load ({error instanceof Error ? error.message : String(error)}). Reload the page to try again.
      </p>
    ),
  })));

const shown = (element: Element | null | undefined): element is HTMLElement =>
  element instanceof HTMLElement && element.isConnected && element.getClientRects().length > 0;
const firstShown = (selector: string) => Array.from(document.querySelectorAll<HTMLElement>(selector)).find(shown) ?? null;

export function Walkthrough({ docked, onClose }: { docked: boolean; onClose: (focusTo: HTMLElement | null) => void }) {
  const frame = useRef<HTMLElement>(null);
  // What opened it, read at the first render, before focus moves here. In Safari a clicked button
  // takes no focus, so the page itself is never kept as the opener.
  const opener = useRef(document.activeElement instanceof HTMLElement && document.activeElement !== document.body
    && document.activeElement !== document.documentElement ? document.activeElement : null);

  useEffect(() => { frame.current?.focus({ preventScroll: true }); }, []);

  function close() {
    const back = shown(opener.current) && !frame.current?.contains(opener.current) ? opener.current : null;
    onClose(back ?? firstShown(`[aria-controls="${WALKTHROUGH_ID}"]`) ?? firstShown(".sidebar-toggle"));
  }
  const closing = useRef(close);
  closing.current = close;

  // Over the app, a click on what it covers puts focus on the page, out of this frame: keys typed
  // then are stopped too, so the inert app's canvas reads none, and Escape still closes.
  useEffect(() => {
    if (docked) return undefined;
    const onKey = (event: globalThis.KeyboardEvent) => {
      const target = event.target;
      const stray = target === document.body || target === document.documentElement
        || (target instanceof Element && Boolean(target.closest("[inert]")));
      if (!stray || QUICKSEARCH_HOTKEY.matches(event) || PALETTE_HOTKEY.matches(event)) return;
      event.stopPropagation();
      if (event.key === "Escape" && !event.isComposing && event.keyCode !== 229) {
        event.preventDefault();
        closing.current();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [docked]);

  // A step's link moved the app. Where the panel covers the app it closes, and focus goes to the row
  // that opens it, or the menu's toggle: the opener may be on the page that is leaving (Home).
  function followed() {
    if (docked) return;
    onClose(firstShown(".shell-walkthrough-row") ?? firstShown(".sidebar-toggle"));
  }

  // Keys typed here stay here: a canvas behind would read Delete or Ctrl+V as its own. Quicksearch and
  // the palette are the shell's and pass. Escape closes. Keys from the confirm, portalled out of this
  // frame, are the dialog's.
  function onKeyDown(event: KeyboardEvent<HTMLElement>) {
    if (!(event.target instanceof Node) || !event.currentTarget.contains(event.target)) return;
    const native = event.nativeEvent;
    if (QUICKSEARCH_HOTKEY.matches(native) || PALETTE_HOTKEY.matches(native)) return;
    event.stopPropagation();
    if (event.key === "Escape" && !native.isComposing && native.keyCode !== 229) {
      event.preventDefault();
      close();
    }
  }

  return (
    <aside ref={frame} id={WALKTHROUGH_ID} className="shell-walkthrough nokey" aria-label="Walkthrough" tabIndex={-1} onKeyDown={onKeyDown}>
      <header className="shell-walkthrough-head">
        <span className="shell-walkthrough-eyebrow">Walkthrough</span>
        <button type="button" className="shell-walkthrough-close" aria-label="Close the walkthrough" onClick={close}><X size={16} aria-hidden="true" /></button>
      </header>
      {/* Outside every screen's boundary, so a bad answer here takes down only this. */}
      <ScreenBoundary screen="Walkthrough">
        <Suspense fallback={<p className="shell-walkthrough-loading">Loading walkthrough...</p>}>
          <WalkthroughPanel onFollowed={followed} />
        </Suspense>
      </ScreenBoundary>
    </aside>
  );
}
