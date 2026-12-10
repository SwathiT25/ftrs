/**
 * Shared context for the Add Data dialog: cross-cutting services the dialog
 * shell exposes to every per-source subcomponent (the store layer list, the
 * map controller, submit-in-progress state, and close handling).
 */

import type { GeoIntLayer } from "@geoint/core";
import type { MapController } from "@geoint/map";
import { createContext, useContext, type RefObject } from "react";

export interface AddDataShellContextValue {
  mapControllerRef: RefObject<MapController | null>;
  addLayer: (layer: GeoIntLayer, beforeLayerId?: string | null) => void;
  existingLayers: GeoIntLayer[];
  isSubmitting: boolean;
  setIsSubmitting: (value: boolean) => void;
  /** Close the dialog. */
  closeDialog: () => void;
}

const AddDataShellContext = createContext<AddDataShellContextValue | null>(null);

export const AddDataShellProvider = AddDataShellContext.Provider;

export function useAddDataShell(): AddDataShellContextValue {
  const value = useContext(AddDataShellContext);
  if (!value) {
    throw new Error("useAddDataShell must be used within an AddDataDialog.");
  }
  return value;
}
