import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";
import { passwordProblem, passwordRuleText } from "./password-rules";
import { Button, Input, Label } from "@geoint/ui";
import { AccessApiError, accessApi } from "./client";
import { S } from "./strings";
import { isFramed, parentOrigin, type AnonymousSession } from "./types";

import { BootSplash } from "./BootSplash";
/** Human-readable text for an API failure on an auth screen. */
export function describeAuthError(err: unknown): string {
  if (err instanceof AccessApiError) {
    if (err.code === "invalid_credentials") {
      // The same code is used for a wrong login, a wrong current password, a bad or expired link and a wrong or timed-out code: say which.
      const m = (err.message || "").trim();
      if (!m || /invalid username or password/i.test(m)) return S.invalidCredentials;
      if (/code/i.test(m)) return "That code is wrong or has timed out. Use the newest code, or go back and sign in again.";
      if (/link/i.test(m)) return "This link is no longer valid: it has expired or was already used. Ask your administrator for a new one.";
      if (/current password/i.test(m)) return "Your current password is not correct.";
      return m.charAt(0).toUpperCase() + m.slice(1) + (/[.!?]$/.test(m) ? "" : ".");
    }
    if (err.code === "too_many_attempts") return S.tooManyAttempts(Math.max(1, Math.ceil((err.retryAfterSeconds ?? 60) / 60)));
    if (err.code === "ip_not_allowed") return S.ipNotAllowed;
    if (err.status === 422 && err.message) return err.message;
    if (err.message && err.status < 500 && err.code !== `http_${err.status}`) return err.message;
    return S.genericError;
  }
  if (err instanceof TypeError) return S.networkError;
  return S.genericError;
}

export function ErrorLine({ message }: { message: string | null }) {
  if (!message) return null;
  return (
    <p role="alert" className="rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
      {message}
    </p>
  );
}

function Field({ label, children, hint, error }: { label: string; children: (id: string) => ReactNode; hint?: string; error?: string | null }) {
  const id = useId();
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id}>{label}</Label>
      {children(id)}
      {error ? <p role="alert" className="text-xs text-destructive">{error}</p> : hint ? <p className="text-xs text-muted-foreground">{hint}</p> : null}
    </div>
  );
}

function useAutoFocus<T extends HTMLElement>() {
  const ref = useRef<T | null>(null);
  useEffect(() => {
    ref.current?.focus();
  }, []);
  return ref;
}

// ---------------------------------------------------------------------------------------------- sign in
/** Set on sign-out so the production login page does not immediately send the person back through SNSF. */
export const NO_AUTO_SSO = "geoint.no-auto-sso";
const AUTO_SSO_TRIES = "geoint.sso-auto-tries";

const OPERATOR = "geoint.operator";

/** ?local=1: an operator asks for the GeoInt account form (break-glass). Remembered for the tab so moving around keeps working. */
export function wantsLocalLogin(): boolean {
  try {
    if (new URLSearchParams(window.location.search).get("local") === "1") { window.sessionStorage.setItem(OPERATOR, "1"); return true; }
    return window.sessionStorage.getItem(OPERATOR) === "1";
  } catch {
    return new URLSearchParams(window.location.search).get("local") === "1";
  }
}

type Probe = "checking" | "ok" | "down";

function useProbe(url: string): Probe {
  const [state, setState] = useState<Probe>("checking");
  useEffect(() => {
    let alive = true;
    const run = () => fetch(url, { cache: "no-store" }).then((r) => alive && setState(r.ok ? "ok" : "down")).catch(() => alive && setState("down"));
    void run();
    const id = window.setInterval(run, 15_000);
    return () => { alive = false; window.clearInterval(id); };
  }, [url]);
  return state;
}

const dot = (s: Probe) => (s === "ok" ? "bg-emerald-500" : s === "down" ? "bg-red-500" : "bg-amber-400");
const word = (s: Probe) => (s === "ok" ? "running" : s === "down" ? "not responding" : "checking…");

/**
 * Body of the production page shown when GeoInt is opened on its own: only that the service is healthy (no link to SNSF).
 * It sits inside the same themed panel (and logo) as the sign-in page.
 */
