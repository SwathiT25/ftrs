import { copyTextToClipboard } from "../lib/clipboard";
import { useCallback, useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";
import {
  Button,
  cn,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  Input,
  Label,
} from "@geoint/ui";
import { AlertTriangle, CheckCircle2, Copy, Check, Info, Loader2, XCircle } from "lucide-react";
import { AccessApiError } from "../access/client";
import { formatDateTime as formatDateTimeShared, formatDateTimeUtc } from "../lib/date-format";
import { fromApiIso, relativeTime } from "./format";
import { S } from "./strings";

// ------------------------------------------------------------------------------------------------ formatting
export function formatDateTime(iso: string | null | undefined, fallback = "-"): string {
  const d = fromApiIso(iso);
  return d ? formatDateTimeShared(d) : fallback;
}

export function utcTitle(iso: string | null | undefined): string | undefined {
  const d = fromApiIso(iso);
  return d ? `${formatDateTimeUtc(d)} UTC` : undefined;
}

/** A timestamp rendered in local time with the UTC value as a tooltip. */
export function Time({ iso, relative, fallback = "-" }: { iso: string | null | undefined; relative?: boolean; fallback?: string }) {
  if (!fromApiIso(iso)) return <span className="text-muted-foreground">{fallback}</span>;
  return (
    <time dateTime={iso ?? undefined} title={utcTitle(iso)}>
      {relative ? relativeTime(iso) : formatDateTime(iso)}
    </time>
  );
}

/** A human message for any thrown value; engine errors carry a server-provided message. */
export function errorMessage(e: unknown): string {
  if (e instanceof AccessApiError) {
    if (e.message && e.message !== e.code) return e.message;
    return S.errors[e.code] ?? e.code;
  }
  if (e instanceof Error && e.message) return e.message;
  return S.common.unexpected;
}

// ------------------------------------------------------------------------------------------------ hooks
export interface Loaded<T> {
  data: T | null;
  error: unknown;
  loading: boolean;
  reload: () => void;
}

/** Load data on mount / when `deps` change; keeps the previous data visible while reloading. */
export function useLoad<T>(fn: () => Promise<T>, deps: readonly unknown[], intervalMs?: number): Loaded<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  const [tick, setTick] = useState(0);
  const fnRef = useRef(fn);
  fnRef.current = fn;
  useEffect(() => {
    let live = true;
    setLoading(true);
    fnRef.current().then(
      (v) => {
        if (!live) return;
        setData(v);
        setError(null);
        setLoading(false);
      },
      (e: unknown) => {
        if (!live) return;
        setError(e);
        setLoading(false);
      },
    );
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tick, ...deps]);
  useEffect(() => {
    if (!intervalMs) return;
    const t = window.setInterval(() => setTick((n) => n + 1), intervalMs);
    return () => window.clearInterval(t);
  }, [intervalMs]);
  const reload = useCallback(() => setTick((n) => n + 1), []);
  return { data, error, loading, reload };
}

export function useDebounced<T>(value: T, ms = 300): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = window.setTimeout(() => setV(value), ms);
    return () => window.clearTimeout(t);
  }, [value, ms]);
  return v;
}

/** Run an async action with an in-flight guard (no double submit) and an error. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const busyRef = useRef(false);
  const run = useCallback(async <T,>(fn: () => Promise<T>): Promise<{ ok: true; value: T } | { ok: false }> => {
    if (busyRef.current) return { ok: false };
    busyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      const value = await fn();
      return { ok: true, value };
    } catch (e) {
      setError(e);
      return { ok: false };
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }, []);
  return { busy, error, run, clearError: () => setError(null) };
}

/** Transient success feedback. Render `node` once near the top of a page. */
export function useNotice() {
  const [msg, setMsg] = useState<string | null>(null);
  useEffect(() => {
    if (!msg) return;
    const t = window.setTimeout(() => setMsg(null), 6000);
    return () => window.clearTimeout(t);
  }, [msg]);
  const node = msg ? (
    <div role="status" className="flex items-center gap-2 rounded-md border border-border bg-card px-3 py-2 text-sm">
      <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" aria-hidden="true" />
      <span className="min-w-0 flex-1">{msg}</span>
      <button type="button" className="min-h-8 rounded px-2 text-xs text-muted-foreground hover:text-foreground" onClick={() => setMsg(null)}>
        {S.common.close}
      </button>
    </div>
  ) : null;
  return { show: setMsg, node };
}

