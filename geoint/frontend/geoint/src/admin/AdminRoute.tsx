import { useOptionalSession } from "../access/SessionContext";
import { getWorkspaceMode, isWorkspaceLocked } from "../lib/workspace-mode";
import { useActiveCustomer } from "../modules/registry";
import AdminApp, { adminEntryAllowed } from "./AdminApp";
import { ACCOUNT_ID, idFromLocation, pathFor } from "./routes";

/**
 * `/admin/<page>` and `/account`: mounts the admin kit for administration pages or customer pages the signed-in person may use.
 */
export default function AdminRoute() {
  const api = useOptionalSession();
  const customer = useActiveCustomer();
  const goHome = () => {
    if (isWorkspaceLocked()) {
      window.location.assign(`/?workspace=${encodeURIComponent(getWorkspaceMode())}&lock_workspace=1`);
    } else {
      window.location.assign("/");
    }
  };

  if (!api) return <Notice title="Administration is not enabled" body="This deployment has no login, so there are no users or roles to administer." onHome={goHome} />;
  // A customer module may expose a scoped workspace (such as Places) to ordinary users without granting system-admin access.
  if (!adminEntryAllowed(api.can, customer?.adminPages) && idFromLocation() !== ACCOUNT_ID) window.location.replace(pathFor(ACCOUNT_ID));
  return <AdminApp extraPages={customer?.adminPages} onExit={goHome} appName={api.session.customer?.branding?.app_name || api.session.customer?.displayName} />;
}

function Notice({ title, body, onHome }: { title: string; body: string; onHome: () => void }) {
  return (
    <div className="flex min-h-screen items-center justify-center bg-background p-4 text-foreground">
      <div className="max-w-sm space-y-3 rounded-lg border border-border bg-card p-6 text-center">
        <h1 className="text-lg font-semibold">{title}</h1>
        <p className="text-sm text-muted-foreground">{body}</p>
        <button className="text-sm text-primary underline-offset-4 hover:underline" onClick={onHome}>Back to the map</button>
      </div>
    </div>
  );
}
