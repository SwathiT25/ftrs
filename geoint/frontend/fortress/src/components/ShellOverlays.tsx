import type { ShellOverlayProps } from "@app/modules/types";
import { BeforeAfterCompareOverlay } from "./BeforeAfterCompareOverlay";
import { FortressDeepLinkLoader } from "./FortressDeepLinkLoader";
import { useEffect, useState } from "react";
import { ArrowLeft } from "lucide-react";
import { clearReturnPath, getReturnPath } from "@app/features/monitoring/review-link";
import { registerMap } from "../review/store";
import { NightMapTools } from "../nightlight/NightMapTools";
import { WeatherMapOverlay } from "../weather/WeatherMapOverlay";

/** Mounted once at the shell root: the alert-link loader, the review map hookup, the before/after slider and the way back to Administration. */
export default function ShellOverlays({ mapControllerRef, mapReadyGeneration }: ShellOverlayProps) {
  // The review loader needs the map even while the Review & edit panel is closed.
  useEffect(() => { registerMap(mapControllerRef); return () => registerMap(null); }, [mapControllerRef]);
  const [returnPath, setReturnPath] = useState<string | null>(null);
  useEffect(() => { setReturnPath(getReturnPath()); }, []);
  return (
    <>
      <FortressDeepLinkLoader mapControllerRef={mapControllerRef} mapReadyGeneration={mapReadyGeneration} />
      <BeforeAfterCompareOverlay mapControllerRef={mapControllerRef} />
      <NightMapTools mapControllerRef={mapControllerRef} />
      <WeatherMapOverlay mapControllerRef={mapControllerRef} />
      {returnPath && (
        <button
          type="button"
          className="fixed bottom-4 start-4 z-50 inline-flex items-center gap-2 rounded-md border bg-background/95 px-3 py-2 text-xs font-medium shadow-sm hover:bg-accent"
          onClick={() => { clearReturnPath(); window.location.assign(returnPath); }}
          title="Return to the Administration page you opened this review from"
        >
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />Back to Administration
        </button>
      )}
      <WeatherMapOverlay mapControllerRef={mapControllerRef} />
    </>
  );
}