// ------------------------------------------------------------------------------------------------ small pieces
export function Spinner({ label = S.common.loading, className }: { label?: string; className?: string }) {
  return (
    <span role="status" className={cn("inline-flex items-center gap-2 text-sm text-muted-foreground", className)}>
      <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
      {label}
    </span>
  );
}

/** Calm, compact skeleton shown while an administration tab fetches its first result. */
export function PageLoading({ label = "Loading page…" }: { label?: string }) {
  return (
    <div role="status" aria-live="polite" className="space-y-4">
      <div className="flex items-center gap-2 text-sm text-muted-foreground">
        <span className="relative flex h-5 w-5 items-center justify-center rounded-full bg-primary/10">
          <Loader2 className="relative h-3.5 w-3.5 animate-spin text-primary" aria-hidden="true" />
        </span>
        <span>{label}</span>
      </div>
      <div className="grid gap-3 sm:grid-cols-3" aria-hidden="true">
        {["w-3/4", "w-1/2", "w-2/3"].map((width) => (
          <div key={width} className="h-20 rounded-xl border border-border bg-card p-4 shadow-sm">
            <div className={cn("h-2.5 animate-pulse rounded-full bg-muted", width)} />
            <div className="mt-3 h-5 w-1/3 animate-pulse rounded bg-muted" />
            <div className="mt-2 h-2 w-2/3 animate-pulse rounded bg-muted/70" />
          </div>
        ))}
      </div>
      <div className="overflow-hidden rounded-xl border border-border bg-card shadow-sm" aria-hidden="true">
        <div className="h-10 animate-pulse border-b border-border bg-muted/50" />
        <div className="space-y-3 p-4">
          {["w-full", "w-11/12", "w-4/5"].map((width) => <div key={width} className={cn("h-3 animate-pulse rounded bg-muted", width)} />)}
        </div>
      </div>
    </div>
  );
}

export function ErrorNote({ error, className, onRetry }: { error: unknown; className?: string; onRetry?: () => void }) {
  if (!error) return null;
  return (
    <div role="alert" className={cn("flex items-start gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive", className)}>
      <XCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
      <span className="min-w-0 flex-1 break-words">{errorMessage(error)}</span>
      {onRetry && (
        <Button type="button" size="sm" variant="outline" onClick={onRetry}>
          Retry
        </Button>
      )}
    </div>
  );
}

export type Tone = "ok" | "warn" | "bad" | "neutral" | "info";
const TONE_CLASS: Record<Tone, string> = {
  ok: "text-emerald-600 dark:text-emerald-400 border-emerald-600/40 dark:border-emerald-400/40",
  warn: "text-amber-600 dark:text-amber-400 border-amber-600/40 dark:border-amber-400/40",
  bad: "text-red-600 dark:text-red-400 border-red-600/40 dark:border-red-400/40",
  neutral: "text-muted-foreground border-border",
  info: "text-foreground border-border",
};
const TONE_ICON: Record<Tone, ReactNode> = {
  ok: <CheckCircle2 className="h-3 w-3" aria-hidden="true" />,
  warn: <AlertTriangle className="h-3 w-3" aria-hidden="true" />,
  bad: <XCircle className="h-3 w-3" aria-hidden="true" />,
  neutral: null,
  info: <Info className="h-3 w-3" aria-hidden="true" />,
};

export function Badge({ tone = "neutral", children, className, icon = true }: { tone?: Tone; children: ReactNode; className?: string; icon?: boolean }) {
  return (
    <span className={cn("inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5 text-xs font-medium", TONE_CLASS[tone], className)}>
      {icon && TONE_ICON[tone]}
      {children}
    </span>
  );
}

const STATUS_TONE: Record<string, Tone> = {
  active: "ok",
  success: "ok",
  invited: "info",
  disabled: "neutral",
  locked: "warn",
  denied: "warn",
  error: "bad",
  deleted: "bad",
  revoked: "bad",
};

