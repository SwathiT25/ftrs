import { Button, DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@geoint/ui";
import { ChevronDown, Cog } from "lucide-react";
import { useOptionalSession } from "../../../access/SessionContext";
import type { WorkspaceMenuItem } from "../../../modules/types";

/** A toolbar dropdown whose entries a workspace declares (the Processing menu of night light). Entries the account may not use are left out; no entry left, no menu. */
export function WorkspaceMenu({ label, items }: { label: string; items: WorkspaceMenuItem[] }) {
  const session = useOptionalSession();
  const shown = items.filter((i) => !i.permission || !session || session.can(i.permission));
  if (!shown.length) return null;
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button type="button" variant="ghost" size="sm" className="h-8 shrink-0 px-2" aria-label={label}>
          <Cog className="me-1 h-3.5 w-3.5" aria-hidden="true" /><span>{label}</span><ChevronDown className="ms-1 h-3 w-3 opacity-70" aria-hidden="true" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="min-w-52 max-w-[calc(100vw-1.5rem)]">
        {shown.map((i) => {
          const Icon = i.icon;
          return (
            <DropdownMenuItem key={i.id} onSelect={i.onSelect} data-testid={`menu-${i.id}`}>
              {Icon ? <Icon className="me-2 h-3.5 w-3.5 shrink-0" aria-hidden="true" /> : null}<span>{i.label}</span>
            </DropdownMenuItem>);
        })}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
