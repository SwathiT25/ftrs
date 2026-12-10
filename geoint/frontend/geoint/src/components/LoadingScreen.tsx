import { BrandLogo } from "./BrandLogo";

/** Small, shared loading surface used before the authenticated workspace is ready. */
export function LoadingScreen({ label = "Loading GeoInt…" }: { label?: string }) {
  return (
    <div className="flex min-h-screen items-center justify-center bg-background px-6 text-foreground" role="status" aria-live="polite">
      <div className="flex w-full max-w-xs flex-col items-center gap-4 text-center">
        <div className="relative flex h-12 w-12 items-center justify-center rounded-2xl border border-primary/20 bg-primary/10 shadow-sm">
          <span className="absolute inset-0 rounded-2xl bg-primary/10 animate-pulse" aria-hidden="true" />
          <BrandLogo className="relative h-6 w-6" />
        </div>
        <div className="w-full space-y-2">
          <p className="text-sm font-medium">{label}</p>
          <div className="mx-auto flex max-w-40 items-center justify-center gap-1.5" aria-hidden="true">
            <span className="h-1.5 w-1.5 rounded-full bg-primary/50 animate-pulse" />
            <span className="h-1.5 w-1.5 rounded-full bg-primary/70 animate-pulse [animation-delay:150ms]" />
            <span className="h-1.5 w-1.5 rounded-full bg-primary animate-pulse [animation-delay:300ms]" />
          </div>
        </div>
      </div>
    </div>
  );
}
