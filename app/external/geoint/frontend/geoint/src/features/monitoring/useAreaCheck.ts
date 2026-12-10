import { useEffect, useRef, useState } from "react";
import { checkPolygon, debouncer, type AreaFacts, type AreaLimits, type PolygonGeometry, shapeProblem } from "./areas";

export interface AreaCheck { loading: boolean; facts?: AreaFacts; limits?: AreaLimits; error?: string }

/** The live check of a shape while it is being drawn: asked 400 ms after the last change, and an answer to an older shape is ignored. */
export function useAreaCheck(polygon: PolygonGeometry | null): AreaCheck {
  const [state, setState] = useState<AreaCheck>({ loading: false });
  const sequence = useRef(0);
  const limits = useRef<AreaLimits | undefined>(undefined);
  useEffect(() => {
    if (!polygon) { sequence.current += 1; setState({ loading: false }); return; }
    const mine = ++sequence.current;
    setState((c) => ({ ...c, loading: true, error: undefined }));
    const wait = debouncer(() => {
      checkPolygon(polygon).then(
        (r) => { if (sequence.current === mine) { limits.current = r.limits; setState({ loading: false, facts: r.facts, limits: r.limits }); } },
        (e) => { if (sequence.current === mine) setState({ loading: false, error: shapeProblem(e), limits: limits.current }); },
      );
    }, 400);
    wait.call();
    return () => wait.cancel();
  }, [polygon]);
  return state;
}
