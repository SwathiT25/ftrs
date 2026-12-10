import { useSyncExternalStore } from "react";

/** True on a phone-width screen (below the ``md`` breakpoint, 768 px), live as the window changes: wide tables become cards there. */
export function useNarrow(query = "(max-width: 767px)"): boolean {
  return useSyncExternalStore(
    (notify) => { const m = window.matchMedia(query); m.addEventListener("change", notify); return () => m.removeEventListener("change", notify); },
    () => window.matchMedia(query).matches,
    () => false,
  );
}
