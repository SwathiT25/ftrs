import { LockKeyhole, ShieldCheck } from "lucide-react";
import type { LoginScreenProps } from "@app/modules/types";

/** GeoInt skin for the shared access flow (sign-in and password reset). */
export default function FortressLoginScreen({ logoUrl, children, eyebrow, title, subtitle }: LoginScreenProps) {
  return (
    <main className="relative min-h-screen overflow-hidden bg-[#06111f] text-slate-100 selection:bg-cyan-400/30">
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 opacity-60"
        style={{
          backgroundImage:
            "linear-gradient(rgba(148,163,184,.07) 1px, transparent 1px), linear-gradient(90deg, rgba(148,163,184,.07) 1px, transparent 1px)",
          backgroundSize: "48px 48px",
          maskImage: "linear-gradient(to bottom, black, transparent 80%)",
        }}
      />
      <div aria-hidden="true" className="pointer-events-none absolute -left-32 -top-40 h-[34rem] w-[34rem] rounded-full bg-cyan-500/15 blur-3xl" />
      <div aria-hidden="true" className="pointer-events-none absolute -bottom-48 -right-32 h-[38rem] w-[38rem] rounded-full bg-blue-700/20 blur-3xl" />
      <div aria-hidden="true" className="pointer-events-none absolute right-[22%] top-[18%] h-40 w-40 rounded-full border border-cyan-300/10 shadow-[0_0_80px_rgba(34,211,238,.12)]" />

      <div className="relative mx-auto flex min-h-screen w-full max-w-5xl flex-col px-5 py-5 sm:px-8 lg:px-12">
        <header className="flex items-center justify-between">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-cyan-300/25 bg-cyan-300/10 shadow-[0_0_24px_rgba(34,211,238,.12)]">
              <ShieldCheck className="h-5 w-5 text-cyan-200" aria-hidden="true" />
            </div>
            <div>
              <p className="text-[11px] font-semibold uppercase tracking-[0.28em] text-cyan-200/80">GeoInt</p>
              <p className="text-[10px] uppercase tracking-[0.18em] text-slate-500">Secure workspace</p>
            </div>
          </div>
          <div className="hidden items-center gap-2 rounded-full border border-emerald-300/15 bg-emerald-300/5 px-3 py-1.5 text-[10px] font-medium uppercase tracking-[0.16em] text-emerald-200 sm:flex">
            <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-emerald-300" aria-hidden="true" />
            Secure access
          </div>
        </header>

        <div className="flex flex-1 items-center justify-center py-10 sm:py-16">
          <section className="w-full max-w-[440px]" aria-label="GeoInt sign in">
            <div className="rounded-[22px] border border-white/10 bg-slate-950/75 p-6 shadow-2xl shadow-black/30 backdrop-blur-xl sm:p-8">
              <div className="mb-7 flex items-start justify-between gap-4">
                <div>
                  <p className="mb-2 text-[10px] font-semibold uppercase tracking-[0.22em] text-cyan-300/80">{eyebrow ?? "Authorized personnel"}</p>
                  <h2 className="text-2xl font-semibold tracking-tight text-white">{title ?? "Welcome back"}</h2>
                  <p className="mt-2 text-sm leading-6 text-slate-400">{subtitle ?? "Sign in to continue to GeoInt."}</p>
                </div>
                <div className="flex h-12 w-12 shrink-0 items-center justify-center overflow-hidden rounded-xl border border-white/10 bg-white/[0.06]">
                  {logoUrl ? <img src={logoUrl} alt="" className="max-h-8 max-w-8 object-contain" /> : <LockKeyhole className="h-5 w-5 text-cyan-200" aria-hidden="true" />}
                </div>
              </div>
              <div className="[&_label]:text-slate-300 [&_input]:border-white/10 [&_input]:bg-white/[0.05] [&_input]:text-slate-100 [&_input]:placeholder:text-slate-600 [&_input]:focus-visible:ring-cyan-300/40 [&_button[type=submit]]:bg-cyan-400 [&_button[type=submit]]:text-slate-950 [&_button[type=submit]]:hover:bg-cyan-300 [&_button[type=submit]]:disabled:bg-cyan-400/40 [&_button[type=submit]]:disabled:text-slate-950/60">
                {children}
              </div>
            </div>
          </section>
        </div>

        <footer className="flex flex-col gap-2 border-t border-white/[0.07] pt-4 text-[10px] uppercase tracking-[0.16em] text-slate-600 sm:flex-row sm:items-center sm:justify-between">
          <span>GeoInt</span>
          <span className="flex items-center gap-2"><span className="h-1 w-1 rounded-full bg-cyan-300/70" aria-hidden="true" />Secure workspace</span>
        </footer>
      </div>
    </main>
  );
}
