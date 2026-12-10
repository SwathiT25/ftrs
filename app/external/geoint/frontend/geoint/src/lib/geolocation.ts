/**
 * Geolocation for the Field Collection and GPS Tracking tools, via the
 * browser's `navigator.geolocation`.
 */

/** Why a geolocation request failed, so callers can pick the right message. */
export class GeolocationError extends Error {
  constructor(
    message: string,
    /** The user (or OS) refused location access. */
    readonly permissionDenied: boolean,
    /** No geolocation source at all (no `navigator.geolocation`, unsupported). */
    readonly unavailable: boolean = false,
  ) {
    super(message);
    this.name = "GeolocationError";
  }
}

/**
 * A single position fix. Rejects with {@link GeolocationError} on failure.
 */
export async function getCurrentPosition(options?: PositionOptions): Promise<GeolocationPosition> {
  if (!("geolocation" in navigator)) {
    throw new GeolocationError("Geolocation unavailable", false, true);
  }
  return new Promise((resolve, reject) => {
    navigator.geolocation.getCurrentPosition(
      resolve,
      (err) => reject(new GeolocationError(err.message, err.code === err.PERMISSION_DENIED)),
      options,
    );
  });
}

/**
 * Continuously watch position. Fixes go to `onFix`; recoverable problems (denied
 * permission, transient signal loss) go to `onError`. Resolves to an unsubscribe
 * function; rejects with {@link GeolocationError} only when a watch can't start
 * at all (no geolocation source).
 */
export async function watchPosition(
  onFix: (pos: GeolocationPosition) => void,
  onError: (err: GeolocationError) => void,
  options?: PositionOptions,
): Promise<() => void> {
  if (!("geolocation" in navigator)) {
    throw new GeolocationError("Geolocation unavailable", false, true);
  }
  const id = navigator.geolocation.watchPosition(
    onFix,
    (err) => onError(new GeolocationError(err.message, err.code === err.PERMISSION_DENIED)),
    options,
  );
  return () => navigator.geolocation.clearWatch(id);
}
