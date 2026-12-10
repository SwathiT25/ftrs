/** The customer module's API prefix (for example "/fortress"): the routes of the monitoring tools live under it. There is NO default: a customer that enables a tool must say where its
 *  routes are (`apiPrefix` in its UI manifest). Pure, so it is unit-tested. */
export class MissingApiPrefixError extends Error {
  constructor() {
    super("The customer UI has not set an apiPrefix, so the monitoring tools do not know where the server routes are.");
    this.name = "MissingApiPrefixError";
  }
}

/** "fortress", "/fortress/" and "/fortress" all mean "/fortress"; nothing at all (or only slashes) is an error. */
export function normalizePrefix(prefix: unknown): string {
  const text = typeof prefix === "string" ? prefix.trim().replace(/^\/+|\/+$/g, "") : "";
  if (!text) throw new MissingApiPrefixError();
  return `/${text}`;
}

/** The URL of a route: the customer's prefix and the route (which starts with a slash). */
export function joinApiPath(prefix: unknown, path: string): string {
  return `${normalizePrefix(prefix)}/${path.replace(/^\/+/, "")}`;
}
