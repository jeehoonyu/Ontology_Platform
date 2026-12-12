import { useEffect, useRef } from "react";

/**
 * Every key the pipeline canvas answers to, in one table.
 *
 * `GOAL_GRAPH_2026-09-23.md`. A hotkey is a row: the keys a person presses, what it
 * does, the button that does the same thing, and the handler. The listener below is
 * driven by the table and nothing else, so a key cannot be wired without being
 * listed, and a row cannot be listed without being wired. X4 renders the same table
 * as the `View hotkeys` reference, so the help cannot disagree with the wiring.
 *
 * Every hotkey names a button. A keyboard-only control is a feature only a keyboard
 * has, and `audit_inert_controls` sees a button, not a key.
 *
 * The rows themselves live here, apart from their handlers (GOAL_HOME H10): Quicksearch's
 * Ctrl+J and the palette's Ctrl+K (H2), and Pipeline Builder's table, which the account's
 * Keyboard shortcuts lists without loading the pipeline's chunk. The screen joins each row to
 * its handler by id.
 */
export interface Hotkey {
  /** What a person presses, as the reference shows it: `Ctrl+A`, `Delete`. */
  keys: string;
  /** What it does, in the words its button uses. */
  label: string;
  /** The accessible name of the button that does the same thing. */
  button: string;
  matches: (event: KeyboardEvent) => boolean;
  run: () => void;
}

/** A row without its handler: what the shortcuts reference shows, and the listener matches. */
export type HotkeyRow = Omit<Hotkey, "run">;

/** Ctrl, or Command on a Mac, with one letter and nothing else held. */
export function ctrl(letter: string) {
  return (event: KeyboardEvent) =>
    (event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === letter;
}

/** Ctrl, or Command, with Shift and one letter. */
export function ctrlShift(letter: string) {
  return (event: KeyboardEvent) =>
    (event.ctrlKey || event.metaKey) && !event.altKey && event.shiftKey && event.key.toLowerCase() === letter;
}

/** A key pressed on its own. */
export function bare(key: string) {
  return (event: KeyboardEvent) => !event.ctrlKey && !event.metaKey && !event.altKey && event.key === key;
}

/**
 * Quicksearch, on every screen (App.tsx listens; GOAL_HOME H2). Shift is excluded: Ctrl+Shift+J
 * stays the browser's console. Its button is the sidebar's Search row.
 */
export const QUICKSEARCH_HOTKEY: HotkeyRow = { keys: "Ctrl+J", label: "Search", button: "Search", matches: ctrl("j") };

/**
 * The command palette, on every screen (App.tsx listens). Shift is not excluded, as it never was.
 * Since H2 the Search row opens Quicksearch; the button that finds a workspace by pointer is the
 * sidebar's Applications, the launcher (H6), which finds the same apps by the same rule.
 */
export const PALETTE_HOTKEY: HotkeyRow = {
  keys: "Ctrl+K", label: "Search workspaces", button: "Applications",
  matches: (event) => (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k",
};

/**
 * Every key the pipeline canvas answers to, in its order; Pipeline Builder joins each to its
 * handler. X4 of GOAL_GRAPH_2026-09-23.
 */
export const PIPELINE_HOTKEYS = {
  selectAll: { keys: "Ctrl+A", label: "Select all", button: "Select all", matches: ctrl("a") },
  selectParents: { keys: "Ctrl+E", label: "Select parents", button: "Select parents", matches: ctrl("e") },
  selectChildren: { keys: "Ctrl+D", label: "Select children", button: "Select children", matches: ctrl("d") },
  search: { keys: "Ctrl+F", label: "Search pipeline", button: "Search pipeline", matches: ctrl("f") },
  // Up Arrow is also how a keyboard drag moves a node up. While a drag is live the
  // hotkeys stand down, and a test proves the zoom stays put.
  fit: { keys: "Up Arrow", label: "Fit to view", button: "Fit to view", matches: bare("ArrowUp") },
  // With text selected on the page, Ctrl+C copies the text, as it always did.
  copy: { keys: "Ctrl+C", label: "Copy", button: "Copy",
          matches: (event: KeyboardEvent) => ctrl("c")(event) && !window.getSelection()?.toString() },
  paste: { keys: "Ctrl+V", label: "Paste", button: "Paste", matches: ctrl("v") },
  deleteSelected: { keys: "Delete", label: "Delete selected", button: "Delete selected", matches: bare("Delete") },
  hide: { keys: "Ctrl+H", label: "Hide selected", button: "Hide selected", matches: ctrl("h") },
  // Not the original's Ctrl+K: that is this product's command palette on every screen.
  showAll: { keys: "Ctrl+Shift+H", label: "Show all", button: "Show all", matches: ctrlShift("h") },
} satisfies Record<string, HotkeyRow>;

export type PipelineHotkeyId = keyof typeof PIPELINE_HOTKEYS;

/**
 * Whether a keydown belongs to the canvas: typed while nothing in particular had
 * focus, or inside the scope the screen marks. Anything typed into a field is the
 * field's, and a Ctrl+A in the Outputs pane selects that pane's text as it always did.
 */
export function inScope(event: KeyboardEvent, scope: string): boolean {
  const target = event.target as HTMLElement | null;
  if (!target || target.closest("input, textarea, select, [contenteditable='true']")) return false;
  return target === document.body || target === document.documentElement || Boolean(target.closest(scope));
}

/**
 * Listens for the table's keys while `active`, inside `scope`, and never while
 * `busy` says a drag is live. A keyboard drag moves with the arrow keys, and this
 * listener runs before the drag's own: measured, Up Arrow in a drag refitted the
 * canvas under it, because the listener was trusting the drag to have claimed the
 * key first.
 */
export function useHotkeys(table: Hotkey[], scope: string, active = true, busy: () => boolean = () => false) {
  const current = useRef(table);
  current.current = table;
  const isBusy = useRef(busy);
  isBusy.current = busy;
  useEffect(() => {
    if (!active) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.defaultPrevented || isBusy.current() || !inScope(event, scope)) return;
      const hotkey = current.current.find((row) => row.matches(event));
      if (!hotkey) return;
      event.preventDefault();
      hotkey.run();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [scope, active]);
}
