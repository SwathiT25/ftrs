/**
 * The login gate of a customer module's access domain. GeoInt core has no login: this component renders its children
 * untouched unless the loaded customer module has access mode `shadow`/`enforce`.
 *
 * Flow: discovery (`/sidecar/customer`) → session probe → [login | forced password change
 * | invite/reset link] → authenticated app inside a `SessionProvider`. The session's UI profile replaces the global
 * `admin-profile.json`, and a same-origin fetch guard adds the CSRF header and reports a lost session.
 */
import { sessionEndsOnLoad } from "./tab-session";
import { BrandLogo } from "../components/BrandLogo";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { setSessionAdminProfile } from "../lib/admin-profile";
import { useActiveCustomer } from "../modules/registry";
import type { LoginScreenProps } from "../modules/types";
import { getCustomerDiscovery } from "../modules/loader";
import { AccessApiError, accessApi, configureAccessApi, setCsrfToken, setUnauthenticatedHandler } from "./client";
import { setFrameToken, takeFrameBind } from "./frame-session";
import { installAuthFetch } from "./fetch-guard";
import {
  ChangePasswordForm,
  ErrorLine,
  ForgotPasswordForm,
  SetPasswordForm,
  AutoSso,
  NO_AUTO_SSO,
  ProductionNotice,
  SignInDidNotComplete,
  SignInForm,
  wantsLocalLogin,
} from "./screens";
import { followHostTheme } from "./host-theme";
import { SessionProvider, type SessionApi } from "./SessionContext";
import { StepUpHost } from "./StepUp";
import { S } from "./strings";
import { isFramed, parentOrigin, type AnonymousSession, type AuthenticatedSession, type CustomerPublicInfo, type LoginResponse } from "./types";

import { BootSplash } from "./BootSplash";
type View =
  | { kind: "login" }
  | { kind: "forgot" }
  | { kind: "token"; purpose: "invite" | "reset"; token: string }
  | { kind: "tokenDone" };

type Phase =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "open" }                                   // no access control: render the app untouched
  | { kind: "anonymous"; info: AnonymousSession; view: View; notice: string | null; mode: "shadow" | "enforce"; skipped: boolean; ssoFailed?: boolean }
  | { kind: "restricted"; session: AuthenticatedSession }
  | { kind: "ready"; session: AuthenticatedSession };

function readTokenFromUrl(): { purpose: "invite" | "reset"; token: string } | null {
  const q = new URLSearchParams(window.location.search);
  const token = q.get("access_token");
  const purpose = q.get("purpose");
  if (token && (purpose === "invite" || purpose === "reset")) return { purpose, token };
  return null;
}

function stripTokenFromUrl(): void {
  const url = new URL(window.location.href);
  url.searchParams.delete("access_token");
  url.searchParams.delete("purpose");
  window.history.replaceState(null, "", url.pathname + (url.search ? url.search : "") + url.hash);
}

/** SNSF sign-in hands a reason back in the address when it fails. */
function takeSsoMessage(): string | null {
  const url = new URL(window.location.href);
  const reason = url.searchParams.get("sso_error");
  if (!reason) return null;
  url.searchParams.delete("sso_error");
  window.history.replaceState(null, "", url.pathname + url.search + url.hash);
  return S.ssoErrors[reason] ?? S.ssoErrors.failed;
}

/** SNSF's page tells the embedded GeoInt which SNSF person is signed in there (?sso_as=<SNSF account id>); read it once and drop it. */
function takeSsoAs(): string | null {
  const url = new URL(window.location.href);
  const v = url.searchParams.get("sso_as");
  if (v === null) return null;
  url.searchParams.delete("sso_as");
  window.history.replaceState(null, "", url.pathname + url.search + url.hash);
  return /^\d{1,12}$/.test(v) ? v : null;
}

/** Coming back from SNSF counts as the start of this tab's sign-in (otherwise the first-load rule would sign the person straight out). */
/** A framed GeoInt without cookies: SNSF sent the person back with `#sso_cb=<code>~<state>`; finish it with the secret this tab kept. */
async function finishFramedSignIn(): Promise<void> {
  const m = /^#sso_cb=([A-Za-z0-9_-]{1,200})~([A-Za-z0-9_.-]{1,200})$/.exec(window.location.hash);
  if (!m) return;
  const bind = takeFrameBind();
  let target = "/#sso=1";
  try {
    if (!bind) throw new Error("no secret");
    const r = await accessApi.ssoComplete(m[1], m[2], bind);
    if (r.session_token) setFrameToken(r.session_token);
    else throw new Error("no session");
  } catch {
    target = "/?sso_error=failed";
  }
  window.history.replaceState(null, "", target);
}

