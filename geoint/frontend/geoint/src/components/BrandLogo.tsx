import { cn } from "@geoint/ui";
import { Map } from "lucide-react";

/** The GeoInt mark: the map icon the app's top bar has always shown next to the name. One component so the top bar, the sign-in page and Administration match. */
export function BrandLogo({ className }: { className?: string }) {
  return <Map aria-hidden="true" className={cn("h-5 w-5 shrink-0 text-primary", className)} />;
}
