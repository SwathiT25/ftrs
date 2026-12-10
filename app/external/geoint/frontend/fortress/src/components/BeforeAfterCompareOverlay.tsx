import { useAppStore } from "@geoint/core";
import { CD_LAYER_DEFAULTS, compareOpacities } from "@app/lib/change-detection-layer-defaults";
import { DEFAULT_WORKSPACE, getWorkspaceMode } from "@app/lib/workspace-mode";
import { useActiveWorkspace } from "@app/modules/workspace";
import type { MapController } from "@geoint/map";
import { X } from "lucide-react";
import {
  type RefObject,
  useEffect,
  useState,
  useSyncExternalStore,
} from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";

export interface BeforeAfterCompare {
  beforeLayerId: string;
  afterLayerId: string;
  beforeLabel: string;
  afterLabel: string;
}

interface CompareState {
  compare: BeforeAfterCompare;
  value: number;
}

let snapshot: CompareState | null = null;
const listeners = new Set<() => void>();

function emit(): void {
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function getSnapshot(): CompareState | null {
  return snapshot;
}

/** Open the same before/after map scrubber used by the Assistant. */
export function openBeforeAfterCompare(compare: BeforeAfterCompare): void {
  snapshot = { compare, value: CD_LAYER_DEFAULTS.compareStart };
  const { before, after } = compareOpacities(CD_LAYER_DEFAULTS.compareStart);
  useAppStore.getState().updateLayer(compare.beforeLayerId, { opacity: before });
  useAppStore.getState().updateLayer(compare.afterLayerId, { opacity: after });
  emit();
}

export function closeBeforeAfterCompare(): void {
  if (snapshot === null) return;
  snapshot = null;
  emit();
}

function setCompareValue(value: number): void {
  if (!snapshot) return;
  snapshot = { ...snapshot, value };
  emit();
}

/**
 * Map-level compare control for non-chat entry points such as Fortress alert
 * links. It intentionally uses the exact same markup and range semantics as
 * AssistantPanel's “View before/after imagery” control.
 */
export function BeforeAfterCompareOverlay({
  mapControllerRef,
}: {
  mapControllerRef: RefObject<MapController | null>;
}) {
  const { t } = useTranslation();
  const ws = useActiveWorkspace();
  const state = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  const [container, setContainer] = useState<HTMLElement | null>(null);

  useEffect(() => {
    setContainer(mapControllerRef.current?.getMap()?.getContainer() ?? null);
  }, [mapControllerRef, ws.id, state?.compare.beforeLayerId, state?.compare.afterLayerId]);

  useEffect(() => {
    if (!state || ws.id !== DEFAULT_WORKSPACE) return;
    const unsubscribe = useAppStore.subscribe((current) => {
      if (getWorkspaceMode() !== DEFAULT_WORKSPACE) return;
      const beforePresent = current.layers.some((layer) => layer.id === state.compare.beforeLayerId);
      const afterPresent = current.layers.some((layer) => layer.id === state.compare.afterLayerId);
      if (!beforePresent || !afterPresent) closeBeforeAfterCompare();
    });
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") closeBeforeAfterCompare();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      unsubscribe();
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [state, ws.id]);

  if (!state || !container || ws.id !== DEFAULT_WORKSPACE) return null;

  const onChange = (value: number) => {
    setCompareValue(value);
    const { before, after } = compareOpacities(value);
    useAppStore.getState().updateLayer(state.compare.beforeLayerId, { opacity: before });
    useAppStore.getState().updateLayer(state.compare.afterLayerId, { opacity: after });
  };

  return createPortal(
    <div className="pointer-events-none absolute inset-x-0 bottom-4 z-30 flex justify-center px-4">
      <div className="pointer-events-auto flex w-full max-w-md items-center gap-2 rounded-full border bg-card/95 px-3 py-2 text-xs shadow-lg backdrop-blur">
        <span className="shrink-0 font-medium text-muted-foreground" title={state.compare.beforeLabel}>
          {state.compare.beforeLabel}
        </span>
        <input
          type="range"
          min={0}
          max={100}
          value={state.value}
          onChange={(event) => onChange(Number(event.target.value))}
          aria-label={t("assistant.compare.slider")}
          className="h-1.5 flex-1 accent-primary"
        />
        <span className="shrink-0 font-medium text-muted-foreground" title={state.compare.afterLabel}>
          {state.compare.afterLabel}
        </span>
        <button
          type="button"
          className="shrink-0 rounded p-1 text-muted-foreground hover:bg-accent hover:text-foreground"
          onClick={closeBeforeAfterCompare}
          title={t("assistant.compare.close")}
        >
          <X className="h-3.5 w-3.5" />
        </button>
      </div>
    </div>,
    container,
  );
}
