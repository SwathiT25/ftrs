// Builds the vendored Social Monitoring frontend (self-hosted under
// /social-app/, see src/pages/SocialMonitor/ and nginx.conf) and copies its
// output into public/social-app/. Source lives in-tree at
// vendor/social-monitoring-frontend/ (originally the standalone
// Social_Monitoring/frontend project, vendored in once that sibling repo was
// no longer needed -- its own backend was already fully ported into
// backend/socialmon_backend/).
//
// Runs automatically before every `npm run build` (package.json "prebuild"), so Dockerfile.frontend's own
// `npm run build` step and local builds always ship /social-app/; without it the page served an empty folder whenever
// someone forgot to run this by hand. Installs the vendored app's dependencies on first use. `npm run dev` does not
// trigger it: run `npm run build:social-app` once before developing. SKIP_SOCIAL_APP_BUILD=1 skips it (e.g. a quick
// build of the main app when public/social-app/ is already current).
import { execFileSync } from 'node:child_process'
import { cpSync, rmSync, existsSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import path from 'node:path'

const here = path.dirname(fileURLToPath(import.meta.url))
const socialFrontend = path.resolve(here, '..', 'vendor', 'social-monitoring-frontend')
const dist = path.join(socialFrontend, 'dist')
const dest = path.resolve(here, '..', 'public', 'social-app')

if (process.env.SKIP_SOCIAL_APP_BUILD === '1') {
  console.log('[build-social-app] skipped (SKIP_SOCIAL_APP_BUILD=1)')
  process.exit(0)
}

if (!existsSync(socialFrontend)) {
  console.error(`vendor/social-monitoring-frontend not found at ${socialFrontend}`)
  process.exit(1)
}

if (!existsSync(path.join(socialFrontend, 'node_modules'))) {
  console.log('[build-social-app] installing its dependencies (npm ci) ...')
  execFileSync('npm', ['ci', '--no-audit', '--no-fund'], { cwd: socialFrontend, stdio: 'inherit', shell: true })
}

console.log('[build-social-app] npx tsc -b && npx vite build --mode fortress ...')
const env = { ...process.env, NODE_OPTIONS: '--max-old-space-size=8192' }
execFileSync('npx', ['tsc', '-b'], { cwd: socialFrontend, stdio: 'inherit', shell: true, env })
execFileSync('npx', ['vite', 'build', '--mode', 'fortress'], { cwd: socialFrontend, stdio: 'inherit', shell: true, env })

console.log(`[build-social-app] copying ${dist} -> ${dest}`)
rmSync(dest, { recursive: true, force: true })
cpSync(dist, dest, { recursive: true })

console.log('[build-social-app] done')
