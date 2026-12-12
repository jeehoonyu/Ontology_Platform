import { useEffect, useId, useLayoutEffect, useRef, type FocusEvent } from "react";
import { placeOverlay } from "../layout/placement";

type Side = "top" | "bottom" | "left" | "right";
type Align = "start" | "end";

/**
 * A sidebar row's popover (GOAL_HOME H9's Status, and H8's Notifications): placed beside the row
 * from 1101 up and in the narrow menu below it, following the row while it moves, closed by a
 * move, a press outside, focus leaving or one Escape, which closes only it. The shell's own part,
 * for the shell's rows (decision AN), so it lives here and not among the primitives.
 */
export function useRowPopover(open: boolean, setOpen: (open: boolean) => void, view: string,
                              wide: [Side, Align], narrow: [Side, Align]) {
  const row = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const panelId = useId();

  // A move closes it, however it was made.
  useEffect(() => setOpen(false), [view, setOpen]);

  useLayoutEffect(() => {
    const anchor = row.current;
    const node = panel.current;
    if (!open || !anchor || !node) return undefined;
    let frame = 0;
    let placedFor = "";
    const boxOf = (rect: DOMRect) => `${rect.left} ${rect.top} ${rect.width} ${rect.height} ${window.innerWidth} ${window.innerHeight}`;
    const inside = (target: Node | null) => Boolean(target && (anchor.contains(target) || node.contains(target)));
    const close = () => {
      if (node.contains(document.activeElement)) anchor.focus({ preventScroll: true });
      setOpen(false);
    };
    const place = () => {
      const rect = anchor.getBoundingClientRect();
      placedFor = boxOf(rect);
      // Measuring lets the panel grow to its whole height, and a box that stops overflowing
      // forgets how far it was scrolled; the scroll is put back after (Menu does the same).
      const scrolled = node.scrollTop;
      node.style.maxHeight = "";
      const isWide = window.matchMedia("(min-width: 1101px)").matches;
      const spot = placeOverlay(rect, node, ...(isWide ? wide : narrow));
      // Out of sight, under the narrow menu folding or a scroll box, the panel would point at nothing.
      const hit = spot && document.elementsFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2)
        .find((each) => !node.contains(each));
      if (!spot || !hit || !anchor.contains(hit)) {
        close();
        return false;
      }
      node.style.top = `${spot.top}px`;
      node.style.left = `${spot.left}px`;
      if (!isWide) node.style.maxHeight = `${spot.room}px`;
      node.scrollTop = scrolled;
      return true;
    };
    if (!place()) return undefined;
    const follow = () => {
      if (boxOf(anchor.getBoundingClientRect()) !== placedFor && !place()) return;
      frame = requestAnimationFrame(follow);
    };
    frame = requestAnimationFrame(follow);
    // Escape closes the popover only, and before React sees it, so the narrow menu around the
    // row stays open: one Escape closes one thing.
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.isComposing || !inside(event.target as Node | null)) return;
      event.preventDefault();
      event.stopPropagation();
      setOpen(false);
      anchor.focus({ preventScroll: true });
    };
    const onPress = (event: PointerEvent) => {
      if (!inside(event.target as Node | null)) setOpen(false);
    };
    const resized = new ResizeObserver(() => place());
    resized.observe(node);
    window.addEventListener("keydown", onKey, true);
    document.addEventListener("pointerdown", onPress, true);
    return () => {
      cancelAnimationFrame(frame);
      resized.disconnect();
      window.removeEventListener("keydown", onKey, true);
      document.removeEventListener("pointerdown", onPress, true);
    };
    // The sides are constants at each call site.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  // Focus leaving for somewhere else closes it; focus going nowhere (a click on bare page is
  // the press handler's) keeps it.
  function leave(event: FocusEvent) {
    const next = event.relatedTarget as Node | null;
    if (next && !row.current?.contains(next) && !panel.current?.contains(next)) setOpen(false);
  }

  return { row, panel, panelId, leave };
}
