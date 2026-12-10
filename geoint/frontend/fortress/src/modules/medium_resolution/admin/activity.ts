export interface Activity {
  audit_id: string;
  action: string;
  actor: string | null;
  entity_type: string | null;
  entity_id: string | null;
  details: Record<string, unknown>;
  created_at: string | null;
}

const text = (value: unknown, fallback: string) => typeof value === "string" && value.trim() ? value.trim() : fallback;
const amount = (value: unknown) => {
  const n = Number(value);
  return Number.isFinite(n) ? String(n) : null;
};
const count = (value: unknown, noun: string) => {
  const n = amount(value);
  return n === null ? null : `${n} ${noun}${n === "1" ? "" : "s"}`;
};
const id = (event: Activity, noun: string) => `${noun} #${event.entity_id || "?"}`;

/** Turn stored event IDs into concise, human-readable activity while keeping the original audit rows untouched. */
export function operationNameIndex(events: Activity[]): Map<string, string> {
  const names = new Map<string, string>();
  // Events arrive newest first, so the first name is the latest one retained
  // for a run/delete row whose older audit payload has only the operation ID.
  for (const event of events) {
    if (!["operation.create", "operation.update", "operation.run", "operation.delete"].includes(event.action) || !event.entity_id || names.has(event.entity_id)) continue;
    const name = text(event.details?.name, "");
    if (name) names.set(event.entity_id, name);
  }
  return names;
}

export function describeActivity(event: Activity, operationNames: ReadonlyMap<string, string> = new Map()): string {
  const d = event.details ?? {};
  switch (event.action) {
    case "scan.run.requested": {
      const places = Array.isArray(d.location_ids) ? count(d.location_ids.length, "place") : "all active places";
      return `Started a scan for ${places ?? "selected places"} · ${text(d.logical_date, "date unavailable")}`;
    }
    case "location.create":
      return `Added place “${text(d.name, id(event, "place"))}”`;
    case "location.update": {
      const names: Record<string, string> = { location_name: "name", center_lat: "latitude", center_lon: "longitude", radius_m: "scan radius", active: "availability", timezone: "time zone" };
      const fields = Array.isArray(d.fields) ? d.fields.map((field) => names[String(field)] ?? String(field).replace(/_/g, " ")).join(", ") : "place details";
      return `Updated ${text(d.name, id(event, "place"))} · changed ${fields}`;
    }
    case "location.delete":
      return `Removed place “${text(d.name, id(event, "place"))}”`;
    case "aoi.create":
      return `Changed the scan area for place #${String(d.location_id ?? event.entity_id ?? "?")} · area version ${String(d.version ?? "updated")}`;
    case "scan.cancel":
      return d.stopping
        ? `Asked scan run #${event.entity_id ?? "?"} to stop · the place already in progress will finish first`
        : `Cancelled scan run #${event.entity_id ?? "?"}`;
    case "scan.pause":
      return d.pausing
        ? `Asked scan run #${event.entity_id ?? "?"} to pause · the place already in progress will finish first`
        : `Paused scan run #${event.entity_id ?? "?"}`;
    case "scan.resume":
      return `Resumed scan run #${event.entity_id ?? "?"}${count(d.places_left, "place") ? ` · ${count(d.places_left, "place")} left` : ""}`;
    case "settings.update": {
      const fields = Array.isArray(d.fields) ? d.fields.map((field) => String(field).replace(/_/g, " ")).join(", ") : "scan preferences";
      return `Updated scan settings · ${fields}`;
    }
    case "scan.auto_enable": return "Turned automatic scanning on";
    case "scan.auto_disable": return "Turned automatic scanning off";
    case "locations.import.commit": {
      const imports: Array<[unknown, string]> = [[d.added, "added"], [d.changed, "updated"], [d.unchanged, "unchanged"], [d.skipped, "skipped"]];
      const parts = imports
        .flatMap(([value, label]) => { const n = amount(value); return n === null ? [] : [`${n} ${label}`]; });
      return `Imported places${parts.length ? ` · ${parts.join(" · ")}` : ""}`;
    }
    case "operation.run": {
      const name = text(d.name, operationNames.get(event.entity_id ?? "") || id(event, "scan operation"));
      const targets = count(d.targets, "target");
      const run = typeof d.run_id === "string" && d.run_id ? ` · scan run ${d.run_id}` : "";
      return `Started “${name}”${targets ? ` · ${targets} queued` : ""}${run}`;
    }
    case "operation.delete": {
      const name = text(d.name, operationNames.get(event.entity_id ?? "") || id(event, "scan operation"));
      const n = amount(d.targets);
      const targets = n === null ? "" : ` · ${n} target${n === "1" ? "" : "s"} released`;
      return `Removed scan operation “${name}”${targets}`;
    }
    case "operation.create":
      return `Created scan operation “${text(d.name, id(event, "scan operation"))}”${amount(d.targets) ? ` · ${amount(d.targets)} target${amount(d.targets) === "1" ? "" : "s"} included` : ""}`;
    case "operation.update":
      return `Updated scan operation “${text(d.name, operationNames.get(event.entity_id ?? "") || id(event, "scan operation"))}”`;
    default: {
      const parts = event.action.split(".");
      const verb: Record<string, string> = { create: "Created", update: "Updated", delete: "Removed", revoke: "Revoked", grant: "Granted", import: "Imported", export: "Exported", approve: "Approved", reject: "Rejected", submit: "Submitted", run: "Started", pause: "Paused", resume: "Resumed", cancel: "Cancelled" };
      const tail = parts.pop() ?? event.action;
      const entity = (event.entity_type || parts.at(-1) || "record").replace(/_/g, " ");
      return `${verb[tail] ?? "Changed"} ${entity}${event.entity_id ? ` #${event.entity_id}` : ""}`;
    }
  }
}