function markSsoReturn(): void {
  if (window.location.hash !== "#sso=1") return;
  try { window.sessionStorage.setItem("geoint.tab-session", "1"); window.sessionStorage.removeItem("geoint.sso-auto-tries"); } catch { /* storage blocked */ }
  window.history.replaceState(null, "", window.location.pathname + window.location.search);
}

/** Production inside SNSF: the theme comes from SNSF, GeoInt's own switches are hidden. */
/** The SNSF that is showing GeoInt, when it is one of the trusted ones; else the main one. */
function hostOrigin(main: string | undefined, trusted: string[] | undefined): string {
  const p = parentOrigin();
  return p && (trusted ?? []).includes(p) ? p : (main ?? "");
}

function HostThemeSync({ origin }: { origin: string }) {
  useEffect(() => followHostTheme(origin), [origin]);
  return null;
}

function DefaultLoginScreen({ appName, logoUrl, children, title }: LoginScreenProps) {
  return (
    <div className="flex min-h-screen items-center justify-center bg-background p-4 text-foreground">
      <div className="w-full max-w-sm space-y-6 rounded-lg border border-border bg-card p-6 shadow-sm">
        <div className="flex flex-col items-center gap-3 text-center">
          {logoUrl ? <img src={logoUrl} alt="" className="h-12 w-auto" /> : <BrandLogo className="h-14 w-14" />}
          <h1 className="text-xl font-semibold">{title ?? appName}</h1>
        </div>
        {children}
      </div>
    </div>
  );
}

function profileFor(session: AuthenticatedSession) {
  return { enabled: session.ui.enabled, hiddenMenus: session.ui.hiddenMenus, layout: session.ui.layout, lock: true };
}

