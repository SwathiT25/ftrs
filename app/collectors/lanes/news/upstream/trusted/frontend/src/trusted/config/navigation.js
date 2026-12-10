// Pure-data nav tree -- Trusted Sources with New Crawl and Crawl History integrated.
// TSSidebar / TSSidebarSection / TSSidebarItem render this.

export const mainNav = [
  { label: 'Dashboard', icon: 'fa-chart-pie', path: '/ts/dashboard' },
  { label: 'Pipeline', icon: 'fa-diagram-project', path: '/ts/sources/pipelines' },
  { label: 'Preview', icon: 'fa-eye', path: '/ts/sources/results' },
  { label: 'New Crawl', icon: 'fa-circle-plus', path: '/ts/sources/new-crawl' },
  { label: 'Run History', icon: 'fa-clock-rotate-left', path: '/ts/sources/history' },
  { label: 'Schedule', icon: 'fa-calendar-days', path: '/ts/sources/scheduler' },
  { label: 'Logs', icon: 'fa-file-lines', path: '/ts/logs' },
]

export const sectionNav = []

// Flat lookup used to derive the TopBar title from the current location.
export function findNavEntry(pathname) {
  if (pathname === '/' || pathname === '/dashboard' || pathname === '/ts' || pathname === '/ts/dashboard') {
    return { label: 'Dashboard', sectionLabel: null }
  }
  for (const item of mainNav) {
    if (item.path === pathname) return { label: item.label, sectionLabel: null }
  }
  for (const section of sectionNav) {
    for (const child of section.children || []) {
      if (pathname === child.path || pathname.startsWith(child.path + '/') || child.path.endsWith(pathname)) {
        return { label: child.label, sectionLabel: section.label }
      }
    }
  }
  if (pathname.includes('results') || pathname.includes('preview')) {
    return { label: 'Preview', sectionLabel: null }
  }
  if (pathname.includes('pipeline')) {
    return { label: 'Pipeline', sectionLabel: null }
  }
  if (pathname.includes('log')) {
    return { label: 'Logs', sectionLabel: null }
  }
  if (pathname.includes('schedule')) {
    return { label: 'Schedule', sectionLabel: null }
  }
  return { label: 'Trusted Sources', sectionLabel: null }
}