export function ProductionNotice({ prefix }: { prefix: string }) {
  const web = useProbe("/healthz");
  const app = useProbe(`${prefix}/session`);
  const healthy = web === "ok" && app === "ok";
  return (
    <div className="space-y-5">
      <div className="rounded-xl border border-white/10 bg-white/[0.04] p-4" role="group" aria-label="Service health">
        <div className="mb-3 flex items-center justify-between">
          <span className="text-[10px] font-semibold uppercase tracking-[0.2em] text-slate-400">Service health</span>
          <span className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wider ${healthy ? "bg-emerald-400/15 text-emerald-300" : web === "down" || app === "down" ? "bg-red-400/15 text-red-300" : "bg-amber-400/15 text-amber-200"}`}>
            {healthy ? "All systems running" : web === "down" || app === "down" ? "Problem detected" : "Checking"}
          </span>
        </div>
        <ul className="space-y-2 text-sm text-slate-300">
          <li className="flex items-center gap-2"><span className={`h-2 w-2 rounded-full ${dot(web)}`} aria-hidden="true" />Web server <span className="ml-auto text-slate-400">{word(web)}</span></li>
          <li className="flex items-center gap-2"><span className={`h-2 w-2 rounded-full ${dot(app)}`} aria-hidden="true" />Application <span className="ml-auto text-slate-400">{word(app)}</span></li>
        </ul>
      </div>
    </div>
  );
}

/** Inside SNSF, production: the automatic sign-in through SNSF did not complete. Not a login page: there is nothing to type. */
export function SignInDidNotComplete({ message }: { message?: string }) {
  return (
    <div className="space-y-4">
      <p role="status" className="text-sm text-slate-300">{message || "Signing in through SNSF did not complete."}</p>
      <button type="button" className="flex h-10 w-full items-center justify-center rounded-md bg-cyan-400 text-sm font-medium text-slate-950 hover:bg-cyan-300" onClick={() => {
        try { window.sessionStorage.removeItem(AUTO_SSO_TRIES); } catch { /* ignore */ }
        window.location.reload();
      }}>Try again</button>
      <p className="text-xs text-slate-500">If it keeps happening, sign in to SNSF again and reopen Satellite Imagery.</p>
    </div>
  );
}

/**
 * Production: the person never sees a login page. Whenever GeoInt has no session it goes to SNSF by itself (inside SNSF that is instant,
 * they are already signed in there) and shows only a plain "Signing you in…" while it does. It stops (and the page offers a button
 * instead) after a deliberate sign-out in a directly opened GeoInt, or when it would otherwise loop (more than 3 tries in a minute).
 */
export function AutoSso({ onStop }: { onStop: () => void }) {
  useEffect(() => {
    let held = false;
    try { held = window.sessionStorage.getItem(NO_AUTO_SSO) === "1"; } catch { /* storage blocked */ }
    if (held) { onStop(); return; }
    let tries: number[] = [];
    try { tries = (JSON.parse(window.sessionStorage.getItem(AUTO_SSO_TRIES) ?? "[]") as number[]).filter((t) => Date.now() - t < 60_000); } catch { /* ignore */ }
    if (tries.length >= 3) { onStop(); return; }
    try { window.sessionStorage.setItem(AUTO_SSO_TRIES, JSON.stringify([...tries, Date.now()])); } catch { /* ignore */ }
    window.location.replace(accessApi.ssoStartUrl(parentOrigin() || undefined));          // framed by a trusted SNSF: sign in there
  }, [onStop]);
  return <BootSplash text="SIGNING YOU IN…" />;
}

export function SignInForm(props: {
  info: AnonymousSession;
  initialEmail?: string;
  notice?: string | null;
  onLoggedIn: (r: Awaited<ReturnType<typeof accessApi.login>>) => void;
  onForgot: () => void;
  onSkip?: () => void;
}) {
  const [email, setEmail] = useState(props.initialEmail ?? "");
  const [password, setPassword] = useState("");
  const sso = props.info.sso;
  // Development: the login page asks for the SNSF username and password. Production: nobody types a password here (see AutoSso).
  const snsfAvailable = sso?.enabled === true && sso.mode === "development";
  const [useSnsf, setUseSnsf] = useState(snsfAvailable);
  const [reveal, setReveal] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const first = useAutoFocus<HTMLInputElement>();
  const production = sso?.enabled === true && sso.mode === "production";
  // In production the GeoInt username/password form is not offered at all; an operator can still reach it with ?local=1 (break-glass).
  const [local] = useState(wantsLocalLogin);
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const r = snsfAvailable && useSnsf ? await accessApi.ssoLogin(email.trim(), password) : await accessApi.login(email.trim(), password);
      props.onLoggedIn(r);
    } catch (err) {
      setError(describeAuthError(err));
      setPassword("");
    } finally {
      setBusy(false);
    }
  }

  if (production && !local) {
    return (
      <div className="space-y-4">
        {props.notice ? <p role="status" className="rounded-md border border-border bg-muted px-3 py-2 text-sm">{props.notice}</p> : null}
        {!props.notice ? <p role="status" className="rounded-md border border-border bg-muted px-3 py-2 text-sm">We could not sign you in automatically. Use the button below.</p> : null}
        <Button type="button" className="w-full" onClick={() => { try { window.sessionStorage.removeItem(NO_AUTO_SSO); } catch { /* ignore */ } window.location.assign(accessApi.ssoStartUrl()); }}>
          Sign in with SNSF
        </Button>
        <p className="text-center text-xs text-muted-foreground">You sign in once, in SNSF. Your access here is set by your GeoInt administrator.</p>
      </div>
    );
  }

  return (
    <form onSubmit={submit} className="space-y-4" noValidate>
      {props.notice ? <p role="status" className="rounded-md border border-border bg-muted px-3 py-2 text-sm">{props.notice}</p> : null}
      <ErrorLine message={error} />
      {snsfAvailable ? (
        <div role="group" aria-label="Account type" className="grid grid-cols-2 gap-1 rounded-md border border-border p-1 text-sm">
          <button type="button" aria-pressed={useSnsf} onClick={() => { setUseSnsf(true); setError(null); }} className={`rounded px-3 py-1.5 ${useSnsf ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground"}`}>SNSF account</button>
          <button type="button" aria-pressed={!useSnsf} onClick={() => { setUseSnsf(false); setError(null); }} className={`rounded px-3 py-1.5 ${!useSnsf ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground"}`}>GeoInt account</button>
        </div>
      ) : null}
      <Field label={S.email}>
        {(id) => (
          <Input id={id} ref={first} type="text" autoComplete="username" autoCapitalize="none" spellCheck={false} required value={email} onChange={(e) => setEmail(e.target.value)} />
        )}
      </Field>
      <Field label={S.password}>
        {(id) => (
          <div className="relative">
            <Input id={id} type={reveal ? "text" : "password"} autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} className="pr-16" />
            <button type="button" className="absolute inset-y-0 right-2 my-auto h-7 rounded px-2 text-xs text-muted-foreground hover:text-foreground" onClick={() => setReveal((v) => !v)} aria-pressed={reveal} aria-label={reveal ? "Hide password" : "Show password"}>
              {reveal ? "Hide" : "Show"}
            </button>
          </div>
        )}
      </Field>
      <Button type="submit" className="w-full" disabled={busy || !email || !password}>
        {busy ? S.signingIn : S.signIn}
      </Button>
      <div className="flex flex-col items-center gap-2 text-sm">
        {props.info.selfServiceReset ? (
          <button type="button" className="text-primary underline-offset-4 hover:underline" onClick={props.onForgot}>
            {S.forgot}
          </button>
        ) : (
          <p className="text-center text-xs text-muted-foreground">Forgot your password? Ask your administrator for a new link.</p>
        )}
        {props.onSkip ? (
          <>
            <p className="text-center text-xs text-muted-foreground">{S.shadowNotice}</p>
            <Button type="button" variant="outline" size="sm" onClick={props.onSkip}>
              {S.continueWithout}
            </Button>
          </>
        ) : null}
      </div>
    </form>
  );
}

