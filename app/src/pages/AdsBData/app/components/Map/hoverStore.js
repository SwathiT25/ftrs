// "Is the pointer over an aircraft?" -- read only by the map's coordinate readout. A tiny
// external store so a hover re-renders that readout alone, not the whole map tree.
import { useSyncExternalStore } from 'react';

export function createHoverStore() {
  let value = false;
  const listeners = new Set();
  return {
    get: () => value,
    set(next) {
      if (next === value) return;
      value = next;
      listeners.forEach(fn => fn());
    },
    subscribe(fn) {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
  };
}

const NEVER = { get: () => false, subscribe: () => () => {} };

export function useHovering(store) {
  const s = store || NEVER;
  return useSyncExternalStore(s.subscribe, s.get, s.get);
}
