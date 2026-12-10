import { signsInThroughSnsf } from "./types";
import { Button, cn, DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from "@geoint/ui";
import { ChevronRight, LogOut, ShieldCheck, UserRound } from "lucide-react";
import { useOptionalSession } from "./SessionContext";
import { S } from "./strings";
import { useActiveCustomer } from "../modules/registry";
import { useActiveWorkspace } from "../modules/workspace";
import { pathFor } from "../admin/routes";

/** Signed-in user menu (account, administration, sign out). Renders nothing in an open (no-login) deployment. */
export function AccountMenu({ buttonClassName }: { buttonClassName?: string }) {
  const api = useOptionalSession();
  const customer = useActiveCustomer();
  const workspace = useActiveWorkspace().id;
  if (!api) return null;
  const { session } = api;
  const inWorkspace = (url: string) => (workspace === "imagery" ? url : `${url}?workspace=${encodeURIComponent(workspace)}`);
  const customerPage = (customer?.adminPages ?? []).find((page) => page.permission && api.can(page.permission));
  const adminEntry = Boolean(session.ui.layout.adminEntry || customerPage);
  const adminUrl = inWorkspace(session.ui.layout.adminEntry || !customerPage ? "/admin" : pathFor(customerPage.id));
  const displayName = session.user.name || session.user.email;
  const initials = displayName
    .split(/[\s@._-]+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0]?.toUpperCase())
    .join("") || "G";
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button aria-label={`${displayName} — ${S.account}`} title={session.user.email} variant="ghost" size="icon" className={cn("group h-8 w-8 shrink-0 rounded-lg border border-transparent hover:border-border hover:bg-muted", buttonClassName)}>
          <span className="flex h-6 w-6 items-center justify-center rounded-md bg-primary/10 text-[10px] font-semibold text-primary transition-colors group-hover:bg-primary/15" aria-hidden="true">{initials}</span>
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-72 rounded-xl p-2 shadow-xl">
        <DropdownMenuLabel className="flex items-center gap-3 rounded-lg bg-muted/50 p-3">
          <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-primary/15 text-xs font-semibold text-primary" aria-hidden="true">{initials}</span>
          <span className="min-w-0 space-y-0.5">
            <span className="block truncate text-sm font-semibold text-foreground">{displayName}</span>
            <span className="block truncate text-xs font-normal text-muted-foreground">{session.user.email}</span>
          </span>
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        {/* One entry: administrators open the administration console; customer roles open their first permitted workspace page. */}
        {adminEntry ? (
          <DropdownMenuItem className="min-h-10 rounded-lg" onSelect={() => window.location.assign(adminUrl)}>
            <ShieldCheck className="me-2 h-4 w-4 text-primary" /> <span className="flex-1">{S.admin}</span><ChevronRight className="h-3.5 w-3.5 text-muted-foreground" />
          </DropdownMenuItem>
        ) : (
          <DropdownMenuItem className="min-h-10 rounded-lg" onSelect={() => window.location.assign("/account")}>
            <UserRound className="me-2 h-4 w-4 text-primary" /> <span className="flex-1">{S.account}</span><ChevronRight className="h-3.5 w-3.5 text-muted-foreground" />
          </DropdownMenuItem>
        )}
        {signsInThroughSnsf(session) ? null : (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuItem className="min-h-10 rounded-lg text-muted-foreground focus:text-destructive" onSelect={() => void api.logout()}>
              <LogOut className="me-2 h-4 w-4" /> {S.signOut}
            </DropdownMenuItem>
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
