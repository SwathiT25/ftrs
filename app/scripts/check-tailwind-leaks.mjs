// Checks the claim the two Tailwind fences rely on (src/pages/AdsBData/adsb.css, src/pages/Monitoring/News/newsmon.css):
// "no markup outside the ported apps uses a bare Tailwind utility name as a class". Tailwind utilities are emitted as global class
// names (.flex, .hidden, .truncate ...), so a page that used one of those names for its own purpose would be restyled once the ported
// app's stylesheet loaded.
//
//   npm run build            (any build; this reads dist/)
//   node scripts/check-tailwind-leaks.mjs
//
// It collects every single-class selector from the built CSS chunks of the two Tailwind apps and reports any that
//   (a) appears as a whole word inside a className/class string literal outside the ported apps, or
//   (b) is also defined as a plain class selector in a global stylesheet (src/index.css, src/App.css, src/pages/**/*.css not *.module.css).
// CSS modules are not a leak: their class names are hashed.
import { readdirSync, readFileSync, statSync, existsSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const dist = path.join(root, 'dist', 'assets')
const FENCED = ['src/pages/AdsBData', 'src/pages/Monitoring/News']

// Overlaps that were looked at and are harmless: the other page means the same thing by the name. Add to this only after looking.
const REVIEWED = {
  'src/components/AlertConfigPanel.jsx': ['grow'],          // scoped as `.acp .grow { flex: 1 }` in AlertConfigPanel.css; Tailwind's .grow is flex-grow:1
  'src/components/AlertConfigPanel.css': ['grow'],
  'src/pages/UserManagement/UserManagement.jsx': ['cursor-pointer', 'transition-colors'],   // same meaning as intended there
}

if (!existsSync(dist)) { console.error('dist/assets not found: run `SKIP_SOCIAL_APP_BUILD=1 npm run build` first'); process.exit(2) }

function walk(dir, out = []) {
  for (const f of readdirSync(dir)) {
    if (f === 'node_modules' || f === 'dist' || f === '.git') continue
    const p = path.join(dir, f)
    statSync(p).isDirectory() ? walk(p, out) : out.push(p)
  }
  return out
}
const rel = (p) => path.relative(root, p).split(path.sep).join('/')
const fenced = (p) => FENCED.some((d) => rel(p).startsWith(d + '/'))

// 1. utility class names the two apps emit (their CSS chunks are the ones that carry `.newsmon-root` / `.adsb-root`)
const names = new Set()
for (const f of readdirSync(dist).filter((n) => n.endsWith('.css'))) {
  const css = readFileSync(path.join(dist, f), 'utf8')
  if (!css.includes('.newsmon-root') && !css.includes('.adsb-root')) continue
  for (const m of css.matchAll(/(?:^|[}\s,])\.([a-z][a-z0-9-]*)(?=\s*[{,])/g)) names.add(m[1])
}
const owned = [...names].filter((n) => !/^(adsb|newsmon)-/.test(n))

// 2. where else could those names matter
const files = walk(path.join(root, 'src'))
const code = files.filter((p) => /\.(jsx?|tsx?)$/.test(p) && !fenced(p) && !/\.test\./.test(p))
const globalCss = files.filter((p) => p.endsWith('.css') && !p.endsWith('.module.css') && !fenced(p))

const hits = []
const reviewed = (file, n) => (REVIEWED[file] || []).includes(n)
const classStrings = (src) => [...src.matchAll(/class(?:Name)?\s*=\s*(?:"([^"]*)"|'([^']*)'|\{\s*`([^`]*)`\s*\}|\{\s*"([^"]*)"\s*\}|\{\s*'([^']*)'\s*\})/g)].map((m) => m.slice(1).find(Boolean) || '')
for (const p of code) {
  const toks = new Set(classStrings(readFileSync(p, 'utf8')).flatMap((s) => s.split(/[\s$]+/)))
  for (const n of owned) if (toks.has(n) && !reviewed(rel(p), n)) hits.push(`${rel(p)}: className uses "${n}"`)
}
for (const p of globalCss) {
  const css = readFileSync(p, 'utf8')
  for (const n of owned) if (new RegExp(`(^|[^\\w-])\\.${n}(?![\\w-])`).test(css) && !reviewed(rel(p), n)) hits.push(`${rel(p)}: global selector ".${n}"`)
}

console.log(`${owned.length} utility class names emitted by the Tailwind apps; ${code.length} source files and ${globalCss.length} global stylesheets checked`)
if (hits.length) { console.log('POSSIBLE LEAKS:\n  ' + [...new Set(hits)].join('\n  ')); process.exit(1) }
console.log('no leaks found')
