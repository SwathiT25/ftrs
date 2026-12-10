import { Button, DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@geoint/ui";
import { BookOpen, FileText } from "lucide-react";
import { useState } from "react";
import type { ToolbarChrome } from "./constants";
import { HelpCenter } from "../../help/HelpCenter";

export function HelpDocsMenu({ chrome }: { chrome: ToolbarChrome }) {
  const [open, setOpen] = useState(false);

  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button size={chrome.buttonSize} variant="ghost" className={chrome.buttonClass} title="Help & Documentation">
            <BookOpen className={chrome.iconClassName} />
            {chrome.renderLabel("Help")}
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start">
          <DropdownMenuItem onSelect={() => setOpen(true)}>
            <FileText className="mr-2 h-4 w-4" /> Help Center
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>

      {open ? (
        <div style={{ position: "fixed", inset: 0, zIndex: 2000, background: "rgba(0,0,0,.45)", padding: 16 }}>
          <div style={{ width: "100%", height: "100%", borderRadius: 16, overflow: "hidden", boxShadow: "0 20px 80px rgba(0,0,0,.45)" }}>
            <HelpCenter onClose={() => setOpen(false)} assetBase="/help-assets" />
          </div>
        </div>
      ) : null}
    </>
  );
}
