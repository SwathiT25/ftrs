import { useEffect, useRef, useState } from "react";
import { getFrameToken } from "@app/access/frame-session";

/**
 * The address an `<img>` may load. A normal session (cookie) loads the address itself. A framed GeoInt without cookies holds its session in a
 * header, which an `<img>` cannot send, so the picture is fetched with the header and shown from memory instead. `onFail` is called when it cannot be read.
 */
export function useSessionImage(url: string | null, onFail: () => void): string | null {
  const [src, setSrc] = useState<string | null>(null);
  const fail = useRef(onFail);
  fail.current = onFail;
  useEffect(() => {
    if (!url) { setSrc(null); return; }
    if (!getFrameToken()) { setSrc(url); return; }
    setSrc(null);
    let made: string | null = null;
    let cancelled = false;
    fetch(url)
      .then((response) => (response.ok ? response.blob() : Promise.reject(new Error(String(response.status)))))
      .then((blob) => { if (!cancelled) { made = URL.createObjectURL(blob); setSrc(made); } })
      .catch(() => { if (!cancelled) fail.current(); });
    return () => { cancelled = true; if (made) URL.revokeObjectURL(made); };
  }, [url]);
  return src;
}
