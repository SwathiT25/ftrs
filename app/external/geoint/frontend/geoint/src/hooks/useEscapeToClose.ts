import { useEffect, useRef } from "react";

/**
 * Adds the standard Escape-to-dismiss behavior to a non-modal workspace
 * surface. The callback is kept in a ref so opening/closing state changes do
 * not repeatedly attach a global listener, and a child control can still win
 * by preventing the event first.
 */
export function useEscapeToClose(onClose: () => void, enabled = true): void {
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    if (!enabled) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      event.preventDefault();
      onCloseRef.current();
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [enabled]);
}
