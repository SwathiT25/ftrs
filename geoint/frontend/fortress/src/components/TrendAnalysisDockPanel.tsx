/**
 * Trend Analysis Dock Panel
 * Wraps the TrendAnalysisPanel for integration into the left sidebar
 */

import React, { useEffect, useRef } from "react";
import { useAppStore } from "@geoint/core";
import { clearMosaicTimeline } from "@geoint/plugins";
import type { MapController } from "@geoint/map";
import { TrendAnalysisPanel } from "./TrendAnalysis";
import { cn } from "@geoint/ui";

interface TrendAnalysisDockPanelProps {
  onResizeStart: (e: React.PointerEvent<HTMLDivElement>) => void;
  mapControllerRef: React.RefObject<MapController | null>;
}

export function TrendAnalysisDockPanel({ onResizeStart, mapControllerRef }: TrendAnalysisDockPanelProps) {
  const panelRef = useRef<HTMLDivElement>(null);

  // Opening the trend page starts from a clean map: no layer left over from another page (imagery frames, border overlays, review layers).
  // The trend page adds its own layers once a place is loaded and removes them again when it is closed.
  useEffect(() => {
    clearMosaicTimeline();                       // the imagery frames, their mask and the scrubber under the map
    const store = useAppStore.getState();
    for (const layer of [...store.layers]) store.removeLayer(layer.id);
  }, []);

  return (
    <div
      ref={panelRef}
      className="relative flex h-full w-full min-w-0 shrink-0 flex-col overflow-hidden bg-card md:w-[var(--trend-analysis-panel-width)] md:flex-none"
    >
      {/* Resize handle on the right edge */}
      <div
        onPointerDown={onResizeStart}
        className={cn(
          "absolute right-0 top-0 h-full w-1 cursor-col-resize",
          "hover:bg-primary transition-colors"
        )}
        title="Drag to resize"
      />
      
      {/* Content */}
      <div className="flex-1 overflow-hidden w-full h-full">
        <TrendAnalysisPanel mapControllerRef={mapControllerRef} />
      </div>
    </div>
  );
}
