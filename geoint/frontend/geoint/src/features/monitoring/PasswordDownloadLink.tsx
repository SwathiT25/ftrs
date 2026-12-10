import { useState, type ReactNode } from "react";
import { accessApi } from "../../access/client";
import { PasswordConfirmDialog } from "./PasswordConfirmDialog";

/** A download that first asks for the login password, for everybody (users and administrators). */
export function PasswordDownloadLink({
  href, children, className, fileName = "download",
}: {
  href: string;
  children: ReactNode;
  className?: string;
  fileName?: string;
}) {
  const [open, setOpen] = useState(false);

  const confirm = async (password: string): Promise<void> => {
    await accessApi.stepUp({ password });                       // verify against the server before starting the download
    const response = await fetch(href, { credentials: "same-origin" });
    if (!response.ok) throw new Error(`Could not download (${response.status}).`);
    const match = /filename\*?=(?:UTF-8'')?"?([^";]+)"?/i.exec(response.headers.get("Content-Disposition") ?? "");
    let name = fileName;
    if (match) { try { name = decodeURIComponent(match[1]); } catch { name = match[1]; } }
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url; link.download = name;
    document.body.appendChild(link); link.click(); link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
  };

  return (
    <>
      <button type="button" className={className} onClick={() => setOpen(true)}>{children}</button>
      <PasswordConfirmDialog
        open={open}
        title="Your password"
        description="Needed to download the pictures, as for scans."
        confirmLabel="Download"
        onCancel={() => setOpen(false)}
        onConfirm={confirm}
      />
    </>
  );
}
