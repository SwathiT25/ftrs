import { createContext, useContext, type ReactNode } from "react";
import type { AuthenticatedSession } from "./types";

export interface SessionApi {
  session: AuthenticatedSession;
  /** True when the signed-in user holds `permission` (always true when the session grants everything via a wildcard role). */
  can: (permission: string) => boolean;
  /** Re-read the session manifest (after role/profile changes). */
  refresh: () => Promise<void>;
  /** Sign out and return to the login screen. */
  logout: () => Promise<void>;
}

const Ctx = createContext<SessionApi | null>(null);

export function SessionProvider({ value, children }: { value: SessionApi; children: ReactNode }) {
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

/** The signed-in session. Only valid under `<AccessGate>` when a module's access domain is active. */
export function useSession(): SessionApi {
  const v = useContext(Ctx);
  if (!v) throw new Error("useSession() must be used inside <AccessGate> with an authenticated session");
  return v;
}

/** The session when access control is active and the user is signed in; `null` in an open (no-login) deployment. */
export function useOptionalSession(): SessionApi | null {
  return useContext(Ctx);
}

/** `true` when there is no access control at all, or the user holds `permission`. */
export function useCan(permission: string): boolean {
  const v = useContext(Ctx);
  return v ? v.can(permission) : true;
}