export function AccessGate({ children }: { children: ReactNode }) {
  const customer = useActiveCustomer();
  const [phase, setPhase] = useState<Phase>({ kind: "loading" });
  const infoRef = useRef<CustomerPublicInfo | null>(null);
  const [autoStopped, setAutoStopped] = useState(false);
  const stopAuto = useCallback(() => setAutoStopped(true), []);

  const toAnonymous = useCallback((info: AnonymousSession, notice: string | null = null, view?: View) => {
    setCsrfToken(null);
    setSessionAdminProfile(null);
    const token = readTokenFromUrl();
    const ssoFailure = takeSsoMessage();
    if (ssoFailure) notice = ssoFailure;
    setPhase({
      kind: "anonymous",
      info,
      notice,
      mode: info.mode === "shadow" ? "shadow" : "enforce",
      skipped: false,
      ssoFailed: Boolean(ssoFailure),
      view: view ?? (token ? { kind: "token", purpose: token.purpose, token: token.token } : { kind: "login" }),
    });
  }, []);

  const applySession = useCallback((session: AuthenticatedSession) => {
    setCsrfToken(session.csrf);
    if (session.restricted) {
      setPhase({ kind: "restricted", session });
      return;
    }
    setSessionAdminProfile(profileFor(session));
    setPhase({ kind: "ready", session });
  }, []);

  const refresh = useCallback(async () => {
    const s = await accessApi.session();
    if (s.authenticated) applySession(s);
    else toAnonymous(s, S.sessionEnded);
  }, [applySession, toAnonymous]);

  // ---- bootstrap
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const discovery = await getCustomerDiscovery();
        const info = discovery?.customer ?? null;
        infoRef.current = info;
        if (!info || info.access_mode === "off") {
          if (!cancelled) setPhase({ kind: "open" });
          return;
        }
        configureAccessApi({ prefix: `${info.api_prefix}/access` });
        installAuthFetch({
          refreshCsrf: async () => {
            try {
              const current = await accessApi.session();
              if (current.authenticated) { setCsrfToken(current.csrf); return true; }
            } catch { /* the next request will tell */ }
            return false;
          },
          onSessionLost: () => {
            // Ask first: a session that is still good (or a server that is only restarting) must not blank the page or lose what is typed.
            void accessApi.session().then((s) => (s.authenticated ? applySession(s) : toAnonymous(s, S.sessionEnded)))
              .catch((err) => setPhase((p) => (p.kind === "ready" || p.kind === "restricted" ? { kind: "error", message: err instanceof TypeError ? S.networkError : S.genericError } : p)));
          },
        });
        setUnauthenticatedHandler(() => {
          void accessApi.session().then((s) => (s.authenticated ? applySession(s) : toAnonymous(s, S.sessionEnded))).catch(() => undefined);
        });
        await finishFramedSignIn();
        markSsoReturn();
        const ssoAs = takeSsoAs();
        let s = await accessApi.session();
        if (cancelled) return;
        if (s.authenticated && s.sso?.enabled && s.sso.mode === "production" && ssoAs !== null && String(s.sso.snsfUserId ?? "") !== ssoAs) {
          // This browser holds a session of someone else (or a local account); the person signed in to SNSF is not that one.
          setCsrfToken(s.csrf);
          await accessApi.logout().catch(() => undefined);
          window.location.replace(accessApi.ssoStartUrl(parentOrigin() || undefined));
          return;
        }
        // With SNSF as the authority a refresh must not sign the person out (there is no sign-out button to get back in with).
        // Production: SNSF is the authority, so a refresh never signs the person out. Development: a refresh or a new tab asks to sign in again.
        const snsfProduction = s.sso?.enabled === true && s.sso.mode === "production";
        if (s.authenticated && !snsfProduction && sessionEndsOnLoad()) {
          // A refresh (or a fresh tab) ends the sign-in: sign out on the server too, then show the sign-in page.
          setCsrfToken(s.csrf);
          await accessApi.logout().catch(() => undefined);
          s = await accessApi.session();
          if (cancelled) return;
          if (s.authenticated) applySession(s); else toAnonymous(s, S.signedOutOnRefresh);
          return;
        }
        if (!s.authenticated) sessionEndsOnLoad();
        if (s.authenticated) applySession(s);
        else toAnonymous(s);
      } catch (err) {
        if (cancelled) return;
        // A deployment without the discovery route (older backend) is simply an open workstation.
        if (err instanceof AccessApiError && err.status === 404) setPhase({ kind: "open" });
        else setPhase({ kind: "error", message: err instanceof AccessApiError && err.code === "ip_not_allowed" ? S.ipNotAllowed : err instanceof TypeError ? S.networkError : S.genericError });
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [applySession, toAnonymous]);

  const sessionApi: SessionApi | null = useMemo(() => {
    if (phase.kind !== "ready") return null;
    const perms = new Set(phase.session.permissions);
    return {
      session: phase.session,
      can: (p: string) => perms.has(p),
      refresh,
      logout: async () => {
        try {
          await accessApi.logout();
        } finally {
          setSessionAdminProfile(null);
          setCsrfToken(null);
          setFrameToken(null);
          // Like a refresh: a full reload of the sign-in page, so nothing of the last session (map, layers, a result under review,
          // chat) stays in memory for the next person.
          try { window.sessionStorage.clear(); window.sessionStorage.setItem(NO_AUTO_SSO, "1"); } catch { /* storage may be blocked */ }
          if (window.location.pathname === "/" && !window.location.hash) window.location.reload();
          else window.location.replace("/");
        }
      },
    };
  }, [phase, refresh]);

  // ---- render
  if (phase.kind === "loading") {
    return <BootSplash text={isFramed() ? "SIGNING YOU IN…" : "LOADING…"} />;
  }
  if (phase.kind === "error") {
    return (
      <div className="flex min-h-screen items-center justify-center bg-background p-4">
        <div className="max-w-sm space-y-3 text-center">
          <ErrorLine message={phase.message} />
          <button className="text-sm text-primary underline-offset-4 hover:underline" onClick={() => window.location.reload()}>Retry</button>
        </div>
      </div>
    );
  }
  if (phase.kind === "open") return <>{children}</>;

  const info = infoRef.current;
  const appName = info?.branding?.app_name || info?.display_name || "GeoInt";
  const logoUrl = info?.branding?.logo ? `${info.api_prefix}/access/assets/${encodeURIComponent(info.branding.logo)}` : null;
  const Skin = customer?.LoginScreen ?? DefaultLoginScreen;
  const skin = (body: ReactNode, header?: Pick<LoginScreenProps, "eyebrow" | "title" | "subtitle">) => (
    <Skin appName={appName} logoUrl={logoUrl} {...header}>
      {body}
    </Skin>
  );
  // Production, GeoInt opened on its own (not inside SNSF): no login and no app here, only a note that it lives inside SNSF, and its health.
  const ssoNow = phase.kind === "anonymous" ? phase.info.sso : phase.kind === "ready" || phase.kind === "restricted" ? phase.session.sso : undefined;
  if (ssoNow?.enabled === true && ssoNow.mode === "production" && !isFramed() && !wantsLocalLogin()) {
    return skin(<ProductionNotice prefix={`${info?.api_prefix ?? ""}/access`} />, {
      eyebrow: "Production deployment",
      title: "Used inside SNSF",
      subtitle: "Open GeoInt from SNSF, under Satellite Imagery. There is nothing to sign in to on this page.",
    });
  }

  if (phase.kind === "ready" && sessionApi) {
    return (
      <SessionProvider value={sessionApi}>
        {phase.session.sso?.enabled === true && phase.session.sso.mode === "production" && isFramed() && (phase.session.sso.snsfOrigin || phase.session.sso.snsfOrigins?.length) ? (
          <HostThemeSync origin={hostOrigin(phase.session.sso.snsfOrigin, phase.session.sso.snsfOrigins)} />
        ) : null}
        <StepUpHost />
        {children}
      </SessionProvider>
    );
  }

  if (phase.kind === "restricted") {
    const { session } = phase;
    const min = session.passwordMinLength ?? 12;      // the server's own rule (the site may set it to 10)
    // Whatever step is required, there is always a way out (a stale or unwanted step must never trap the user).
    const signOut = (
      <div className="mt-4 text-center">
        <button type="button" className="text-sm text-muted-foreground underline-offset-4 hover:underline" onClick={() => void accessApi.logout().catch(() => undefined).finally(() => { try { window.sessionStorage.setItem(NO_AUTO_SSO, "1"); } catch { /* ignore */ } window.location.reload(); })}>
          Sign out
        </button>
      </div>
    );
    return skin(<><ChangePasswordForm minLength={min} forced onDone={() => void refresh()} />{signOut}</>);
  }

  // anonymous
  if (phase.kind === "anonymous") {
    if (phase.mode === "shadow" && phase.skipped) return <>{children}</>;
    const minLen = phase.info.passwordMinLength || 12;
    const setView = (view: View) => setPhase({ ...phase, view });
    const onLoggedIn = (r: LoginResponse) => {
      if (r.authenticated) applySession(r as unknown as AuthenticatedSession);
      else void refresh();
    };
    switch (phase.view.kind) {
      case "login": {
        const sso = phase.info.sso;
        // Production: there is no login page, ever. Inside SNSF the sign-in happens by itself; if it does not complete, say so (and why).
        if (sso?.enabled === true && sso.mode === "production" && !wantsLocalLogin()) {
          if (!phase.ssoFailed && !autoStopped) return <AutoSso onStop={stopAuto} />;
          return skin(<SignInDidNotComplete message={phase.ssoFailed ? phase.notice ?? undefined : undefined} />, { eyebrow: "SNSF sign-in", title: "Could not sign you in", subtitle: "Your access here is set by your GeoInt administrator." });
        }
        return skin(
          <SignInForm
            info={phase.info}
            notice={phase.notice}
            onLoggedIn={onLoggedIn}
            onForgot={() => setView({ kind: "forgot" })}
            onSkip={phase.mode === "shadow" ? () => setPhase({ ...phase, skipped: true }) : undefined}
          />,
        );
      }
      case "forgot":
        return skin(<ForgotPasswordForm onBack={() => setView({ kind: "login" })} />);
      case "token":
        return skin(
          <SetPasswordForm
            purpose={phase.view.purpose}
            token={phase.view.token}
            minLength={minLen}
            onDone={() => {
              stripTokenFromUrl();
              setPhase({ ...phase, notice: S.done, view: { kind: "login" } });
            }}
          />,
        );
      default:
        return skin(<p>{S.done}</p>);
    }
  }
  return <>{children}</>;
}