/** A status/outcome pill: icon + text, never colour alone. */
export function StatusBadge({ status, label }: { status: string; label?: string }) {
  return <Badge tone={STATUS_TONE[status] ?? "neutral"}>{label ?? status}</Badge>;
}

export function Chip({ children, title }: { children: ReactNode; title?: string }) {
  return (
    <span title={title} className="inline-flex items-center rounded-md bg-muted px-1.5 py-0.5 text-xs text-foreground">
      {children}
    </span>
  );
}

export function Card({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cn("rounded-xl border border-border bg-card p-4 text-card-foreground shadow-sm", className)}>{children}</div>;
}

export function Section({
  title,
  description,
  actions,
  children,
  className,
}: {
  title: string;
  description?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  const id = useId();
  return (
    <section aria-labelledby={id} className={cn("space-y-3", className)}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <h2 id={id} className="text-base font-semibold">
            {title}
          </h2>
          {description && <p className="text-sm text-muted-foreground">{description}</p>}
        </div>
        {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
      </div>
      {children}
    </section>
  );
}

export function PageHeader({ title, description, actions }: { title: string; description?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="mb-7 flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
      <div className="min-w-0 max-w-3xl">
        <div className="mb-2 h-1 w-8 rounded-full bg-primary/70" aria-hidden="true" />
        <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
        {description && <p className="mt-1.5 text-sm leading-relaxed text-muted-foreground">{description}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  );
}

export function EmptyState({ title, hint, children }: { title: string; hint?: string; children?: ReactNode }) {
  return (
    <div className="rounded-lg border border-dashed border-border px-4 py-8 text-center">
      <p className="text-sm font-medium">{title}</p>
      {hint && <p className="mt-1 text-sm text-muted-foreground">{hint}</p>}
      {children && <div className="mt-3">{children}</div>}
    </div>
  );
}

/** A label + control pair with a stable id. */
/** `error` (shown at once, in red, under the input) replaces `hint` while it is set: a rule the person is breaking is told where they are typing. */
export function Field({ label, hint, error, children, className }: { label: string; hint?: ReactNode; error?: ReactNode; children: (id: string) => ReactNode; className?: string }) {
  const id = useId();
  return (
    <div className={cn("min-w-0 space-y-1.5", className)}>
      <Label htmlFor={id}>{label}</Label>
      {children(id)}
      {error ? <p role="alert" className="text-xs text-destructive">{error}</p> : hint ? <p className="text-xs text-muted-foreground">{hint}</p> : null}
    </div>
  );
}

export function Checkbox({ checked, onChange, label, disabled, hint }: { checked: boolean; onChange: (v: boolean) => void; label: ReactNode; disabled?: boolean; hint?: ReactNode }) {
  const id = useId();
  return (
    <div className="flex min-h-9 items-start gap-2 py-1">
      <input id={id} type="checkbox" className="mt-1 h-4 w-4 shrink-0 accent-[hsl(var(--primary))]" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <label htmlFor={id} className="min-w-0 flex-1 cursor-pointer text-sm">
        {label}
        {hint && <span className="block text-xs text-muted-foreground">{hint}</span>}
      </label>
    </div>
  );
}

export function Tabs<T extends string>({ tabs, value, onChange, label }: { tabs: { id: T; label: string }[]; value: T; onChange: (id: T) => void; label: string }) {
  return (
    <div role="tablist" aria-label={label} className="inline-flex max-w-full flex-wrap gap-1 rounded-lg bg-muted p-1">
      {tabs.map((t) => (
        <button
          key={t.id}
          type="button"
          role="tab"
          id={`tab-${t.id}`}
          aria-selected={value === t.id}
          aria-controls={`panel-${t.id}`}
          onClick={() => onChange(t.id)}
          className={cn(
            "min-h-8 rounded-md px-3 text-sm transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
            value === t.id ? "bg-background font-medium text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground",
          )}
        >
          {t.label}
        </button>
      ))}
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ copy / secrets
export function CopyField({ value, label }: { value: string; label: string }) {
  const [copied, setCopied] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const id = useId();
  const copy = async () => {
    const ok = await copyTextToClipboard(value);          // also works on a plain http:// address
    if (!ok) inputRef.current?.select();
    setCopied(true);
    window.setTimeout(() => setCopied(false), 2000);
  };
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id}>{label}</Label>
      <div className="flex gap-2">
        <Input id={id} ref={inputRef} readOnly value={value} className="min-w-0 flex-1 font-mono text-xs" onFocus={(e) => e.currentTarget.select()} />
        <Button type="button" variant="outline" onClick={() => void copy()} aria-label={`${S.common.copy} ${label}`}>
          {copied ? <Check className="h-4 w-4" aria-hidden="true" /> : <Copy className="h-4 w-4" aria-hidden="true" />}
          <span className="ms-2">{copied ? S.common.copied : S.common.copy}</span>
        </Button>
      </div>
    </div>
  );
}

/** Shows a one-time secret returned by a creation endpoint. The value only lives in the caller's state. */
export function SecretDialog({
  open,
  onClose,
  title,
  description,
  fields,
  children,
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  description?: string;
  fields: { label: string; value: string }[];
  children?: ReactNode;
}) {
  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        <div role="alert" className="flex items-start gap-2 rounded-md border border-amber-600/40 bg-amber-500/10 px-3 py-2 text-sm text-amber-700 dark:text-amber-300 dark:border-amber-400/40">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          {S.common.shownOnce}
        </div>
        {fields.map((f) => (
          <CopyField key={f.label} label={f.label} value={f.value} />
        ))}
        {children}
        <div className="flex justify-end">
          <Button type="button" onClick={onClose}>
            {S.common.close}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

// ------------------------------------------------------------------------------------------------ dialogs
export function ConfirmDialog({
  open,
  onOpenChange,
  title,
  description,
  confirmLabel = S.common.confirm,
  destructive,
  typeToConfirm,
  onConfirm,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description: ReactNode;
  confirmLabel?: string;
  destructive?: boolean;
  /** When set, the user must type exactly this text before the confirm button enables. */
  typeToConfirm?: string;
  onConfirm: () => Promise<void>;
}) {
  const [typed, setTyped] = useState("");
  const { busy, error, run, clearError } = useAction();
  const inputId = useId();
  useEffect(() => {
    if (open) {
      setTyped("");
      clearError();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  const ready = !typeToConfirm || typed === typeToConfirm;
  const submit = async () => {
    if (!ready) return;
    const r = await run(onConfirm);
    if (r.ok) onOpenChange(false);
  };
  return (
    <Dialog open={open} onOpenChange={(o) => !busy && onOpenChange(o)}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription asChild>
            <div>{description}</div>
          </DialogDescription>
        </DialogHeader>
        {typeToConfirm && (
          <div className="space-y-1.5">
            <Label htmlFor={inputId}>
              Type <span className="font-mono font-semibold">{typeToConfirm}</span> to confirm
            </Label>
            <Input id={inputId} value={typed} autoComplete="off" onChange={(e) => setTyped(e.target.value)} onKeyDown={(e) => e.key === "Enter" && void submit()} />
          </div>
        )}
        <ErrorNote error={error} />
        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" disabled={busy} onClick={() => onOpenChange(false)}>
            {S.common.cancel}
          </Button>
          <Button type="button" variant={destructive ? "destructive" : "default"} disabled={busy || !ready} onClick={() => void submit()}>
            {busy && <Loader2 className="me-2 h-4 w-4 animate-spin" aria-hidden="true" />}
            {confirmLabel}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

// ------------------------------------------------------------------------------------------------ pickers
export interface PickerItem {
  id: string;
  label: string;
  hint?: string;
  group?: string;
  disabled?: boolean;
}

/** Searchable checklist with "select all shown". `selected` is the full selection (including items filtered out). */
export function MultiPicker({
  label,
  items,
  selected,
  onChange,
  maxHeightClass = "max-h-64",
  disabled,
  extraFilter,
}: {
  label: string;
  items: PickerItem[];
  selected: ReadonlySet<string>;
  onChange: (next: Set<string>) => void;
  maxHeightClass?: string;
  disabled?: boolean;
  extraFilter?: ReactNode;
}) {
  const [q, setQ] = useState("");
  const searchId = useId();
  const needle = q.trim().toLowerCase();
  const shown = useMemo(
    () => (needle ? items.filter((i) => i.label.toLowerCase().includes(needle) || i.id.toLowerCase().includes(needle) || (i.hint ?? "").toLowerCase().includes(needle)) : items),
    [items, needle],
  );
  const toggle = (id: string, on: boolean) => {
    const next = new Set(selected);
    if (on) next.add(id);
    else next.delete(id);
    onChange(next);
  };
  const selectShown = () => {
    const next = new Set(selected);
    for (const i of shown) if (!i.disabled) next.add(i.id);
    onChange(next);
  };
  const clearShown = () => {
    const next = new Set(selected);
    for (const i of shown) next.delete(i.id);
    onChange(next);
  };
  return (
    <fieldset className="space-y-2" disabled={disabled}>
      <legend className="text-sm font-medium">
        {label} <span className="font-normal text-muted-foreground">({selected.size} selected of {items.length})</span>
      </legend>
      <div className="flex flex-wrap items-center gap-2">
        <div className="min-w-40 flex-1">
          <Label htmlFor={searchId} className="sr-only">
            {S.common.search} {label}
          </Label>
          <Input id={searchId} type="search" placeholder={`${S.common.search}...`} value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
        {extraFilter}
        <Button type="button" size="sm" variant="outline" onClick={selectShown} disabled={shown.length === 0}>
          {S.common.selectAllFiltered} ({shown.length})
        </Button>
        <Button type="button" size="sm" variant="outline" onClick={clearShown} disabled={shown.length === 0}>
          {S.common.clearSelection}
        </Button>
      </div>
      <div className={cn("overflow-auto rounded-md border border-border p-1", maxHeightClass)}>
        {shown.length === 0 ? (
          <p className="p-3 text-sm text-muted-foreground">Nothing matches.</p>
        ) : (
          shown.map((i) => (
            <Checkbox key={i.id} checked={selected.has(i.id)} disabled={i.disabled} onChange={(v) => toggle(i.id, v)} label={i.label} hint={i.hint} />
          ))
        )}
      </div>
    </fieldset>
  );
}

/** Exactly one of several choices (radio buttons). Use where a person can have only one, e.g. the role of a new user. */
export function RadioPicker({ label, items, value, onChange, maxHeightClass = "max-h-48", disabled }: {
  label: string; items: PickerItem[]; value: string; onChange: (id: string) => void; maxHeightClass?: string; disabled?: boolean;
}) {
  const name = useId();
  return (
    <fieldset className="space-y-2" disabled={disabled}>
      <legend className="text-sm font-medium">{label} <span className="font-normal text-muted-foreground">(choose one)</span></legend>
      <div role="radiogroup" aria-label={label} className={cn("overflow-auto rounded-md border border-border p-1", maxHeightClass)}>
        {items.length === 0 ? <p className="p-3 text-sm text-muted-foreground">No roles are available.</p> : items.map((i) => (
          <label key={i.id} className="flex min-h-9 cursor-pointer items-start gap-2 rounded px-1 py-1 text-sm hover:bg-muted/40">
            <input type="radio" name={name} className="mt-1 h-4 w-4 shrink-0 accent-[hsl(var(--primary))]" checked={value === i.id} disabled={i.disabled} onChange={() => onChange(i.id)} />
            <span className="min-w-0 flex-1">{i.label}{i.hint && <span className="block text-xs text-muted-foreground">{i.hint}</span>}</span>
          </label>
        ))}
      </div>
    </fieldset>
  );
}

/** Horizontal-scroll wrapper so tables never overflow a 360px viewport. */
export function TableScroll({ children }: { children: ReactNode }) {
  // The table keeps a readable width (so a name is never squeezed into one word per line) and the box scrolls sideways on a small screen.
  return (
    <div className={cn(
      "overflow-x-auto rounded-xl border border-border bg-card shadow-sm [&_table]:min-w-[34rem]",
      "[&_thead]:bg-muted/40 [&_thead_th]:h-10 [&_thead_th]:text-xs [&_thead_th]:font-medium [&_thead_th]:uppercase [&_thead_th]:tracking-wide [&_thead_th]:text-muted-foreground",
      "[&_tbody_tr]:transition-colors [&_tbody_tr:hover]:bg-muted/30",
    )}>{children}</div>
  );
}
