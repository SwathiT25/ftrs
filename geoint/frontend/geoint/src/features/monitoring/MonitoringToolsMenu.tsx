import { Button, DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from "@geoint/ui";
import { ChevronDown, FileUp, GitCompare, Hexagon, History, ImagePlus, Ruler, Square, Wrench } from "lucide-react";
import { Fragment } from "react";
import type { ToolId, ToolMenu } from "./features";

const ICONS: Record<ToolId, typeof Hexagon> = {
  "measure-distance": Ruler, "measure-area": Square, "cd-polygon": Hexagon, "cd-geojson": FileUp, "cd-pictures": ImagePlus, "cd-history": History,
};
const GROUP_LABEL = { measure: "Map tools", change: "Change detection" } as const;

/** The core Tools dropdown. It holds what GeoInt keeps outside the Processing and Add data menus for this customer (Measure distance, Measure area), and only falls back to the other tools when the menu
 *  they belong to is not shown. Nothing is rendered when the customer has no feature on (`menu` is null). */
export function MonitoringToolsMenu({ menu, ready, onChoose }: { menu: ToolMenu | null; ready: boolean; onChoose: (id: ToolId) => void }) {
  if (!menu) return null;
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button type="button" variant="ghost" size="sm" className="h-8 shrink-0 px-2" aria-label="Tools" disabled={!ready}>
          <Wrench className="me-1 h-3.5 w-3.5" aria-hidden="true" />
          <span>Tools</span>
          <ChevronDown className="ms-1 h-3 w-3 opacity-70" aria-hidden="true" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="min-w-48 max-w-[calc(100vw-1.5rem)]">
        {menu.groups.map((group, index) => (
          <Fragment key={group.id}>
            {index > 0 && <DropdownMenuSeparator />}
            <DropdownMenuLabel>{GROUP_LABEL[group.id]}</DropdownMenuLabel>
            {group.entries.map((entry) => {
              const Icon = ICONS[entry.id];
              return (
                <DropdownMenuItem key={entry.id} disabled={!ready} onSelect={() => onChoose(entry.id)} className="items-start" title={entry.hint} data-testid={`tool-${entry.id}`}>
                  <Icon className="me-2 mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                  <span className="flex min-w-0 flex-col">
                    <span>{entry.label}</span>
                    {group.id !== "measure" && <span className="whitespace-normal text-xs text-muted-foreground">{entry.hint}</span>}
                  </span>
                </DropdownMenuItem>
              );
            })}
          </Fragment>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
