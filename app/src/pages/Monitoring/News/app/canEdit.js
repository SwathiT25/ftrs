import { useAuth } from '../../../../auth/AuthContext'

/** Everyone signed in can look at News Monitoring; only admins can change it (add/edit/remove websites and keywords, start crawls).
 *  The API enforces the same rule (newsmon_backend: every POST/PATCH/DELETE needs the admin role); this only hides what would be refused. */
export function useCanEdit() {
  return useAuth().isAdmin === true
}