// ---------------------------------------------------------------------------------------------- password forms
/** What is wrong with the two password boxes right now (nothing is reported for a box that is still empty). */
export function passwordPairProblem(password: string, confirm: string, minLength: number): { password: string | null; confirm: string | null; any: boolean } {
  const short = password !== "" ? passwordProblem(password, minLength) : null;
  const differ = confirm !== "" && confirm !== password ? S.passwordsDoNotMatch : null;
  return { password: short, confirm: differ, any: Boolean(short || differ || password === "" || confirm === "") };
}

function PasswordPair(props: {
  minLength: number;
  password: string;
  confirm: string;
  setPassword: (v: string) => void;
  setConfirm: (v: string) => void;
  label?: string;
}) {
  const ref = useAutoFocus<HTMLInputElement>();
  const problem = passwordPairProblem(props.password, props.confirm, props.minLength);   // shown while typing, not only after Save
  return (
    <>
      <Field label={props.label ?? S.newPassword} hint={`${passwordRuleText(props.minLength)} (${props.password.length} so far)`} error={problem.password}>
        {(id) => <Input id={id} ref={ref} type="password" autoComplete="new-password" required aria-invalid={problem.password ? true : undefined} value={props.password} onChange={(e) => props.setPassword(e.target.value)} />}
      </Field>
      <Field label={S.confirmPassword} error={problem.confirm}>
        {(id) => <Input id={id} type="password" autoComplete="new-password" required aria-invalid={problem.confirm ? true : undefined} value={props.confirm} onChange={(e) => props.setConfirm(e.target.value)} />}
      </Field>
    </>
  );
}

