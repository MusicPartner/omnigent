import { type SyntheticEvent, useRef } from "react";

/**
 * Keeps a menu trigger's tooltip shut for the focus its closing menu hands back. The tooltip opens
 * on focus and would stay over the composer, after a slow close even once the person has moved on.
 */
export function useQuietFocusReturn() {
  const returning = useRef(false);
  return {
    /** Spread onto the tooltip's trigger element. */
    triggerProps: {
      onFocus: (event: SyntheticEvent) => {
        if (returning.current) event.preventDefault();
        returning.current = false;
      },
    },
    /** Call last in the menu's `onCloseAutoFocus`: a prevented one hands no focus back. */
    onCloseAutoFocus: (event: Event) => {
      returning.current = !event.defaultPrevented;
    },
  };
}
