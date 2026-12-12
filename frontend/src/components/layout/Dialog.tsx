import { useEffect, useRef, type ReactNode } from "react";
import { classNames } from "../../utils/format";

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), '
  + 'textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/**
 * Dialog (GOAL_FOUNDATIONS A7): a modal that holds focus while it is open, closes on
 * Escape and on its backdrop, and gives focus back to whatever opened it. Escape is
 * taken in the capture phase and goes no further, so it never also cancels something
 * behind the dialog, such as a drag on the canvas. The look is UI_CONFIG's light
 * dialog: white, radius 4, the overlay shadow, over the backdrop.
 *
 * The opener is read during the first render, before a child's autoFocus moves focus
 * into the dialog.
 */
export function Dialog({ label, labelledBy, onClose, escapeHandledByChild, className, backdropClassName, children }: {
  label?: string;
  labelledBy?: string;
  onClose: () => void;
  escapeHandledByChild?: boolean;
  className?: string;
  backdropClassName?: string;
  children: ReactNode;
}) {
  const panel = useRef<HTMLElement>(null);
  const opener = useRef(document.activeElement instanceof HTMLElement ? document.activeElement : null);
  // An opener inside a menu or popover leaves with it once focus moves here (GOAL_HOME H2): the
  // button that names it with aria-controls, read now while it still does, takes focus back.
  const trigger = useRef(triggerOf(opener.current));
  const close = useRef(onClose);
  close.current = onClose;
  const childEscape = useRef(escapeHandledByChild);
  childEscape.current = escapeHandledByChild;

  useEffect(() => {
    const node = panel.current;
    if (!node) return undefined;
    if (!node.contains(document.activeElement)) (node.querySelector<HTMLElement>(FOCUSABLE) ?? node).focus();
    // The page behind holds still while the dialog is open: a scroll past the end of a list in
    // it, or Space and PageDown, would otherwise move the page (GOAL_HOME H2).
    const root = document.documentElement;
    const overflow = root.style.overflow;
    root.style.overflow = "hidden";
    const onKey = (event: KeyboardEvent) => {
      // An Escape that ends an IME composition is the composition's, not the dialog's.
      if (event.isComposing || event.keyCode === 229) return;
      if (event.key === "Escape") {
        if (childEscape.current) return;
        event.preventDefault();
        event.stopPropagation();
        close.current();
        return;
      }
      if (event.key !== "Tab") return;
      const items = [...node.querySelectorAll<HTMLElement>(FOCUSABLE)].filter((item) => item.offsetParent !== null);
      if (!items.length) {
        event.preventDefault();
        node.focus();
        return;
      }
      const first = items[0];
      const last = items[items.length - 1];
      const inside = node.contains(document.activeElement);
      if (event.shiftKey && (!inside || document.activeElement === first)) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && (!inside || document.activeElement === last)) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", onKey, true);
    const returnTo = opener.current;
    const fallback = trigger.current;
    return () => {
      document.removeEventListener("keydown", onKey, true);
      root.style.overflow = overflow;
      if (returnTo?.isConnected) {
        returnTo.focus();
        // An opener a width or a move has since hidden takes no focus (GOAL_HOME H15): the trigger
        // does, unless something else has already given focus a place.
        const active = document.activeElement;
        if ((!active || active === document.body) && fallback?.isConnected) fallback.focus();
      } else if (fallback?.isConnected) fallback.focus();
    };
  }, []);

  return (
    <div className={classNames("dialog-backdrop", backdropClassName)} role="presentation" onMouseDown={() => close.current()}>
      {/* nokey: React Flow's opt-out, so a canvas behind takes no key pressed in the dialog. */}
      <section ref={panel} className={classNames("dialog", "nokey", className)} role="dialog" aria-modal="true"
               aria-label={labelledBy ? undefined : label} aria-labelledby={labelledBy} tabIndex={-1}
               onMouseDown={(event) => event.stopPropagation()}>
        {children}
      </section>
    </div>
  );
}

/** The button whose aria-controls names the menu or popover an element sits in, if any. */
function triggerOf(element: HTMLElement | null): HTMLElement | null {
  const host = element?.closest<HTMLElement>("[id]");
  return host ? document.querySelector<HTMLElement>(`[aria-controls="${CSS.escape(host.id)}"]`) : null;
}
