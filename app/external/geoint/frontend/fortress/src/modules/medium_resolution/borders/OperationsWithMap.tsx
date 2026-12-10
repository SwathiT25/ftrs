import { useEffect, useState } from "react";
import type maplibregl from "maplibre-gl";
import { getOperationGeometry, type Operation, type TargetCollection } from "../../../lib/borders";
import { targetsBounds } from "./useMapInstance";

/** Shows one operation's scan targets on a map (scanned vs not yet) and keeps them fresh while shown. */
export function useOperationTargets(map: maplibregl.Map | null): { targets: TargetCollection | null; active: Operation | null; show: (op: Operation | null) => void; error: string | null } {
  const [active, setActive] = useState<Operation | null>(null);
  const [targets, setTargets] = useState<TargetCollection | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [fitFor, setFitFor] = useState<string | null>(null);

  useEffect(() => {
    if (!active) { setTargets(null); return; }
    let live = true;
    const load = () => getOperationGeometry(active.operation_id).then((t) => { if (live) { setTargets(t); setError(null); } }, (e: unknown) => live && setError(e instanceof Error ? e.message : "Could not load the targets"));
    void load();
    const timer = window.setInterval(load, 30_000);
    return () => { live = false; window.clearInterval(timer); };
  }, [active?.operation_id, active?.targets_total]);   // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!map || !targets || !active || fitFor === active.operation_id) return;
    const b = targetsBounds(targets);
    if (b) { map.fitBounds(b, { padding: 60, maxZoom: 12, duration: 700 }); setFitFor(active.operation_id); }
  }, [map, targets, active, fitFor]);

  return { targets, active, error, show: (op) => { setFitFor(null); setActive(op); } };
}
