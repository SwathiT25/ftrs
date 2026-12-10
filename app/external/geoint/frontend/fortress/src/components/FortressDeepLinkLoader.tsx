import type { MapController } from "@geoint/map";
import { useEffect, useRef } from "react";
import { openReview } from "../review/loader";
import type { ReviewKey } from "../review/types";

interface FortressDeepLinkLoaderProps {
  mapControllerRef: React.RefObject<MapController | null>;
  mapReadyGeneration: number;
}

/**
 * Opens the review that an alert link points at (``?changeRun=<id>``). The link is handed to the same viewer the assistant uses, which
 * loads the change and cloud from the database straight away and the pictures behind them.
 */
export function FortressDeepLinkLoader({ mapControllerRef, mapReadyGeneration }: FortressDeepLinkLoaderProps) {
  const processedRef = useRef<string | null>(null);
  const params = new URLSearchParams(typeof window === "undefined" ? "" : window.location.search);
  const changeRunId = (params.get("changeRun") ?? params.get("fortressRun"))?.trim() ?? "";
  const fileId = params.get("fileId")?.trim() ?? "";
  const analysisId = params.get("analysisId")?.trim() ?? "";
  const reviewKey: ReviewKey | null = changeRunId ? { kind: "run", changeRunId } : analysisId ? { kind: "analysis", analysisId } : fileId ? { kind: "output", fileId } : null;
  const token = reviewKey ? `${reviewKey.kind}:${JSON.stringify(reviewKey)}` : "";

  useEffect(() => {
    if (!reviewKey || !mapReadyGeneration || !mapControllerRef.current) return;
    if (processedRef.current === token) return;
    processedRef.current = token;
    void openReview(reviewKey, reviewKey.kind === "run" ? "alert" : reviewKey.kind === "analysis" ? "other" : "assistant");
  }, [mapControllerRef, mapReadyGeneration, reviewKey, token]);

  return null;
}
