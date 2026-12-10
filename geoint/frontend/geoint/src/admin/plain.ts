/** Everyday wording for things the system records or checks, so an administrator never has to read a code. */
const ACTIONS: Record<string, string> = {
  "auth.login": "Signed in",
  "auth.login.password_ok": "Password accepted",
  "auth.login.mfa": "Signed in with a verification code",
  "auth.logout": "Signed out",
  "auth.confirm": "Typed their password again to confirm an action",
  "auth.step_up": "Confirmed their identity again",
  "auth.invite.accepted": "Accepted an invitation and chose a password",
  "auth.password.change": "Changed their password",
  "auth.reset.requested": "Asked for a new password",
  "auth.reset.completed": "Chose a new password",
  "auth.session.revoke": "Signed a device out",
  "auth.mfa.enabled": "Turned on two-step verification",
  "auth.mfa.disabled": "Turned off two-step verification",
  "auth.mfa.enroll_begin": "Started setting up two-step verification",
  "auth.mfa.enroll_confirm": "Finished setting up two-step verification",
  "auth.mfa.recovery_regenerated": "Made new recovery codes",
  "admin.user.create": "Invited a person",
  "admin.user.update": "Changed a person's details",
  "admin.user.delete": "Removed a person",
  "admin.user.roles": "Changed a person's role",
  "admin.user.regions": "Changed which places a person can see",
  "admin.user.unlock": "Unlocked a person's account",
  "admin.user.reset_issued": "Gave a person a new sign-in link",
  "admin.user.sessions_revoked": "Signed a person out everywhere",
  "admin.user.mfa_reset": "Reset a person's two-step verification",
  "admin.group.create": "Made a group of places",
  "admin.group.update": "Changed a group of places",
  "admin.group.delete": "Deleted a group of places",
  "admin.role.create": "Made a role",
  "admin.role.update": "Changed a role",
  "admin.role.delete": "Deleted a role",
  "admin.regions.reconcile": "Cleaned up places that no longer exist",
  "admin.audit.export": "Downloaded the activity log",
  "admin.export": "Exported the access data",
  "admin.sessions.purge_all": "Signed everyone out",
  "scan.auto_enable": "Turned the automatic daily scan ON",
  "scan.auto_disable": "Turned the automatic daily scan OFF",
  "operation.create": "Made a scan operation",
  "operation.update": "Changed a scan operation",
  "operation.delete": "Deleted a scan operation",
  "operation.run": "Started a scan operation",
  "operation.auto_enable": "Switched a scan operation to automatic",
  "operation.auto_disable": "Switched a scan operation back to manual",
  "reference.replace": "Replaced a map data file",
  "reference.restore": "Restored a map data file",
};

export function plainAction(code: string): string {
  return ACTIONS[code] ?? code.replace(/[._]/g, " ").replace(/^./, (c) => c.toUpperCase());
}

const HEALTH: Record<string, string> = {
  database: "Data storage",
  "audit chain": "Activity log",
  "audit anchor": "Activity log check",
  mosaics: "Satellite pictures",
  "mosaic backend": "Satellite pictures",
  "mosaic data store": "Mosaic Data Store",
  "annotation data store": "Annotation Data Store",
  "live images data store": "Live Images Data Store",
  secrets: "Sign-in security keys",
};

export function plainHealthName(name: string): string {
  return HEALTH[name.toLowerCase()] ?? name.replace(/[._-]/g, " ").replace(/^./, (c) => c.toUpperCase());
}

/** Go to the page you came from; if there is none (you opened this page directly), to `fallbackHash`. */
export function goBack(fallbackHash: string): void {
  const from = document.referrer && new URL(document.referrer, window.location.href).origin === window.location.origin;
  if (window.history.length > 1 && from) window.history.back();
  else window.location.hash = fallbackHash;
}

/** What each permission lets a person do, in plain words (name, then one sentence). */
const PERMISSIONS: Record<string, [string, string]> = {
  "geoint.imagery.view": ["See satellite pictures", "Browse the places they were given and their pictures over time."],
  "geoint.changes.view": ["See detected changes", "Open the changes found between two pictures, and the trend chart."],
  "geoint.changes.run": ["Compare two pictures on demand", "Ask the system to look for changes between two pictures right now."],
  "geoint.changes.compare": ["Compare pictures and areas", "Find changes inside a drawn or uploaded area between two dates, or between two pictures they upload. The result is temporary: nothing is saved as a place."],
  "geoint.assistant.use": ["Use the assistant", "Ask the assistant questions about their places."],
  "geoint.alerts.view": ["See alerts", "See the alert bell and the list of alerts."],
  "geoint.alerts.ack": ["Mark alerts as read", "Only changes their own “read” marks."],
  "geoint.alerts.config": ["Change alert rules", "Decide how big a change must be before an alert is raised."],
  "geoint.alerts.email": ["Send alert e-mails", "Set up, test and resend alert e-mails."],
  "geoint.export": ["Download results", "Download change results and pictures as files."],
  "geoint.scan.view": ["See scan progress", "See which scans are running and how earlier ones went."],
  "geoint.scan.run": ["Start scans", "Start scans only for places this person can access. Pausing, cancelling, resuming and border scans stay administrator-only."],
  "geoint.scan.configure": ["Change scan settings", "Choose when scans run and how sure the system must be before it reports a change."],
  "geoint.locations.create": ["Add places", "Add places by form or spreadsheet, and remove your own additions while they have no scan history."],
  "geoint.locations.manage": ["Manage places", "Edit, enable, disable, export and remove unused places; import spreadsheet updates."],
  "geoint.catalog.sync": ["Update stored pictures", "Refresh the list of pictures kept on the storage drive."],
  "geoint.gis.workspace": ["Use all the map tools", "The full set of map tools, not just the map, alerts and assistant screens."],
  "geoint.gis.geoprocess": ["Process map data", "Convert and analyse map files with the built-in tools."],
  "geoint.gis.postgis": ["Connect to map databases", "Link to other map databases."],
  "geoint.gis.ml_stitching": ["Advanced image tools", "Image segmentation and stitching."],
  "geoint.admin.users": ["Manage people and roles", "Invite people, switch them off, and decide their role."],
  "geoint.admin.regions": ["Choose who sees which places", "Group places and give them to people."],
  "geoint.admin.audit": ["Read the activity log", "See who did what, and when."],
  "geoint.admin.system": ["See system health and sign-in rules", "Open the Overview and Sign-in rules pages."],
  "fortress_sicd.workspace.tactical": ["Use the monitoring screens", "The map, alerts, trend and assistant."],
};

const CATEGORY: Record<string, string> = {
  imagery: "Satellite pictures", changes: "Detected changes", alerts: "Alerts", scan: "Scanning", export: "Downloads",
  admin: "Administration", gis: "Map tools", assistant: "Assistant", workspace: "Screens",
};

export function plainPermission(id: string, fallback?: string | null): { name: string; help: string } {
  const known = PERMISSIONS[id];
  if (known) return { name: known[0], help: known[1] };
  return { name: id.split(".").slice(-2).join(" ").replace(/[_]/g, " ").replace(/^./, (c) => c.toUpperCase()), help: fallback ?? "" };
}

export const plainCategory = (c: string): string => CATEGORY[c] ?? c.replace(/^./, (x) => x.toUpperCase());