export function SetPasswordForm(props: { purpose: "invite" | "reset"; token: string; minLength: number; onDone: (email: string) => void }) {
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    if (password !== confirm) return setError(S.passwordsDoNotMatch);
    const rule = passwordProblem(password, props.minLength);
    if (rule) return setError(rule);
    setBusy(true);
    setError(null);
    try {
      const r = props.purpose === "invite" ? await accessApi.acceptInvite(props.token, password) : await accessApi.confirmReset(props.token, password);
      props.onDone(r.email);
    } catch (err) {
      setError(describeAuthError(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="space-y-4" noValidate>
      <h2 className="text-lg font-semibold">{props.purpose === "invite" ? S.setPasswordTitle : S.resetTitle}</h2>
      {props.purpose === "invite" ? <p className="text-sm text-muted-foreground">{S.setPasswordInvite}</p> : null}
      <ErrorLine message={error} />
      <PasswordPair minLength={props.minLength} password={password} confirm={confirm} setPassword={setPassword} setConfirm={setConfirm} />
      <Button type="submit" className="w-full" disabled={busy || passwordPairProblem(password, confirm, props.minLength).any}>{S.save}</Button>
    </form>
  );
}

export function ChangePasswordForm(props: { minLength: number; forced?: boolean; onDone: () => void; onCancel?: () => void }) {
  const [current, setCurrent] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const currentRef = useAutoFocus<HTMLInputElement>();

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    if (password !== confirm) return setError(S.passwordsDoNotMatch);
    setBusy(true);
    setError(null);
    try {
      await accessApi.changePassword(current, password);
      props.onDone();
    } catch (err) {
      setError(describeAuthError(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="space-y-4" noValidate>
      <h2 className="text-lg font-semibold">{S.changePasswordTitle}</h2>
      {props.forced ? <p className="text-sm text-muted-foreground">{S.changePasswordRequired}</p> : null}
      <ErrorLine message={error} />
      <Field label={S.currentPassword}>
        {(id) => <Input id={id} ref={currentRef} type="password" autoComplete="current-password" required value={current} onChange={(e) => setCurrent(e.target.value)} />}
      </Field>
      <PasswordPair minLength={props.minLength} password={password} confirm={confirm} setPassword={setPassword} setConfirm={setConfirm} />
      {password !== "" && password === current ? <p role="alert" className="text-xs text-destructive">The new password must differ from the current one.</p> : null}
      <div className="flex gap-2">
        <Button type="submit" className="flex-1" disabled={busy || !current || passwordPairProblem(password, confirm, props.minLength).any || password === current}>{S.save}</Button>
        {props.onCancel ? <Button type="button" variant="outline" onClick={props.onCancel}>{S.cancel}</Button> : null}
      </div>
    </form>
  );
}

export function ForgotPasswordForm(props: { onBack: () => void }) {
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ref = useAutoFocus<HTMLInputElement>();

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await accessApi.requestReset(email.trim());
      setSent(true);
    } catch (err) {
      setError(describeAuthError(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="space-y-4" noValidate>
      <h2 className="text-lg font-semibold">{S.resetRequestTitle}</h2>
      {sent ? <p role="status" className="text-sm">{S.resetRequested}</p> : <p className="text-sm text-muted-foreground">{S.resetRequestHelp}</p>}
      <ErrorLine message={error} />
      {!sent ? (
        <>
          <Field label={S.email}>{(id) => <Input id={id} ref={ref} type="text" autoComplete="username" autoCapitalize="none" spellCheck={false} required value={email} onChange={(e) => setEmail(e.target.value)} />}</Field>
          <Button type="submit" className="w-full" disabled={busy || !email}>{S.sendLink}</Button>
        </>
      ) : null}
      <button type="button" className="block w-full text-center text-sm text-muted-foreground underline-offset-4 hover:underline" onClick={props.onBack}>{S.backToSignIn}</button>
    </form>
  );
}
