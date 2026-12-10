import type { AdminPageRoute } from "../modules/types";

/** True when the session can open at least one customer-provided workspace page. */
export function hasCustomerWorkspaceAccess(can: (permission: string) => boolean, pages: AdminPageRoute[] = []): boolean {
  return pages.some((page) => page.permission !== undefined && can(page.permission));
}
