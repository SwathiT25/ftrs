import { useCallback, useEffect, useMemo, useRef, useState } from "react";

export type ReviewLockIdentity = {
  change_run_id?: string | null;
  file_id?: string | null;
  sample_id?: string | null;
  location_id?: number | null;
  before_date?: string | null;
  after_date?: string | null;
};

type LockState = "idle" | "acquiring" | "editing" | "readonly" | "unavailable" | "released";
type LockReply = { acquired?: boolean; success?: boolean; lock?: { username?: string; heartbeat_at?: string; same_account?: boolean } | null; detail?: unknown };

/** A server-backed exclusive edit lease. Expired leases can be claimed after five minutes without activity. */
export function useEditLock(identity: ReviewLockIdentity | null, admin = false) {
  const identityKey = identity ? JSON.stringify(identity) : "";
  const body = useMemo(() => identity ? { ...identity } : null, [identityKey]);
  const token = useMemo(() => {
    if (!identityKey) return "";
    return typeof crypto !== "undefined" && "randomUUID" in crypto
      ? crypto.randomUUID()
      : `lock_${Date.now()}_${Math.random().toString(36).slice(2)}_${Math.random().toString(36).slice(2)}`;
  }, [identityKey, admin]);
  const base = admin ? "/fortress/review/admin/edit-locks" : "/fortress/review/edit-locks";
  const [state, setState] = useState<LockState>(identityKey ? "acquiring" : "idle");
  const [verifiedIdentityKey, setVerifiedIdentityKey] = useState("");
  const [owner, setOwner] = useState<string | null>(null);
  const [ownerSameAccount, setOwnerSameAccount] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const live = useRef(false);
  const busy = useRef(false);
  const lastActivity = useRef(Date.now());
  const stateRef = useRef(state);
  const ownerSameAccountRef = useRef(ownerSameAccount);
  const identityKeyRef = useRef(identityKey);
  const current = useRef({ body, token, base });
  stateRef.current = state;
  ownerSameAccountRef.current = ownerSameAccount;
  identityKeyRef.current = identityKey;
  current.current = { body, token, base };

  const send = useCallback(async (action: "acquire" | "heartbeat" | "release", keepalive = false) => {
    const request = current.current;
    if (!request.body || !request.token) return null;
    const response = await fetch(`${request.base}/${action}`, {
      method: "POST", credentials: "same-origin", keepalive,
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ ...request.body, lock_token: request.token }),
    });
    const result = await response.json().catch(() => ({})) as LockReply;
    if (!response.ok && response.status !== 409 && response.status !== 423) {
      throw new Error(typeof result.detail === "string" ? result.detail : `Could not ${action} the editing lock (${response.status})`);
    }
    return { status: response.status, result };
  }, []);

  const acquire = useCallback(async () => {
    const expectedKey = identityKey;
    if (!current.current.body || identityKeyRef.current !== expectedKey || busy.current) return;
    busy.current = true;
    if (live.current) setState("acquiring");
    try {
      const response = await send("acquire");
      if (!live.current || identityKeyRef.current !== expectedKey || !response) return;
      setVerifiedIdentityKey(expectedKey);
      if (response.result.acquired) {
        setOwner(null); setOwnerSameAccount(false); setMessage(null); setState("editing");
        lastActivity.current = Date.now();
      } else {
        setOwner(response.result.lock?.username ?? "another reviewer");
        setOwnerSameAccount(Boolean(response.result.lock?.same_account));
        setMessage(null); setState("readonly");
      }
    } catch (error) {
      if (live.current) { setVerifiedIdentityKey(expectedKey); setMessage(error instanceof Error ? error.message : "The editing lock is unavailable."); setState("unavailable"); }
    } finally { busy.current = false; }
  }, [identityKey, send]);

  const release = useCallback(async () => {
    if (!current.current.body) return;
    try { await send("release"); } catch { /* The lease expires automatically if the connection is gone. */ }
    if (live.current) { setState("released"); setOwner(null); setOwnerSameAccount(false); }
  }, [send]);

  useEffect(() => {
    live.current = true;
    if (!body) { setVerifiedIdentityKey(""); setState("idle"); setOwner(null); setOwnerSameAccount(false); setMessage(null); return () => { live.current = false; }; }
    busy.current = false;
    setState("acquiring"); setOwner(null); setOwnerSameAccount(false); setMessage(null);
    void acquire();
    const effectRequest = { body, token, base };

    const markActive = () => {
      lastActivity.current = Date.now();
      if (live.current && document.visibilityState === "visible" && stateRef.current === "idle") void acquire();
    };
    const events: Array<keyof WindowEventMap> = ["pointerdown", "keydown", "wheel", "touchstart"];
    events.forEach((event) => window.addEventListener(event, markActive, { passive: true }));
    const timer = window.setInterval(async () => {
      if (!live.current || !current.current.body || busy.current) return;
      if (Date.now() - lastActivity.current >= 4 * 60_000) {
        if (stateRef.current === "editing") {
          try { await send("release"); } catch { /* The lease expires automatically if the connection is gone. */ }
          if (live.current) setState("idle");
        }
        return;
      }
      if (stateRef.current === "editing") {
        try {
          const response = await send("heartbeat");
          if (!response || !live.current) return;
          if (response.result.success) return;
          setOwner(response.result.lock?.username ?? "another reviewer"); setOwnerSameAccount(Boolean(response.result.lock?.same_account)); setState("readonly");
        } catch (error) { setMessage(error instanceof Error ? error.message : "The editing lock could not be renewed."); setState("unavailable"); }
      } else if (stateRef.current === "idle" || (stateRef.current === "readonly" && !ownerSameAccountRef.current)) void acquire();
    }, 30_000);
    // A beacon cannot carry the sign-in's CSRF header, so the server refused it (403); a keep-alive request is sent the normal way and survives the page closing.
    const releaseNow = () => {
      const request = effectRequest;
      if (request.body && request.token) {
        void fetch(`${request.base}/release`, { method: "POST", credentials: "same-origin", keepalive: true, headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ...request.body, lock_token: request.token }) }).catch(() => {});
      }
    };
    const onPageHide = () => releaseNow();
    window.addEventListener("pagehide", onPageHide);
    return () => {
      live.current = false;
      window.clearInterval(timer);
      events.forEach((event) => window.removeEventListener(event, markActive));
      window.removeEventListener("pagehide", onPageHide);
      releaseNow();
    };
    // Keep task identity as the effect key; lock polling reads current state through refs.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [identityKey, admin]);

  const currentState: LockState = !identityKey ? "idle" : verifiedIdentityKey === identityKey ? state : "acquiring";
  return {
    state: currentState,
    owner: verifiedIdentityKey === identityKey ? owner : null,
    ownerSameAccount: verifiedIdentityKey === identityKey && ownerSameAccount,
    message: verifiedIdentityKey === identityKey ? message : null,
    token,
    canEdit: currentState === "editing",
    release,
    retry: acquire,
  };
}
